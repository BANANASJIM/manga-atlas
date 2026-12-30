"""Keyboard navigation and focus in the full-screen desktop reader."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from .fake_backend import Fake

pytestmark = pytest.mark.e2e
CHAPTER = "/read/5101/51011?work=101"
PROGRESS = "**/api/reader/chapter/51011/progress"


def test_tab_through_toolbar_does_not_finish_chapter(page: Page, fake: Fake) -> None:
    with page.expect_response(PROGRESS):
        page.goto(CHAPTER)
    expect(page.locator(".reader.is-ready .rd-page.loaded")).to_have_count(3)
    page.mouse.move(400, 300)
    page.mouse.wheel(0, 300)
    expect(page.locator(".rd-top")).to_be_hidden()
    y = page.evaluate("scrollY")
    assert y > 0
    page.keyboard.press("Escape")
    expect(page.locator(".rd-top")).to_be_visible()
    page.locator(".rd-preferences").focus()
    page.keyboard.press("Tab")
    expect(page.locator(".rd-bottom .rd-slider")).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator(".rd-bottom button:enabled")).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator(".rd-end-btns button")).not_to_be_focused()
    assert page.evaluate("scrollY") == y
    expect(page.locator(".rd-page-num")).to_have_text("1 / 3")
    assert not any(w["is_read"] for w in fake.progress_writes)


@pytest.mark.parametrize("key", ["End", "PageDown", "Space"])
def test_vertical_keyboard_reading(page: Page, fake: Fake, key: str) -> None:
    with page.expect_response(PROGRESS):
        page.goto(CHAPTER)
    expect(page.locator(".reader.is-ready .rd-page.loaded")).to_have_count(3)
    if key == "End":
        page.keyboard.press("c")
        page.keyboard.press("Escape")
        expect(page.locator(".rd-contents")).to_be_focused()
    with page.expect_response(PROGRESS):
        for _ in range(1 if key == "End" else 10):
            page.keyboard.press(key)
    expect(page.locator(".rd-top")).to_be_hidden()
    expect(page.locator(".rd-page-num")).to_have_text("3 / 3")
    expect(page.locator(".rd-end-btns")).to_be_in_viewport()
    assert fake.chapter_state[51011]["is_read"] is True
    # The inline action remains reachable at the end of the chapter.
    page.keyboard.press("Tab")
    expect(page.locator(".rd-end-btns button")).to_be_focused()


def test_first_open_panel_focus_and_rtl_turns(page: Page, fake: Fake) -> None:
    page.goto(CHAPTER)
    expect(page.locator(".reader.is-ready .rd-page.loaded")).to_have_count(3)
    page.keyboard.press("c")
    search = page.get_by_role("searchbox")
    expect(search).to_be_focused()
    page.keyboard.press("1")
    expect(search).to_have_value("1")
    page.keyboard.press("Escape")
    expect(search).to_have_value("")
    page.keyboard.press("Escape")
    expect(page.locator(".rd-contents")).to_be_focused()
    page.keyboard.press("Tab")
    page.keyboard.press("Space")
    expect(page.locator(".rd-sheet.open")).to_be_focused()
    page.locator(".rd-opt", has_text="日漫右→左").press("Enter")
    expect(page.locator(".reader.mode-rtl")).to_be_visible()
    page.keyboard.press("ArrowLeft")
    expect(page.locator(".rd-page-num")).to_have_text("1 / 3")
    page.keyboard.press("Escape")
    expect(page.locator(".rd-preferences")).to_be_focused()
    page.keyboard.press("ArrowLeft")
    expect(page.locator(".rd-page-num")).to_have_text("2 / 3")
    page.keyboard.press("ArrowRight")
    expect(page.locator(".rd-page-num")).to_have_text("1 / 3")
    assert not any(w["is_read"] for w in fake.progress_writes)
