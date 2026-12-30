"""Weak-network checks for seeking and resuming long chapters."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, Route, expect

from .fake_backend import Fake

pytestmark = pytest.mark.e2e

READER = "/read/5101/51011?work=101"
PROGRESS = "**/api/reader/chapter/51011/progress"


def _long_chapter(page: Page, fake: Fake, start: int) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    fake.chapter_state[51011] = {"page": start - 1, "is_read": False}

    def pages(route: Route) -> None:
        payload = fake.reader_pages(51011, 5101, 101)
        payload["chapter"]["page_count"] = 120
        payload["pages"] = [f"/api/reader/manga/5101/chapter/1/page/{i}" for i in range(120)]
        route.fulfill(json=payload)

    page.route("**/chapter/51011/pages*", pages)


def _seek(page: Page, number: int) -> None:
    page.locator(".rd-bottom .rd-slider").evaluate(
        """(slider, value) => {
            slider.value = value;
            slider.dispatchEvent(new Event('input'));
            slider.dispatchEvent(new Event('change'));
        }""",
        number,
    )
    expect(page.locator(".rd-page-num")).to_have_text(f"{number} / 120")


def test_resume_and_seek_load_nearby_images_first(page: Page, fake: Fake) -> None:
    _long_chapter(page, fake, start=90)
    requested: list[int] = []
    pending: dict[int, Route] = {}

    def images(route: Route) -> None:
        number = int(route.request.url.rsplit("/", 1)[1]) + 1
        requested.append(number)
        if number in {89, 100}:
            pending[number] = route
        else:
            route.continue_()

    page.route("**/chapter/1/page/*", images)
    page.goto(READER, wait_until="domcontentloaded")
    expect(page.locator('.reader.is-ready .loaded[data-page="89"]')).to_be_in_viewport()
    assert requested[0] == 90
    assert min(requested) > 80 and max(requested) < 100
    requested.clear()

    with page.expect_response(PROGRESS):
        _seek(page, 101)
        target = page.locator('.loaded[data-page="100"]')
        expect(target).to_be_in_viewport()
        assert requested[0] == 101
        for number in (100, 89):
            pending[number].fulfill(
                content_type="image/svg+xml",
                body='<svg xmlns="http://www.w3.org/2000/svg" width="390" height="1900"/>',
            )
            expect(page.locator(f'.loaded[data-page="{number - 1}"]')).to_have_count(1)
    assert abs(target.evaluate("el => el.getBoundingClientRect().top")) < 3
    expect(page.locator(".rd-page-num")).to_have_text("101 / 120")
    assert fake.chapter_state[51011]["page"] == 100

    # Earlier placeholders still load when the reader scrolls back to them.
    page.locator('.rd-page[data-page="20"]').evaluate("el => el.scrollIntoView()")
    expect(page.locator('.loaded[data-page="20"]')).to_be_in_viewport()
    expect(page.locator(".rd-page-num")).to_have_text("21 / 120")


def test_resize_and_rotate_preserve_vertical_position(page: Page, fake: Fake) -> None:
    _long_chapter(page, fake, start=90)
    page.route(
        "**/chapter/1/page/*",
        lambda route: route.fulfill(
            content_type="image/svg+xml",
            body='<svg xmlns="http://www.w3.org/2000/svg" width="390" height="900"/>',
        ),
    )
    with page.expect_response(PROGRESS):
        page.goto(READER)
    target = page.locator('.reader.is-ready .loaded[data-page="89"]')
    expect(target).to_be_in_viewport()
    page.set_viewport_size({"width": 390, "height": 744})
    expect(target).to_be_in_viewport()
    page.mouse.wheel(0, 60)
    expect(page.locator(".rd-top")).to_be_hidden()
    for width, height in [(844, 390), (390, 844)]:
        page.set_viewport_size({"width": width, "height": height})
        page.wait_for_function(
            """() => {
                const page = document.querySelector('.rd-page[data-page="89"]');
                const r = page.getBoundingClientRect();
                return Math.abs(-r.top / r.height - 60 / 900) < 0.01;
            }""",
            timeout=3000,
        )
        expect(page.locator(".rd-page-num")).to_have_text("90 / 120")
    page.evaluate("window.dispatchEvent(new Event('pagehide'))")
    assert [write["page"] for write in fake.progress_writes] == [89]


@pytest.mark.parametrize("destination", ["index", "next", "background"])
def test_delayed_progress_cannot_undo_a_seek(page: Page, fake: Fake, destination: str) -> None:
    _long_chapter(page, fake, start=3)
    held: list[Route] = []
    page.route(PROGRESS, lambda route: held.append(route), times=1)
    with page.expect_request(PROGRESS):
        page.goto(READER)
    expect(page.locator(".reader.is-ready .rd-page-num")).to_have_text("3 / 120")
    _seek(page, 61)
    if destination == "index":
        page.locator(".rd-top a").click()
        expect(page.locator(".ch-list")).to_be_visible()
    elif destination == "next":
        page.locator(".rd-nav-btn", has_text="下一话").click()
        expect(page.locator(".rd-ch")).to_have_text("第2话")
        page.locator(".rd-nav-btn", has_text="上一话").click()
        expect(page.locator(".rd-ch")).to_have_text("第1话")
        expect(page.locator(".rd-page-num")).to_have_text("61 / 120")
    else:
        page.evaluate("window.dispatchEvent(new Event('pagehide'))")
        page.evaluate("window.dispatchEvent(new Event('pageshow'))")

    with page.expect_response(
        lambda res: res.url.endswith("/51011/progress") and res.request.post_data_json["page"] == 60
    ):
        held[0].continue_()
    assert fake.chapter_state[51011]["page"] == 60
    if destination == "background":
        with page.expect_response(PROGRESS):
            _seek(page, 62)
            page.evaluate("window.dispatchEvent(new Event('pagehide'))")
        assert [write["page"] for write in fake.progress_writes] == [2, 60, 61]
    elif destination == "index":
        assert [write["page"] for write in fake.progress_writes] == [2, 60]
