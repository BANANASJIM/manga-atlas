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


def test_updates_batch_download_spread_zoom_source_switch_and_status(
    page: Page, fake: Fake
) -> None:
    # Work page: favorite status selector + in-app source search & manual bind.
    page.goto("/work/101")
    page.locator(".fav-toggle").click()
    status_sel = page.locator("select.work-status")
    expect(status_sel).to_be_visible()
    with page.expect_response("**/api/favorites/101"):
        status_sel.select_option("reading")
    assert fake.favorite_statuses[101] == "reading"

    page.locator("button.src-search-toggle").click()
    expect(page.locator(".src-hit")).to_have_count(1)
    page.locator(".src-hit button", has_text="绑定到此作").click()
    expect(page.locator(".src-hit button", has_text="已绑定")).to_be_visible()

    # Favorites status tabs filter accurately.
    page.goto("/favorites")
    page.locator('.status-tabs button[data-status="reading"]').click()
    expect(page.locator('.hub-card[data-id="101"]')).to_be_visible()
    page.locator('.status-tabs button[data-status="done"]').click()
    expect(page.locator(".empty-sub")).to_have_text("当前状态暂无作品")

    # Updates page shows library updates, polls refresh progress in place, and marks read.
    fake.update_polls = [
        {"is_running": True, "finished": 1, "total": 3},
        {"is_running": False, "finished": 3, "total": 3},
    ]
    page.goto("/updates")
    expect(page.locator(".hub-head h1")).to_have_text("追更动态")
    first_card = page.locator(".hub-card.is-unread").first
    expect(first_card).to_be_visible()
    cid = first_card.get_attribute("data-chapter-id")
    refresh_btn = page.locator(".hub-head button", has_text="检查更新")
    refresh_btn.click()
    expect(page.locator(".hub-head button", has_text="检查更新")).to_be_enabled(timeout=6000)
    expect(page.locator(".hub-card").first).to_be_visible()
    assert fake.update_refreshes == 1
    target_card = page.locator(f'.hub-card[data-chapter-id="{cid}"]')
    target_card.locator("button.hub-mark").click()
    expect(target_card).to_have_class(re.compile(r"\bis-read\b"))

    # Chapter index: batch mark read, bookmark, pre-cache download, and resume update.
    page.goto("/read/5101?work=101")
    ch2 = page.locator('.ch-item[data-chapter-id="51012"]')
    ch2.locator('button[aria-label="标至此处已读"]').click()
    expect(page.locator('.ch-item[data-chapter-id="51011"]')).to_have_class(re.compile(r"\bread\b"))
    expect(ch2).to_have_class(re.compile(r"\bread\b"))
    expect(page.locator(".ch-start")).to_contain_text("第3话")
    ch2.locator('button[aria-label="加书签"]').click()
    expect(ch2.locator('button[aria-label="已加书签"]')).to_be_visible()
    with page.expect_response("**/api/reader/chapters/download"):
        page.locator(".ch-actions button", has_text="缓存后").click()
    expect(page.locator(".ch-actions button", has_text="已加入 1 话缓存")).to_be_disabled()
    assert fake.downloads == [[51013]]

    # Reader pro controls: spread mode, background theme, double-click zoom (no edge flip),
    # reset pill / double-click exit, and in-reader source switch with uninitialized target.
    fake.uninit_mangas.add(7777)
    page.goto("/read/5101/51012?work=101")
    page.locator('.rd-top button[aria-label="阅读设置"]').click()
    page.locator(".rd-opt", has_text="日漫双页").click()
    expect(page.locator(".reader")).to_have_class(re.compile(r"\bmode-spread\b"))
    page.locator(".rd-opt", has_text="深灰").click()
    expect(page.locator(".reader")).to_have_class(re.compile(r"\bbg-gray\b"))
    page.locator(".rd-backdrop").click(position={"x": 20, "y": 120})
    # Double-click near the left edge zooms without flipping pages, and a second double-click exits.
    expect(page.locator(".rd-page-num")).to_have_text("1 / 3")
    page.mouse.dblclick(40, 260)
    expect(page.locator(".rd-single")).to_have_class(re.compile(r"\bzoomed\b"))
    page.wait_for_timeout(300)
    expect(page.locator(".rd-page-num")).to_have_text("1 / 3")
    page.mouse.dblclick(40, 260)
    expect(page.locator(".rd-single")).not_to_have_class(re.compile(r"\bzoomed\b"))
    page.wait_for_timeout(300)
    expect(page.locator(".rd-page-num")).to_have_text("1 / 3")
    # Reset pill also exits zoom.
    page.mouse.dblclick(300, 300)
    expect(page.locator(".rd-zoom-tag")).to_be_visible()
    page.locator(".rd-zoom-tag").click()
    expect(page.locator(".rd-single")).not_to_have_class(re.compile(r"\bzoomed\b"))

    # In-reader source switch refreshes the manually bound uninitialized manga and lands on ch 2.
    page.locator('.rd-top button[aria-label="阅读设置"]').click()
    page.locator(".rd-opts-wrap .rd-opt", has_text="中文源甲").click()
    page.wait_for_url("**/read/7777/77772?work=101")
    expect(page.locator(".rd-ch")).to_have_text("第2话")


def test_vertical_next_chapter_resets_scroll_to_page_one(page: Page, fake: Fake) -> None:
    """Advancing from bottom of vertical chapter starts on p.1 even if next had stale progress;
    direct open still resumes saved page without +1 overshoot."""
    # Pre-pollute chapter 2 with a non-zero last_page_read to prove sequential next starts at p.1.
    fake.chapter_state[51012] = {"page": 2, "is_read": False}
    page.set_viewport_size(MOBILE)
    page.goto("/read/5101/51011?work=101")
    expect(page.locator(".rd-vertical .rd-img")).to_have_count(3)
    page.wait_for_function(
        "Array.from(document.querySelectorAll('.rd-vertical .rd-img')).every(i => i.complete)"
    )
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    expect(page.locator(".rd-page-num")).to_have_text("3 / 3")
    assert page.evaluate("window.scrollY") > 400

    # Advance to prefetched chapter 2 from the bottom button: must land at top (page 1), unread.
    with page.expect_response("**/api/reader/chapter/51012/progress"):
        page.locator(".rd-end-nav button", has_text="下一话").click()
    page.wait_for_url("**/read/5101/51012?work=101")
    expect(page.locator(".rd-ch")).to_have_text("第2话")
    page.wait_for_timeout(200)
    assert page.evaluate("window.scrollY") == 0
    expect(page.locator(".rd-page-num")).to_have_text("1 / 3")
    assert fake.chapter_state[51011]["is_read"] is True
    assert fake.chapter_state[51012]["page"] == 0
    assert fake.chapter_state[51012]["is_read"] is False

    # Direct open of an unfinished chapter with saved page 1 resumes at 2 / 3 (no overshoot).
    fake.chapter_state[51012] = {"page": 1, "is_read": False}
    page.goto("/read/5101/51012?work=101")
    expect(page.locator(".rd-vertical .rd-img")).to_have_count(3)
    page.wait_for_function(
        "Array.from(document.querySelectorAll('.rd-vertical .rd-img')).every(i => i.complete)"
    )
    page.wait_for_timeout(200)
    expect(page.locator(".rd-page-num")).to_have_text("2 / 3")


def test_vertical_pull_and_wheel_overscroll_advances_chapter(page: Page, fake: Fake) -> None:
    """Pulling up past bottom on mobile touch or overscrolling wheel opens next chapter at p.1,
    while rejecting mid-page swipes, pull cancellations, pinch, horizontal swipes & inertia."""
    page.set_viewport_size(MOBILE)
    page.goto("/read/5101/51011?work=101")
    expect(page.locator(".rd-vertical .rd-img")).to_have_count(3)
    page.wait_for_function(
        "Array.from(document.querySelectorAll('.rd-vertical .rd-img')).every(i => i.complete)"
    )

    # 1. Single swipe starting above bottom does NOT trigger next chapter even if it crosses bottom.
    page.evaluate(
        "window.scrollTo(0, document.documentElement.scrollHeight - window.innerHeight - 80)"
    )
    page.evaluate("""() => {
      const mk = (type, x, y) => {
        const t = new Touch({ identifier: 10, target: document.body, clientX: x, clientY: y });
        return new TouchEvent(type, {
          bubbles: true, cancelable: true,
          touches: type === 'touchend' ? [] : [t], changedTouches: [t],
        });
      };
      document.body.dispatchEvent(mk('touchstart', 180, 560));
      window.scrollTo(0, document.documentElement.scrollHeight);
      document.body.dispatchEvent(mk('touchmove', 180, 420));
      document.body.dispatchEvent(mk('touchend', 180, 420));
    }""")
    expect(page.locator(".rd-ch")).to_have_text("第1话")

    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    expect(page.locator(".rd-page-num")).to_have_text("3 / 3")
    expect(page.locator(".rd-pull-text")).to_contain_text("继续下滑进入下一话")

    # 2. Pull >= threshold shows ready prompt, then dragging back down cancels & resets fill.
    page.evaluate("""() => {
      const mk = (type, x, y, id = 11) => {
        const t = new Touch({ identifier: id, target: document.body, clientX: x, clientY: y });
        return new TouchEvent(type, {
          bubbles: true, cancelable: true,
          touches: type === 'touchend' || type === 'touchcancel' ? [] : [t], changedTouches: [t],
        });
      };
      document.body.dispatchEvent(mk('touchstart', 180, 520));
      document.body.dispatchEvent(mk('touchmove', 180, 410));
    }""")
    expect(page.locator(".rd-pull-hint")).to_have_class(re.compile(r"\bready\b"))
    expect(page.locator(".rd-pull-text")).to_contain_text("松手进入下一话")
    page.evaluate("""() => {
      const mk = (type, x, y, id = 11) => {
        const t = new Touch({ identifier: id, target: document.body, clientX: x, clientY: y });
        return new TouchEvent(type, {
          bubbles: true, cancelable: true,
          touches: type === 'touchend' ? [] : [t], changedTouches: [t],
        });
      };
      document.body.dispatchEvent(mk('touchmove', 180, 515));
      document.body.dispatchEvent(mk('touchend', 180, 515));
    }""")
    expect(page.locator(".rd-ch")).to_have_text("第1话")
    expect(page.locator(".rd-pull-hint")).not_to_have_class(re.compile(r"\bready\b"))

    # 3. Adding a second finger mid-pull (pinch) resets the pull indicator.
    page.evaluate("""() => {
      const mkT = (id, x, y) => new Touch({
        identifier: id, target: document.body, clientX: x, clientY: y,
      });
      const fire = (type, ts, ch) => document.body.dispatchEvent(
        new TouchEvent(type, { bubbles: true, touches: ts, changedTouches: ch })
      );
      const t1 = mkT(12, 180, 520);
      const t1m = mkT(12, 180, 420);
      const t2 = mkT(13, 240, 460);
      fire('touchstart', [t1], [t1]);
      fire('touchmove', [t1m], [t1m]);
      fire('touchstart', [t1m, t2], [t2]);
    }""")
    expect(page.locator(".rd-pull-hint")).not_to_have_class(re.compile(r"\bready\b"))

    # 4. Horizontal swipe & touchcancel do not advance.
    page.evaluate("""() => {
      const mk = (type, x, y, id) => {
        const t = new Touch({ identifier: id, target: document.body, clientX: x, clientY: y });
        return new TouchEvent(type, {
          bubbles: true, cancelable: true,
          touches: type === 'touchend' || type === 'touchcancel' ? [] : [t], changedTouches: [t],
        });
      };
      document.body.dispatchEvent(mk('touchstart', 180, 520, 14));
      document.body.dispatchEvent(mk('touchmove', 320, 420, 14));
      document.body.dispatchEvent(mk('touchend', 320, 420, 14));
      document.body.dispatchEvent(mk('touchstart', 180, 520, 15));
      document.body.dispatchEvent(mk('touchmove', 180, 410, 15));
      document.body.dispatchEvent(mk('touchcancel', 180, 410, 15));
    }""")
    expect(page.locator(".rd-ch")).to_have_text("第1话")

    # 5. Deliberate pull starting at bottom advances to chapter 2 at page 1 (scrollY == 0).
    with page.expect_response("**/api/reader/chapter/51012/progress"):
        page.evaluate("""() => {
          const mk = (type, y) => {
            const t = new Touch({
              identifier: 16, target: document.body, clientX: 180, clientY: y,
            });
            return new TouchEvent(type, {
              bubbles: true, cancelable: true,
              touches: type === 'touchend' ? [] : [t], changedTouches: [t],
            });
          };
          document.body.dispatchEvent(mk('touchstart', 520));
          document.body.dispatchEvent(mk('touchmove', 410));
          document.body.dispatchEvent(mk('touchend', 410));
        }""")
    page.wait_for_url("**/read/5101/51012?work=101")
    expect(page.locator(".rd-ch")).to_have_text("第2话")
    page.wait_for_timeout(150)
    assert page.evaluate("window.scrollY") == 0
    expect(page.locator(".rd-page-num")).to_have_text("1 / 3")
    assert fake.chapter_state[51011]["is_read"] is True
    assert fake.chapter_state[51012]["is_read"] is False

    # 6. Continuous trackpad-like wheel stream across bottom arrival does NOT auto-advance.
    page.wait_for_function(
        "Array.from(document.querySelectorAll('.rd-vertical .rd-img')).every(i => i.complete)"
    )
    page.mouse.move(180, 400)
    page.mouse.wheel(0, 40)
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    expect(page.locator(".rd-page-num")).to_have_text("3 / 3")
    for _ in range(8):
        page.wait_for_timeout(45)
        page.mouse.wheel(0, 60)
    expect(page.locator(".rd-ch")).to_have_text("第2话")

    # 7. After pausing, deliberate downward wheel advances to ch 3 AND absorbs trailing momentum.
    page.wait_for_timeout(380)
    with page.expect_response("**/api/reader/chapter/51013/progress"):
        for _ in range(3):
            page.mouse.wheel(0, 100)
        # Trailing momentum ticks immediately after crossing threshold must not scroll ch 3 down.
        page.wait_for_timeout(20)
        page.mouse.wheel(0, 100)
        page.wait_for_timeout(20)
        page.mouse.wheel(0, 100)
    page.wait_for_url("**/read/5101/51013?work=101")
    expect(page.locator(".rd-ch")).to_have_text("第3话")
    page.wait_for_timeout(150)
    assert page.evaluate("window.scrollY") == 0
    expect(page.locator(".rd-page-num")).to_have_text("1 / 3")
    assert fake.chapter_state[51012]["is_read"] is True
    assert fake.chapter_state[51013]["is_read"] is False
    # Final chapter has no pull hint.
    expect(page.locator(".rd-pull-hint")).to_have_count(0)
