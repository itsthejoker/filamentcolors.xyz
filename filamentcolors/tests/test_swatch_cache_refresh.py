from datetime import timedelta
from unittest.mock import patch

import pytest
from django.conf import settings
from django.contrib import admin
from django.utils import timezone
from django_q.models import Failure, OrmQ, Schedule, Success
from django_q.tasks import async_task

from filamentcolors.models import Swatch
from filamentcolors.tasks import refresh_published_swatch_caches, refresh_swatch_cache
from filamentcolors.tests.helpers import get_swatch
from filamentcolors.views import swatch_detail

TASK_FUNCTION = "filamentcolors.tasks.refresh_published_swatch_caches"
TASK_NAME = "Published swatch cache refresh"
SCHEDULE_NAME = "FilamentColors published swatch cache refresh"


def _create_swatch_without_queued_refresh(capture_callbacks, **kwargs):
    with patch("django_q.tasks.async_task"):
        with capture_callbacks(execute=True):
            return get_swatch(**kwargs)


def test_new_published_swatch_queues_refresh_after_commit(
    django_capture_on_commit_callbacks,
):
    with patch("django_q.tasks.async_task") as async_task:
        with django_capture_on_commit_callbacks(execute=True) as callbacks:
            swatch = get_swatch(color_name="Published dispatch")
            assert swatch.published
            async_task.assert_not_called()

        assert len(callbacks) == 1
        async_task.assert_called_once_with(TASK_FUNCTION, task_name=TASK_NAME)


def test_unpublished_swatch_only_queues_on_publication_and_skips_cache_saves(
    django_capture_on_commit_callbacks,
):
    with patch("django_q.tasks.async_task") as async_task:
        with django_capture_on_commit_callbacks(execute=True) as callbacks:
            swatch = get_swatch(color_name="Unpublished dispatch", published=False)
        assert callbacks == []
        async_task.assert_not_called()

        swatch.published = True
        with django_capture_on_commit_callbacks(execute=True) as callbacks:
            swatch.save(
                update_fields=["color_name"],
                skip_asset_generation=True,
            )
        assert callbacks == []
        async_task.assert_not_called()

        swatch.refresh_from_db()
        swatch.published = True
        with django_capture_on_commit_callbacks(execute=True) as callbacks:
            swatch.save(
                update_fields=["published"],
                skip_asset_generation=True,
            )
        assert len(callbacks) == 1
        async_task.assert_called_once_with(TASK_FUNCTION, task_name=TASK_NAME)

        async_task.reset_mock()
        swatch.last_cache_update = timezone.now()
        with django_capture_on_commit_callbacks(execute=True) as callbacks:
            swatch.save(
                update_fields=["last_cache_update"],
                skip_asset_generation=True,
            )
        assert callbacks == []
        async_task.assert_not_called()


def test_refresh_rebuilds_stale_published_swatches_and_persists_defaults(
    django_capture_on_commit_callbacks,
    monkeypatch,
):
    swatches = [
        _create_swatch_without_queued_refresh(
            django_capture_on_commit_callbacks,
            color_name=f"Stale swatch {index}",
        )
        for index in range(2)
    ]
    stale_timestamp = timezone.now() - timedelta(days=1)
    Swatch.objects.filter(pk__in=[swatch.pk for swatch in swatches]).update(
        last_cache_update=stale_timestamp
    )

    updates = []
    update_all_color_matches = Swatch.update_all_color_matches

    def track_update(swatch, library, include_third_party=False):
        updates.append((swatch.pk, include_third_party))
        return update_all_color_matches(
            swatch,
            library,
            include_third_party=include_third_party,
        )

    monkeypatch.setattr(Swatch, "update_all_color_matches", track_update)

    refreshed_count = refresh_published_swatch_caches()

    assert refreshed_count == 2
    assert {swatch_id for swatch_id, _ in updates} == {swatch.pk for swatch in swatches}
    assert all(not include_third_party for _, include_third_party in updates)
    refreshed_swatches = Swatch.objects.filter(
        pk__in=[swatch.pk for swatch in swatches]
    )
    for swatch in refreshed_swatches:
        assert swatch.last_cache_update > stale_timestamp
        assert swatch.closest_1_id is not None


def test_refresh_skips_empty_unpublished_and_fresh_libraries(
    django_capture_on_commit_callbacks,
):
    assert refresh_published_swatch_caches() == 0

    _create_swatch_without_queued_refresh(
        django_capture_on_commit_callbacks,
        color_name="Unpublished only",
        published=False,
    )
    assert refresh_published_swatch_caches() == 0

    swatch = _create_swatch_without_queued_refresh(
        django_capture_on_commit_callbacks,
        color_name="Fresh cache",
    )
    fresh_timestamp = timezone.now() + timedelta(days=1)
    Swatch.objects.filter(pk=swatch.pk).update(last_cache_update=fresh_timestamp)

    assert refresh_published_swatch_caches() == 0
    swatch.refresh_from_db()
    assert swatch.last_cache_update == fresh_timestamp


def test_refresh_does_not_persist_timestamp_when_swatch_save_fails(
    django_capture_on_commit_callbacks,
):
    swatch = _create_swatch_without_queued_refresh(
        django_capture_on_commit_callbacks,
        color_name="Failed cache save",
    )
    stale_timestamp = timezone.now() - timedelta(days=1)
    Swatch.objects.filter(pk=swatch.pk).update(last_cache_update=stale_timestamp)

    with patch.object(Swatch, "save", side_effect=RuntimeError("save failed")):
        with pytest.raises(RuntimeError, match="save failed"):
            refresh_published_swatch_caches()

    swatch.refresh_from_db()
    assert swatch.last_cache_update == stale_timestamp


def test_detail_refresh_updates_only_the_requested_stale_swatch(
    django_capture_on_commit_callbacks,
    monkeypatch,
):
    target, other_swatch = [
        _create_swatch_without_queued_refresh(
            django_capture_on_commit_callbacks,
            color_name=f"Detail fallback {index}",
        )
        for index in range(2)
    ]
    Swatch.objects.filter(pk__in=[target.pk, other_swatch.pk]).update(
        last_cache_update=timezone.now() - timedelta(days=1)
    )
    target.refresh_from_db()
    updated_swatch_ids = []
    update_all_color_matches = Swatch.update_all_color_matches

    def track_update(swatch, library, include_third_party=False):
        updated_swatch_ids.append(swatch.pk)
        return update_all_color_matches(
            swatch,
            library,
            include_third_party=include_third_party,
        )

    monkeypatch.setattr(Swatch, "update_all_color_matches", track_update)

    assert refresh_swatch_cache(target) is True
    assert updated_swatch_ids == [target.pk]


def test_detail_fallback_precedes_custom_library_matches(
    rf,
    django_capture_on_commit_callbacks,
):
    swatch = _create_swatch_without_queued_refresh(
        django_capture_on_commit_callbacks,
        color_name="Detail cache fallback",
    )
    custom_library = object()
    events = []

    def refresh_cache(cached_swatch):
        assert cached_swatch == swatch
        events.append("fallback")
        return True

    def update_custom_matches(library):
        events.append(("custom", library))

    with (
        patch(
            "filamentcolors.tasks.refresh_swatch_cache",
            side_effect=refresh_cache,
        ) as refresh_swatch_cache,
        patch(
            "filamentcolors.tasks.refresh_published_swatch_caches",
        ) as refresh_published_swatch_caches,
        patch("filamentcolors.views.generate_custom_library", return_value=True),
        patch("filamentcolors.views.get_custom_library", return_value=custom_library),
        patch(
            "filamentcolors.models.Swatch.update_all_color_matches",
            side_effect=update_custom_matches,
        ) as update_matches,
        patch("filamentcolors.views.prep_request") as prep_request,
    ):
        swatch_detail(rf.get(f"/swatch/{swatch.id}/"), str(swatch.id))

    refresh_swatch_cache.assert_called_once_with(swatch)
    refresh_published_swatch_caches.assert_not_called()
    update_matches.assert_called_once_with(custom_library)
    prep_request.assert_called_once()
    assert events == ["fallback", ("custom", custom_library)]


def test_q2_cache_refresh_schedule_and_admin_are_configured():
    schedule = Schedule.objects.get(name=SCHEDULE_NAME)

    assert schedule.func == TASK_FUNCTION
    assert schedule.schedule_type == Schedule.HOURLY
    assert schedule.repeats == -1
    assert Schedule.objects.filter(name=SCHEDULE_NAME).count() == 1
    assert settings.Q_CLUSTER["orm"] == "default"
    assert settings.Q_CLUSTER["catch_up"] is False
    assert settings.Q_CLUSTER["sync"] is True
    assert settings.Q_CLUSTER["timeout"] < settings.Q_CLUSTER["retry"]
    assert settings.Q_CLUSTER["save_limit"] == 250
    assert settings.Q_CLUSTER["max_attempts"] == 3
    for model in (Schedule, Success, Failure, OrmQ):
        assert admin.site.is_registered(model)


def test_q2_persists_named_refresh_task_in_orm_queue():
    task_id = async_task(TASK_FUNCTION, task_name=TASK_NAME, sync=False)

    queued_task = OrmQ.objects.get()

    assert queued_task.task_id() == task_id
    assert queued_task.name() == TASK_NAME
    assert queued_task.task["func"] == TASK_FUNCTION
