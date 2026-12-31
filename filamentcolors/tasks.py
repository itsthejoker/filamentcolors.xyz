from django.utils import timezone

from filamentcolors.models import Swatch


def refresh_swatch_cache(
    swatch: Swatch,
    library=None,
    latest_published_at=None,
) -> bool:
    """Refresh one swatch's default matches when its cache is stale."""
    published_swatches = (
        library if library is not None else Swatch.objects.filter(published=True)
    )
    if latest_published_at is None:
        latest_swatch = (
            published_swatches.exclude(date_published__isnull=True)
            .order_by("-date_published")
            .first()
        )
        if latest_swatch is None:
            return False
        latest_published_at = latest_swatch.date_published

    if swatch.last_cache_update >= latest_published_at:
        return False

    swatch.update_all_color_matches(published_swatches)
    swatch.last_cache_update = timezone.now()
    swatch.save(skip_asset_generation=True)
    return True


def refresh_published_swatch_caches() -> int:
    """Refresh default matches for published swatches with stale caches."""
    published_swatches = Swatch.objects.filter(published=True)
    latest_swatch = (
        published_swatches.exclude(date_published__isnull=True)
        .order_by("-date_published")
        .first()
    )
    if latest_swatch is None:
        return 0

    stale_swatches = list(
        published_swatches.filter(
            last_cache_update__lt=latest_swatch.date_published
        ).order_by("pk")
    )
    for swatch in stale_swatches:
        refresh_swatch_cache(
            swatch,
            library=published_swatches,
            latest_published_at=latest_swatch.date_published,
        )

    return len(stale_swatches)
