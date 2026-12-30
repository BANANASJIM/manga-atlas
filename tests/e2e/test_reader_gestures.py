"""Native touchscreen input in paged and vertical reader modes, using only the fake server."""

from __future__ import annotations

import pytest
from playwright.sync_api import CDPSession, Page, expect

from .fake_backend import Fake

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.browser_context_args(has_touch=True, viewport={"width": 390, "height": 844}),
]


@pytest.fixture
def paged(page: Page, fake: Fake) -> Page:
    page.add_init_script(
        """localStorage.setItem('manga-atlas.reader', JSON.stringify({mode: 'rtl'}))"""
    )
    page.goto("/read/5101/51011?work=101")
    expect(page.locator(".rd-single .rd-page.loaded")).to_be_visible()
    return page


def test_edge_double_tap_and_single_turn(paged: Page) -> None:
    page = paged
    label = page.locator(".rd-page-num")
    # The old 220ms click handler flipped the page before the 280ms double-tap window closed.
    page.touchscreen.tap(50, 360)
    page.wait_for_timeout(230)
    page.touchscreen.tap(50, 360)
    expect(page.locator(".rd-single.zoomed")).to_be_visible()
    page.wait_for_timeout(340)
    expect(label).to_have_text("1 / 3")
    page.touchscreen.tap(50, 360)
    page.touchscreen.tap(50, 360)
    expect(page.locator(".rd-single.zoomed")).to_have_count(0)
    page.wait_for_timeout(340)
    expect(label).to_have_text("1 / 3")
    page.touchscreen.tap(50, 360)
    expect(label).to_have_text("2 / 3")
    expect(page.locator(".reader.hud-open")).to_have_count(0)
    page.touchscreen.tap(195, 360)
    expect(page.locator(".reader.hud-open")).to_be_visible()


def test_zoomed_toolbar_and_tap_zones(paged: Page) -> None:
    page = paged
    page.set_viewport_size({"width": 844, "height": 390})
    toolbar = page.locator(".rd-top")
    zoom = page.locator(".rd-single.zoomed")
    page.touchscreen.tap(422, 195)
    page.touchscreen.tap(422, 195)
    expect(zoom).to_be_visible()
    page.touchscreen.tap(422, 195)
    expect(toolbar).to_be_hidden()
    expect(page.locator(".rd-zoom-tag")).to_be_visible()

    # Rotate and pan to the far right. Tap zones stay anchored to the screen.
    page.set_viewport_size({"width": 390, "height": 844})
    page.mouse.move(345, 360)
    page.mouse.down()
    page.mouse.move(30, 360, steps=4)
    page.mouse.up()
    page.wait_for_function(
        "Math.abs(document.querySelector('.rd-img').getBoundingClientRect().right - 390) < 1"
    )
    page.touchscreen.tap(50, 360)
    page.wait_for_timeout(340)
    expect(toolbar).to_be_hidden()
    expect(page.locator(".rd-page-num")).to_have_text("1 / 3")
    expect(zoom).to_be_visible()
    page.touchscreen.tap(195, 360)
    expect(toolbar).to_be_visible()
    expect(zoom).to_be_visible()
    page.touchscreen.tap(195, 360)
    page.touchscreen.tap(195, 360)
    expect(zoom).to_have_count(0)
    expect(toolbar).to_be_visible()


def _touch(cdp: CDPSession, kind: str, *xs: int) -> None:
    cdp.send(
        "Input.dispatchTouchEvent",
        {"type": f"touch{kind}", "touchPoints": [{"x": x, "y": 175} for x in xs]},
    )


@pytest.mark.only_browser("chromium")
def test_touch_pan_swipe_and_cancel(paged: Page) -> None:
    page = paged
    cdp = page.context.new_cdp_session(page)
    label = page.locator(".rd-page-num")
    # A second finger and a cancelled swipe both cancel any pending edge tap.
    page.touchscreen.tap(50, 175)
    _touch(cdp, "Start", 50)
    _touch(cdp, "Start", 50, 230)
    _touch(cdp, "End")
    _touch(cdp, "Start", 50)
    _touch(cdp, "Move", 260)
    _touch(cdp, "Cancel")
    page.wait_for_timeout(340)
    expect(label).to_have_text("1 / 3")
    expect(page.locator(".rd-single.zoomed")).to_have_count(0)

    # A rightward swipe advances exactly one RTL page and hides the bars.
    _touch(cdp, "Start", 50)
    _touch(cdp, "Move", 260)
    _touch(cdp, "End")
    expect(label).to_have_text("2 / 3")
    expect(page.locator(".reader.hud-open")).to_have_count(0)
    page.wait_for_timeout(340)
    expect(label).to_have_text("2 / 3")

    # Zoom near the left edge, then reach the far right and back without changing pages.
    page.touchscreen.tap(50, 360)
    page.touchscreen.tap(50, 360)
    expect(page.locator(".rd-single.zoomed")).to_be_visible()
    for start, finish, edge, coord in ((368, 25, "right", 390), (25, 368, "left", 0)):
        for _ in range(2):
            _touch(cdp, "Start", start)
            _touch(cdp, "Move", finish)
            _touch(cdp, "End")
        page.wait_for_function(
            """([edge, x]) => {
                const rect = document.querySelector('.rd-single .rd-img').getBoundingClientRect();
                return Math.abs(rect[edge] - x) < 1;
            }""",
            arg=[edge, coord],
            timeout=1500,
        )
    page.touchscreen.tap(195, 360)
    expect(page.locator(".reader.hud-open")).to_be_visible()
    expect(label).to_have_text("2 / 3")
    expect(page.locator(".rd-single.zoomed")).to_be_visible()

    # The browser must still own a two-finger pinch, even at the reader's 2x zoom.
    _touch(cdp, "Start", 135, 235)
    for gap in (60, 75, 95, 120):
        _touch(cdp, "Move", 185 - gap, 185 + gap)
    _touch(cdp, "End")
    page.wait_for_function("window.visualViewport.scale > 1", timeout=1500)
    # A subsequent one-finger pan must move the viewport, not the app's zoom layer.
    origin = page.evaluate("window.visualViewport.pageLeft")
    _touch(cdp, "Start", 135)
    for x in (120, 110, 90, 60, 30):
        _touch(cdp, "Move", x)
    _touch(cdp, "End")
    page.wait_for_function("x => window.visualViewport.pageLeft > x", arg=origin, timeout=1500)
    expect(label).to_have_text("2 / 3")


def _drag(page: Page, cdp: CDPSession, points: list[tuple[int, int]], step_ms: int = 12) -> None:
    x0, y0 = points[0]
    cdp.send(
        "Input.dispatchTouchEvent",
        {"type": "touchStart", "touchPoints": [{"x": x0, "y": y0}]},
    )
    for x, y in points[1:]:
        page.wait_for_timeout(step_ms)
        cdp.send(
            "Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y}]}
        )
    page.wait_for_timeout(step_ms)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})


def _open_vertical_bottom(page: Page, chapter_id: int = 51011) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"/read/5101/{chapter_id}?work=101")
    expect(page.locator(".reader.is-ready .rd-page.loaded")).to_have_count(3)
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    expect(page.locator(".rd-page-num")).to_have_text("3 / 3")
    expect(page.locator(".rd-pull-hint")).to_be_visible()


@pytest.mark.only_browser("chromium")
def test_vertical_real_touch_pull_edge_cases(page: Page, fake: Fake) -> None:
    cdp = page.context.new_cdp_session(page)

    # 1. Pull starting on an inline end-nav button and cancelling neither clicks nor toggles HUD.
    _open_vertical_bottom(page, 51011)
    page.mouse.move(195, 400)
    page.mouse.wheel(0, -40)
    expect(page.locator(".reader.hud-open")).to_have_count(0)
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    expect(page.locator(".rd-page-num")).to_have_text("3 / 3")
    btn_box = page.locator(".rd-end-nav button", has_text="下一话").bounding_box()
    assert btn_box
    bx = round(btn_box["x"] + btn_box["width"] / 2)
    by = round(btn_box["y"] + btn_box["height"] / 2)
    cdp.send(
        "Input.dispatchTouchEvent",
        {"type": "touchStart", "touchPoints": [{"x": bx, "y": by}]},
    )
    for dy in (30, 70, 120):
        page.wait_for_timeout(12)
        cdp.send(
            "Input.dispatchTouchEvent",
            {"type": "touchMove", "touchPoints": [{"x": bx, "y": by - dy}]},
        )
    expect(page.locator(".rd-pull-hint")).to_have_class("rd-pull-hint active ready")
    transform = page.locator(".rd-vertical").evaluate("el => el.style.transform")
    assert transform.startswith("translateY")
    for dy in (60, 10, 0):
        page.wait_for_timeout(12)
        cdp.send(
            "Input.dispatchTouchEvent",
            {"type": "touchMove", "touchPoints": [{"x": bx, "y": by - dy}]},
        )
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    page.wait_for_timeout(200)
    expect(page.locator(".rd-ch")).to_have_text("第1话")
    expect(page.locator(".reader.hud-open")).to_have_count(0)
    assert page.locator(".rd-vertical").evaluate("el => el.style.transform") == ""

    # 2. Swiping downward from the bottom still scrolls back up smoothly.
    sy_bottom = page.evaluate("window.scrollY")
    _drag(page, cdp, [(195, 300), (195, 420), (195, 560), (195, 680)])
    page.wait_for_timeout(250)
    assert page.evaluate("window.scrollY") < sy_bottom - 100
    expect(page.locator(".rd-ch")).to_have_text("第1话")

    # 3. Fast 120Hz flick starting on the end-nav button advances with zero fling carry-over,
    #    and the user can immediately scroll the newly opened chapter.
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    expect(page.locator(".rd-page-num")).to_have_text("3 / 3")
    page.wait_for_timeout(200)  # let prefetch of chapter 2 settle
    with page.expect_response("**/api/reader/chapter/51012/progress"):
        _drag(
            page,
            cdp,
            [(bx, by), (bx, by - 90), (bx, by - 190), (bx, by - 300), (bx, by - 420)],
            step_ms=4,
        )
    page.wait_for_url("**/read/5101/51012?work=101")
    expect(page.locator(".rd-ch")).to_have_text("第2话")
    page.wait_for_timeout(420)
    assert page.evaluate("window.scrollY") == 0
    expect(page.locator(".rd-page-num")).to_have_text("1 / 3")
    assert fake.chapter_state[51011]["is_read"] is True
    assert fake.chapter_state[51012]["is_read"] is False

    # 4. Immediate touch scroll right after entering the chapter works without snapping back.
    _drag(page, cdp, [(195, 660), (195, 520), (195, 380), (195, 240)])
    page.wait_for_timeout(200)
    assert page.evaluate("window.scrollY") > 150

    # 5. Dynamic mobile toolbar height shrink at bottom keeps the reader pinned so pull works,
    #    and a curved one-handed thumb arc still advances cleanly.
    _open_vertical_bottom(page, 51011)
    page.set_viewport_size({"width": 390, "height": 764})
    page.wait_for_timeout(80)
    gap = page.evaluate("document.documentElement.scrollHeight - (scrollY + innerHeight)")
    assert gap <= 2
    with page.expect_response("**/api/reader/chapter/51012/progress"):
        _drag(
            page,
            cdp,
            [(260, 620), (240, 608), (220, 594), (212, 575), (210, 535), (210, 495), (210, 455)],
        )
    page.wait_for_url("**/read/5101/51012?work=101")
    expect(page.locator(".rd-ch")).to_have_text("第2话")
    assert page.evaluate("window.scrollY") == 0
    # Immediate touch scroll during the post-transition guard window is never blocked.
    page.wait_for_timeout(50)
    _drag(page, cdp, [(195, 660), (195, 520), (195, 380), (195, 240)])
    page.wait_for_timeout(180)
    assert page.evaluate("window.scrollY") > 150

    # 6. Pulling when the pull hint is fully visible (inside bottom padding) scrolls to true
    #    bottom naturally first, and a deliberate pull still advances.
    _open_vertical_bottom(page, 51012)
    pad_below = page.evaluate(
        "() => {"
        "  const rect = document.querySelector('.rd-pull-hint').getBoundingClientRect();"
        "  return document.documentElement.scrollHeight - (scrollY + rect.bottom);"
        "}"
    )
    page.evaluate(
        "gap => window.scrollTo("
        "  0, document.documentElement.scrollHeight - window.innerHeight - gap"
        ")",
        int(pad_below),
    )
    page.wait_for_timeout(80)
    # Short scroll inside bottom padding moves naturally without locking into pull mode.
    sy_pad = page.evaluate("window.scrollY")
    _drag(page, cdp, [(380, 560), (380, 548), (380, 535)])
    page.wait_for_timeout(150)
    assert page.evaluate("window.scrollY") > sy_pad
    expect(page.locator(".rd-ch")).to_have_text("第2话")

    # Right-side scroll back up after a 5px upward thumb wobble must never freeze.
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_timeout(80)
    sy_end = page.evaluate("window.scrollY")
    _drag(page, cdp, [(382, 360), (382, 355), (382, 430), (382, 540), (382, 660)])
    page.wait_for_timeout(200)
    assert page.evaluate("window.scrollY") < sy_end - 100
    expect(page.locator(".rd-ch")).to_have_text("第2话")

    # Right-edge pull-up starting inside bottom padding (x = 382 on 390px screen) scrolls
    # through the remaining padding and advances cleanly to chapter 3.
    page.evaluate(
        "gap => window.scrollTo("
        "  0, document.documentElement.scrollHeight - window.innerHeight - gap"
        ")",
        int(pad_below),
    )
    page.wait_for_timeout(80)
    with page.expect_response("**/api/reader/chapter/51013/progress"):
        _drag(page, cdp, [(382, 640), (382, 580), (382, 510), (382, 440), (382, 370)])
    page.wait_for_url("**/read/5101/51013?work=101")
    expect(page.locator(".rd-ch")).to_have_text("第3话")
    assert page.evaluate("window.scrollY") == 0
