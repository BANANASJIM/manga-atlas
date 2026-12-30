"""Completion depends on the actual displayed images, including after a retry."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, Route, expect

from .fake_backend import Fake
from .helpers import install_touch_dispatch

pytestmark = pytest.mark.e2e

READER = "/read/5101/51011?work=101"
PROGRESS = "**/api/reader/chapter/51011/progress"


def _break_page(page: Page, index: int) -> re.Pattern[str]:
    pattern = re.compile(rf"/manga/5101/chapter/1/page/{index}(?:\?.*)?$")
    page.route(pattern, lambda route: route.fulfill(status=503, body=""))
    return pattern


def _pull_up(page: Page) -> None:
    page.evaluate("""() => {
      readerTouch('touchstart', 1, 180, 560);
      readerTouch('touchmove', 1, 180, 410);
      readerTouch('touchend', 1, 180, 410);
    }""")


def test_vertical_failed_last_page_blocks_pull_until_retry(page: Page, fake: Fake) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    install_touch_dispatch(page)
    broken = _break_page(page, 2)
    page.goto(READER)
    expect(page.locator(".rd-retry")).to_be_visible()
    with page.expect_response(PROGRESS):
        page.mouse.wheel(0, 3000)
        expect(page.locator(".rd-page-num")).to_have_text("3 / 3")
    assert fake.chapter_state[51011]["is_read"] is False
    expect(page.locator(".rd-pull-hint")).to_be_hidden()
    expect(page.locator(".rd-end-label")).to_be_hidden()

    # Deliberate pull while the page has failed must not skip to the next chapter.
    _pull_up(page)
    expect(page).to_have_url(re.compile(r"/read/5101/51011\?work=101$"))

    page.unroute(broken)
    with page.expect_response(PROGRESS):
        page.locator(".rd-retry").click()
    expect(page.locator(".rd-pull-hint")).to_be_visible()
    expect(page.locator(".rd-end-label")).to_be_visible()
    assert fake.chapter_state[51011]["is_read"] is True


def test_manual_skip_does_not_mark_broken_chapter_read(page: Page, fake: Fake) -> None:
    _break_page(page, 2)
    with page.expect_response(PROGRESS):
        page.goto(READER)
    expect(page.locator(".rd-retry")).to_be_visible()
    with page.expect_response("**/api/reader/chapter/51012/progress"):
        page.locator(".rd-end-nav button", has_text="下一话").click()
    assert fake.chapter_state[51011]["is_read"] is False
    assert fake.chapter_state[51012]["page"] == 0


@pytest.mark.parametrize(("mode", "failed_page"), [("rtl", 2), ("spread", 1), ("spread", 2)])
def test_final_view_waits_for_all_visible_pages(
    page: Page, fake: Fake, mode: str, failed_page: int
) -> None:
    # Resume in the last view. In a spread, either half may fail first.
    fake.chapter_state[51011] = {"page": 2, "is_read": False}
    page.add_init_script(f"""localStorage.setItem('manga-atlas.reader', '{{"mode":"{mode}"}}')""")
    broken = _break_page(page, failed_page)
    with page.expect_response(PROGRESS):
        page.goto(READER)
    expect(page.locator(".rd-single .rd-retry")).to_be_visible()
    assert not any(w["is_read"] for w in fake.progress_writes)

    page.unroute(broken)
    with page.expect_response(PROGRESS):
        page.locator(".rd-retry").click()
    assert fake.chapter_state[51011]["is_read"] is True


def test_bottom_counts_short_final_page(page: Page, fake: Fake) -> None:
    page.set_viewport_size({"width": 390, "height": 844})

    def short_image(route: Route) -> None:
        route.fulfill(
            content_type="image/svg+xml",
            body='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 100"/>',
        )

    page.route("**/manga/5101/chapter/1/page/2", short_image)
    with page.expect_response(PROGRESS):
        page.goto(READER)
    expect(page.locator(".reader.is-ready .rd-page.loaded")).to_have_count(3)
    with page.expect_response(PROGRESS):
        page.mouse.wheel(0, 3000)
        expect(page.locator(".rd-page-num")).to_have_text("3 / 3")
    assert fake.chapter_state[51011]["is_read"] is True


@pytest.mark.parametrize(
    ("gesture", "delayed"), [("wheel", False), ("touch", False), ("touch", True)]
)
def test_seek_to_penultimate_page_at_bottom(
    page: Page, fake: Fake, gesture: str, delayed: bool
) -> None:
    """The bottom of the document can be shared by two short pages."""
    page.set_viewport_size({"width": 390, "height": 844})

    def small_images(route: Route) -> None:
        height = 100 if route.request.url.endswith("/2") else 380
        route.fulfill(
            content_type="image/svg+xml",
            body=f'<svg xmlns="http://www.w3.org/2000/svg" width="400" height="{height}"/>',
        )

    install_touch_dispatch(page)
    pending: list[Route] = []
    page.route("**/chapter/1/page/*", small_images)
    if delayed:
        page.route("**/chapter/1/page/2", lambda route: pending.append(route))
    with page.expect_response(PROGRESS):
        page.goto(READER, wait_until="domcontentloaded")
    expect(page.locator(".reader.is-ready .rd-page.loaded")).to_have_count(2 if delayed else 3)
    with page.expect_response(PROGRESS):
        page.locator(".rd-bottom .rd-slider").click()
        for route in pending:
            small_images(route)
    expect(page.locator(".rd-page.loaded")).to_have_count(3)
    assert (
        page.evaluate("Math.abs(scrollY + innerHeight - document.documentElement.scrollHeight)") < 2
    )
    expect(page.locator(".rd-page-num")).to_have_text("2 / 3")
    assert fake.chapter_state[51011]["page"] == 1
    assert not any(w["is_read"] for w in fake.progress_writes)
    expect(page.locator(".rd-end-label")).to_be_hidden()

    # A new downward gesture counts the final page, but must not skip it.
    with page.expect_response(PROGRESS):
        if gesture == "touch":
            _pull_up(page)
        else:
            for _ in range(4):
                page.mouse.wheel(0, 120)
    expect(page.locator(".rd-page-num")).to_have_text("3 / 3")
    expect(page.locator(".rd-ch")).to_have_text("第1话")
    assert fake.chapter_state[51011]["is_read"] is True
    if gesture == "touch":
        _pull_up(page)
        expect(page.locator(".rd-ch")).to_have_text("第2话")


def test_empty_pages_do_not_overwrite_progress(page: Page, fake: Fake) -> None:
    fake.chapter_state[51011] = {"page": 1, "is_read": False}
    empty = {**fake.reader_pages(51011, 5101, 101), "pages": []}
    page.route("**/chapter/51011/pages*", lambda route: route.fulfill(json=empty))
    page.goto(READER)
    expect(page.locator(".reader.is-ready .reader-loading")).to_be_visible()
    page.evaluate("window.dispatchEvent(new Event('pagehide'))")
    page.locator(".rd-top a").click()
    expect(page.locator(".ch-list")).to_be_visible()
    assert not fake.progress_writes
    assert fake.chapter_state[51011]["page"] == 1


@pytest.mark.parametrize("in_flight", [False, True])
def test_next_chapter_prefetch_tracks_read_status(page: Page, fake: Fake, in_flight: bool) -> None:
    page.add_init_script("""localStorage.setItem('manga-atlas.reader', '{"mode":"rtl"}')""")
    stale = fake.reader_pages(51012, 5101, 101)
    pending: list[Route] = []
    if in_flight:
        page.route("**/chapter/51012/pages*", lambda route: pending.append(route))
    with page.expect_request("**/chapter/51012/pages*"), page.expect_response(PROGRESS):
        page.goto(READER)
    expect(page.locator(".rd-single .loaded")).to_be_visible()
    with page.expect_response(PROGRESS):
        page.keyboard.press("ArrowLeft")
        page.keyboard.press("ArrowLeft")
    assert fake.chapter_state[51011]["is_read"] is True
    if in_flight:
        page.keyboard.press("]")
        pending[0].fulfill(json=stale)
    else:
        page.locator(".rd-nav-btn", has_text="下一话").click()
    expect(page.locator(".rd-ch")).to_have_text("第2话")
    page.locator(".rd-contents").click()
    expect(page.locator(".rd-ch-item", has_text="第1话")).to_contain_text("已读")
