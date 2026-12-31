from unittest.mock import patch

import pytest
from django.conf import settings
from django.db import connection
from django.test.utils import CaptureQueriesContext

from filamentcolors.tests.helpers import get_swatch
from filamentcolors.views import swatch_collection


@patch("filamentcolors.views.prep_request")
def test_collection_view(prep_mock, rf) -> None:
    swatch1 = get_swatch(color_name="Blue")
    swatch2 = get_swatch(color_name="Green")
    swatch3 = get_swatch(color_name="Red")
    swatch_ids = f"{swatch1.id},{swatch2.id},{swatch3.id}"
    request = rf.get(f"/collections/{swatch_ids}")
    swatch_collection(request, swatch_ids)
    prep_mock.assert_called_once()
    returned_swatches = prep_mock.call_args[0][2]["swatches"].object_list
    assert len(returned_swatches) == 3
    assert swatch1 in returned_swatches
    assert swatch2 in returned_swatches
    assert swatch3 in returned_swatches


@patch("filamentcolors.views.prep_request")
def test_collection_view_with_redirect(prep_mock, rf) -> None:
    swatch1 = get_swatch(color_name="Blue")
    swatch2 = get_swatch(color_name="Green")
    swatch3 = get_swatch(color_name="Red")
    # only request 1 and 2 -- returned values should be 2 and 3
    swatch_ids = f"{swatch1.id},{swatch2.id}"
    swatch1.replaced_by = swatch3
    swatch1.save()
    request = rf.get(f"/collections/{swatch_ids}")
    swatch_collection(request, swatch_ids)
    returned_swatches = prep_mock.call_args[0][2]["swatches"].object_list
    assert len(returned_swatches) == 2
    assert swatch1 not in returned_swatches
    assert swatch2 in returned_swatches
    assert swatch3 in returned_swatches


@patch("filamentcolors.views.prep_request")
def test_collection_view_with_redirect_2(prep_mock, rf) -> None:
    swatch1 = get_swatch(color_name="Blue")
    swatch2 = get_swatch(color_name="Green")
    swatch3 = get_swatch(color_name="Red")
    # Request 1, 2, and 3. 1 is replaced by 3, so we should only get 2 and 3.
    swatch_ids = f"{swatch1.id},{swatch2.id},{swatch3.id}"
    swatch1.replaced_by = swatch3
    swatch1.save()
    request = rf.get(f"/collections/{swatch_ids}")
    swatch_collection(request, swatch_ids)
    returned_swatches = prep_mock.call_args[0][2]["swatches"].object_list
    assert len(returned_swatches) == 2
    assert swatch1 not in returned_swatches
    assert swatch2 in returned_swatches
    assert swatch3 in returned_swatches


@pytest.mark.parametrize("query", [{}, {"name": ""}, {"name": "   "}])
def test_collection_default_name(client, query) -> None:
    swatch = get_swatch()
    response = client.get(f"/library/collection/{swatch.id}/", query)
    assert response.status_code == 200
    assert response.context["h1_title"] == "Your Collection"
    assert response.context["title"] == "Your Collection"
    assert f'hx-get="/library/collection/edit/{swatch.id}/"' in response.text


def test_collection_custom_name(client) -> None:
    swatch = get_swatch()
    response = client.get(
        f"/library/collection/{swatch.id}/", {"name": " Reds & 50/50 🎨 "}
    )
    assert "<title>Reds &amp; 50/50 🎨</title>" in response.text
    assert "Reds &amp; 50/50 🎨</h1>" in response.text
    # the name has to follow the user into the edit page
    assert (
        f"/library/collection/edit/{swatch.id}/"
        "?name=Reds%20%26%2050%2F50%20%F0%9F%8E%A8" in response.text
    )


def test_collection_name_survives_missing_trailing_slash(client) -> None:
    swatch = get_swatch()
    response = client.get(
        f"/library/collection/{swatch.id}?name=Garage+Shelf", follow=True
    )
    assert response.context["h1_title"] == "Garage Shelf"


def test_collection_name_is_truncated(client) -> None:
    swatch = get_swatch()
    response = client.get(f"/library/collection/{swatch.id}/", {"name": "a" * 500})
    assert response.context["h1_title"] == "a" * 100


@pytest.mark.parametrize("prefix", ["", "edit/"])
def test_collection_name_is_escaped(client, prefix) -> None:
    swatch = get_swatch()
    payload = '"</script><script>alert(1)</script>'
    response = client.get(
        f"/library/collection/{prefix}{swatch.id}/", {"name": payload}
    )
    assert response.status_code == 200
    assert "<script>alert(1)" not in response.text


def test_collection_renders_every_swatch(client) -> None:
    """Large collections aren't paginated and ignore the user's library settings."""
    swatches = [
        get_swatch(color_name=f"Swatch {i}", mfr_purchase_link=None) for i in range(20)
    ]
    ids = ",".join(str(s.id) for s in swatches)
    response = client.get(f"/library/collection/{ids}/")
    assert response.text.count("<swatch-card") == 20
    assert response.context[settings.FC_NO_MORE] is True


def test_collection_query_count_does_not_grow(
    client, django_assert_max_num_queries
) -> None:
    ids = [str(get_swatch(color_name=f"Swatch {i}").id) for i in range(20)]
    with CaptureQueriesContext(connection) as small:
        client.get(f"/library/collection/{ids[0]}/")
    with django_assert_max_num_queries(len(small)):
        client.get(f"/library/collection/{','.join(ids)}/")
