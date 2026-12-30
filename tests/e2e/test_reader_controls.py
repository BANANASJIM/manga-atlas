"""Reader controls with live browser input against the local fake server."""

from __future__ import annotations

import re
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from .fake_backend import Fake

pytestmark = pytest.mark.e2e
INDEX = "/read/5101?work=101"
CHAPTER = "/read/5101/51011?work=101"
PHONE = {"width": 320, "height": 568}


@pytest.fixture
def long_book(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    """Place the current chapter far below the fold, with unbroken titles and credits."""
    original = fake.chapters_for

    def chapters(manga_id: int) -> list[dict[str, Any]]:
        one, two, three = original(manga_id)
        one.update(name="第31话" + "LongTitle" * 30, chapter_number=31, scanlator="S" * 120)
        two.update(name="第32话" + "Next" * 30, chapter_number=32, is_bookmarked=True)
        before = [
            {**three, "id": 61000 + i, "name": f"第{i}话", "chapter_number": i}
            for i in range(1, 31)
        ]
        return [*before, one, two]

    fake.history[5101] = {"chapter_id": 51011, "is_read": False}
    monkeypatch.setattr(fake, "chapters_for", chapters)


def assert_fits(page: Page, *selectors: str) -> None:
    for selector in ("html", *selectors):
        overflow = page.locator(selector).evaluate("el => el.scrollWidth - el.clientWidth")
        assert overflow <= 1, (selector, overflow)


def test_index_and_drawer_filters(page: Page, long_book: None) -> None:
    page.set_viewport_size(PHONE)
    page.goto(INDEX)
    expect(page.locator(".ch-item.resume")).to_contain_text("第31话")
    assert_fits(page, ".ch-hero", ".ch-actions", ".ch-list")
    search = page.get_by_role("searchbox", name="搜索话数或标题")
    stars = page.get_by_role("button", name="只看书签")
    locate = page.get_by_role("button", name="定位当前话")
    search.fill("３１")
    expect(page.locator(".ch-item:visible")).to_have_count(1)
    stars.click()
    expect(page.locator(".ch-no-match")).to_be_visible()
    search.fill("")
    expect(page.locator(".ch-item:visible")).to_contain_text("第32话")
    page.locator(".ch-sec-head button").click()
    expect(stars).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".ch-item:visible")).to_have_count(1)
    locate.click()
    expect(page.locator(".ch-item.resume")).to_be_in_viewport()
    expect(stars).to_have_attribute("aria-pressed", "false")
    page.locator(".ch-sec-head button").click()
    page.locator(".ch-start").click()
    expect(page.locator(".reader.is-ready")).to_be_visible()

    # Touch/mouse opening shouldn't summon a keyboard. The keyboard shortcut should.
    page.locator(".rd-contents").click()
    expect(search).not_to_be_focused()
    expect(page.locator(".rd-ch-item.current")).to_be_in_viewport()
    page.keyboard.press("/")
    expect(search).to_be_focused()
    search.fill("Next")
    stars.click()
    expect(page.locator(".rd-ch-item:visible")).to_contain_text("第32话")
    locate.click()
    expect(page.locator(".rd-ch-item.current")).to_be_in_viewport()
    expect(search).to_have_value("")
    expect(stars).to_have_attribute("aria-pressed", "false")
    assert_fits(page, ".rd-top", ".rd-drawer", ".rd-ch-list", ".rd-end-nav")
    page.keyboard.press("Escape")
    expect(page.locator(".rd-contents")).to_be_focused()
    page.keyboard.press("c")
    expect(search).to_be_focused()
    search.fill("31")
    page.keyboard.press("Escape")
    expect(search).to_have_value("")
    page.keyboard.press("Escape")
    expect(page.locator(".rd-drawer.open")).to_have_count(0)


def test_reader_panels_and_immersive_scroll(page: Page, long_book: None) -> None:
    page.set_viewport_size({"width": 667, "height": 320})
    page.goto(CHAPTER)
    expect(page.locator(".reader.is-ready .rd-page.loaded")).to_have_count(3)
    page.mouse.move(330, 150)
    page.mouse.wheel(0, 350)
    expect(page.locator(".reader.hud-open")).to_have_count(0)
    page.wait_for_function("window.scrollY === 350")
    page.mouse.click(330, 150)
    expect(page.locator(".rd-top")).to_be_visible()
    y = page.evaluate("scrollY")
    assert y > 0
    page.locator(".rd-preferences").click()
    expect(page.locator(".rd-sheet.open")).to_be_visible()
    assert_fits(page, ".rd-top", ".rd-bottom", ".rd-sheet")
    # The short landscape sheet can scroll, but the page behind it must stay put.
    expect(page.locator(".rd-sheet.open")).to_be_in_viewport(ratio=1)
    page.mouse.move(350, 220)
    page.mouse.wheel(0, 800)
    page.wait_for_function("document.querySelector('.rd-sheet').scrollTop > 0")
    page.keyboard.press("c")
    expect(page.locator(".rd-ch-item.current")).to_be_in_viewport()
    expect(page.locator(".rd-sheet.open")).to_have_count(0)
    page.mouse.move(30, 160)
    page.mouse.wheel(0, 500)
    page.locator(".rd-backdrop").click(position={"x": 30, "y": 160})
    expect(page.locator(".rd-drawer.open")).to_have_count(0)
    expect(page.locator(".rd-top")).to_be_visible()
    assert page.evaluate("scrollY") == y
    page.keyboard.press("Escape")
    expect(page.locator(".rd-top")).to_be_hidden()
    page.keyboard.press("Escape")
    expect(page.locator(".rd-top")).to_be_visible()


def test_scrub_preview_revert_and_commit(page: Page, fake: Fake) -> None:
    page.set_viewport_size(PHONE)
    page.add_init_script("""localStorage.setItem('manga-atlas.reader', '{"mode":"ltr"}')""")
    page.goto(CHAPTER)
    first = page.locator('.rd-page.loaded[data-page="0"]')
    expect(first).to_be_visible()
    slider = page.locator(".rd-bottom .rd-slider")
    rect = slider.bounding_box()
    assert rect
    start = rect["x"] + 9
    y = rect["y"] + rect["height"] / 2
    end = rect["x"] + rect["width"] - 9
    page.mouse.move(start, y)
    page.mouse.down()
    page.mouse.move(end, y, steps=4)
    expect(page.locator(".reader.seeking .rd-pill")).to_have_text("3 / 3")
    expect(first).to_be_visible()
    page.mouse.move(start, y, steps=4)
    page.mouse.up()
    expect(page.locator(".reader.seeking")).to_have_count(0)
    expect(slider).to_have_attribute("aria-valuetext", "1 / 3")
    assert not any(w["page"] != 0 for w in fake.progress_writes)
    page.mouse.down()
    page.mouse.move((start + end) / 2, y, steps=4)
    expect(page.locator(".reader.seeking .rd-pill")).to_have_text("2 / 3")
    expect(first).to_be_visible()
    page.mouse.up()
    expect(page.locator('.rd-page.loaded[data-page="1"]')).to_be_visible()
    expect(page.locator(".reader.seeking")).to_have_count(0)
    slider.focus()
    page.keyboard.press("Escape")
    expect(page.locator(".rd-bottom")).to_be_hidden()
    page.keyboard.press("ArrowRight")
    expect(page.locator('.rd-page.loaded[data-page="2"]')).to_be_visible()
    expect(page.locator(".rd-bottom")).to_be_hidden()


def test_failed_spread_fits_both_retry_buttons(page: Page, fake: Fake) -> None:
    page.set_viewport_size(PHONE)
    page.add_init_script("""localStorage.setItem('manga-atlas.reader', '{"mode":"spread"}')""")
    fake.chapter_state[51011] = {"page": 1}
    pattern = re.compile(r"/manga/5101/chapter/1/page/[12](?:\?.*)?$")
    page.route(pattern, lambda route: route.fulfill(status=503, body=""))
    page.goto(CHAPTER)
    buttons = page.locator(".rd-single.is-spread .rd-retry")
    expect(buttons).to_have_count(2)
    for button in buttons.all():
        expect(button).to_be_in_viewport(ratio=1)
        assert button.evaluate("el => el.scrollWidth <= el.clientWidth")
    page.unroute(pattern)
    buttons.first.click()
    expect(page.locator(".rd-page.loaded")).to_have_count(1)
    expect(buttons).to_have_count(1)
