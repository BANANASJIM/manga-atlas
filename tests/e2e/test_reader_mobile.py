"""Built-in reader, reading history, favorites hub and mobile viewport flows."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from .fake_backend import Fake

pytestmark = pytest.mark.e2e

MOBILE = {"width": 390, "height": 844}


def test_builtin_reader_progress_history_and_favorites(page: Page, fake: Fake) -> None:
    page.goto("/work/101")
    page.locator(".fav-toggle").click()
    expect(page.locator(".fav-toggle")).to_have_text("★已收藏")

    # Open the built-in chapter list from 在哪读.
    page.locator(".where li.src.yes a.read").click()
    page.wait_for_url("**/read/5101?work=101")
    expect(page.locator("h1.ch-title")).to_have_text("终将成为你")
    expect(page.locator(".ch-item")).to_have_count(3)

    # Toggle library membership on the chapter page.
    lib = page.locator(".ch-actions button", has_text="加入书架")
    lib.click()
    expect(page.locator(".ch-actions button", has_text="已在书架")).to_be_visible()
    assert 5101 in fake.in_library

    # Start chapter 1 in full-screen reader.
    page.locator(".ch-start").click()
    page.wait_for_url("**/read/5101/51011?work=101")
    expect(page.locator("body")).to_have_class("in-reader")
    expect(page.locator(".rd-vertical .rd-img")).to_have_count(3)
    expect(page.locator(".rd-page-num")).to_have_text("1 / 3")

    # Switch to RTL single-page mode, test fit toggle without losing page, close via backdrop.
    page.locator('.rd-top button[aria-label="阅读设置"]').click()
    page.locator(".rd-opt", has_text="适中").click()
    expect(page.locator(".reader")).to_have_class(re.compile(r"\bfit-compact\b"))
    page.locator(".rd-opt", has_text="适应宽").click()
    page.locator(".rd-opt", has_text="日漫右→左").click()
    expect(page.locator(".reader")).to_have_class(re.compile(r"\bmode-rtl\b"))
    # Keyboard page turn is blocked while settings sheet is open; Escape closes the sheet.
    page.keyboard.press(" ")
    expect(page.locator(".rd-page-num")).to_have_text("1 / 3")
    page.locator(".rd-backdrop").click(position={"x": 20, "y": 120})
    expect(page.locator(".rd-sheet.open")).to_have_count(0)
    expect(page.locator(".rd-single .rd-img")).to_have_count(1)
    page.keyboard.press(" ")
    expect(page.locator(".rd-page-num")).to_have_text("2 / 3")
    page.keyboard.press("ArrowLeft")  # RTL: left advances to page 3
    expect(page.locator(".rd-page-num")).to_have_text("3 / 3")

    # Next chapter button moves to chapter 2 and records progress immediately.
    with page.expect_response("**/api/reader/chapter/51012/progress"):
        page.locator(".rd-nav-btn", has_text="下一话").click()
    page.wait_for_url("**/read/5101/51012?work=101")
    expect(page.locator(".rd-ch")).to_have_text("第2话")

    # History page records the latest chapter and supports one-tap resume + delete.
    page.goto("/history")
    card = page.locator('.hub-card[data-manga-id="5101"]')
    expect(card).to_be_visible()
    expect(card.locator(".hub-title")).to_contain_text("终将成为你")
    expect(card.locator(".hub-prog")).to_contain_text("第2话")

    # Work page also offers 继续阅读.
    page.goto("/work/101")
    expect(page.locator(".where-resume-btn")).to_contain_text("继续阅读 · 第2话")

    # Favorites hub shows both Bangumi favorites (with progress) and Suwayomi shelf.
    page.goto("/favorites")
    fav_card = page.locator('.hub-card[data-id="101"]')
    expect(fav_card).to_be_visible()
    expect(fav_card.locator(".hub-prog")).to_contain_text("第2话")
    expect(page.locator('section[aria-label="Suwayomi 书架"] .hub-card').first).to_be_visible()

    # Removing one history entry clears it from /history.
    page.goto("/history")
    page.locator('.hub-card[data-manga-id="5101"] button.hub-del').click()
    expect(page.locator(".empty-title")).to_have_text("还没有阅读记录")


def test_mobile_viewport_navigation_filter_drawer_and_reader(page: Page, fake: Fake) -> None:
    page.set_viewport_size(MOBILE)
    page.goto("/")
    expect(page.locator(".grid a.card").first).to_be_visible()

    # Mobile uses bottom tabbar and has no horizontal overflow.
    expect(page.locator("#tabbar")).to_be_visible()
    expect(page.locator("#top-nav")).to_be_hidden()
    overflow = page.evaluate(
        "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert overflow <= 1

    # Filter drawer opens from 筛选 button, applies a tag, and updates the badge.
    filter_btn = page.locator("button.filter-toggle")
    expect(filter_btn).to_be_visible()
    filter_btn.click()
    expect(page.locator(".browse.facets-open")).to_be_visible()
    page.locator('.facet[data-group="tag:genre"] .more').click()
    page.locator('.facet[data-group="tag:genre"] .chip[data-name="百合"]').click()
    page.locator(".facets-mobile-head button", has_text="完成").click()
    expect(page.locator(".browse.facets-open")).to_have_count(0)
    expect(filter_btn.locator(".filter-count")).to_have_text("1")

    # Bottom tabbar navigates cleanly to 收藏 and 历史.
    page.locator('#tabbar [data-tab="favorites"]').click()
    page.wait_for_url("**/favorites")
    expect(page.locator(".hub-head h1")).to_have_text("收藏与书架")
    page.locator('#tabbar [data-tab="history"]').click()
    page.wait_for_url("**/history")
    expect(page.locator(".hub-head h1")).to_have_text("阅读历史")

    # Full-screen reader hides bottom tabbar and supports chapter drawer on mobile.
    page.goto("/read/5101/51011?work=101")
    expect(page.locator("#tabbar")).to_be_hidden()
    expect(page.locator(".rd-vertical .rd-img")).to_have_count(3)
    page.locator('.rd-top button[aria-label="章节"]').click()
    expect(page.locator(".rd-drawer.open")).to_be_visible()
    page.locator(".rd-ch-item button", has_text="第3话").click()
    page.wait_for_url("**/read/5101/51013?work=101")
    expect(page.locator(".rd-ch")).to_have_text("第3话")
