import re

import pytest
from playwright.sync_api import expect

from filamentcolors.tests.helpers import get_swatch


@pytest.mark.playwright
def test_rename_collection_and_edit(nwo_page, live_server) -> None:
    """A custom name lands in the URL and survives editing the collection."""
    page = nwo_page
    ids = f"{get_swatch(color_name='Blue').id},{get_swatch(color_name='Red').id}"
    page.goto(f"{live_server.url}/library/collection/{ids}/")
    heading = page.locator("#main h1").first
    name_input = page.get_by_label("Collection name")
    expect(heading).to_have_text("Your Collection")
    expect(name_input).to_be_hidden()

    page.get_by_role("button", name="Rename").click()
    name_input.fill("Reds & Blues")
    name_input.press("Enter")

    expect(heading).to_have_text("Reds & Blues")
    expect(page).to_have_title("Reds & Blues")
    expect(page).to_have_url(re.compile(r"/\?name=Reds(\+|%20)%26(\+|%20)Blues$"))

    page.reload()
    expect(heading).to_have_text("Reds & Blues")

    page.get_by_text("Modify this collection").click()
    expect(page).to_have_url(re.compile(r"/library/collection/edit/.*\?name="))
    expect(page.locator(".swatch-collection-tray-item")).to_have_count(2)
    page.locator(".go-button:visible").click()

    expect(page).to_have_url(re.compile(r"/library/collection/\d+,\d+/\?name="))
    expect(heading).to_have_text("Reds & Blues")
    page.get_by_role("button", name="Rename").click()
    expect(name_input).to_have_value("Reds & Blues")
