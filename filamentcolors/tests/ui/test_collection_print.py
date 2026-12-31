import pytest
from playwright.sync_api import expect

from filamentcolors.tests.helpers import get_swatch


@pytest.mark.playwright
@pytest.mark.parametrize(
    "paper_width,columns",
    # CSS pixels (96/in) between half-inch margins: A5, Letter, Letter landscape
    [(464, 2), (720, 2), (960, 3)],
)
def test_collection_print_layout(nwo_page, live_server, paper_width, columns) -> None:
    page = nwo_page
    ids = ",".join(str(get_swatch(color_name=f"Swatch {i}").id) for i in range(20))
    page.goto(f"{live_server.url}/library/collection/{ids}/")
    expect(page.locator("#navbar")).to_be_visible()
    # images have to be ready before the user prints, without any scrolling
    expect(page.locator("img[data-src]")).to_have_count(0)

    page.set_viewport_size({"width": paper_width, "height": 900})
    page.emulate_media(media="print")

    expect(page.locator("#navbar")).to_be_hidden()
    expect(page.locator("footer")).to_be_hidden()
    expect(page.get_by_text("Modify this collection")).to_be_hidden()
    expect(page.locator("#main h1").first).to_be_visible()

    boxes = [b.bounding_box() for b in page.locator(".swatchbox .swatchcard").all()]
    assert len(boxes) == 20
    assert len({round(b["x"]) for b in boxes}) == columns
    assert all(b["x"] + b["width"] <= paper_width for b in boxes)
    rows = sorted({round(b["y"]) for b in boxes})
    height = max(b["height"] for b in boxes)
    assert all(below - above >= height for above, below in zip(rows, rows[1:]))


@pytest.mark.playwright
def test_collection_print_timestamp(nwo_page, live_server) -> None:
    page = nwo_page
    page.clock.set_fixed_time("2026-12-31T12:34:00")
    page.goto(f"{live_server.url}/library/collection/{get_swatch().id}/")
    line = page.get_by_text("Generated from FilamentColors.xyz on")
    expect(line).to_be_hidden()

    # what the browser fires when the user prints
    page.evaluate("window.dispatchEvent(new Event('beforeprint'))")
    page.emulate_media(media="print")
    expect(line).to_be_visible()
    expect(line).to_contain_text("on December 31, 2026 at 12:34")
