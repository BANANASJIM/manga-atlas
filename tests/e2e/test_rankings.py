"""Rankings, source links, deep links and the chapter update sort in discovery."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, Route, expect

from .fake_backend import Fake
from .helpers import has_query, total_text

pytestmark = pytest.mark.e2e


def test_board_navigation_and_sources(page: Page, fake: Fake) -> None:
    fake.favorites[101] = 1
    page.goto("/")
    tab = page.locator('#top-nav [data-tab="rankings"]')
    tab.click()
    page.get_by_role("link", name="排行", exact=True).click()
    page.wait_for_url(has_query(board="books"))
    expect(tab).to_have_attribute("aria-current", "page")
    expect(page.locator(".rank-meta a")).to_have_attribute("href", "https://example.org/books")
    expect(page.locator(".rank-meta time")).to_contain_text("2026-09-16")
    first = page.locator(".rank-item").first
    expect(first.locator(".rank-number")).to_have_text("1")
    expect(first.locator("img")).to_have_attribute("src", "/cover/101")
    expect(first.locator(".fav-mark")).to_have_text("★")
    expect(first).to_contain_text("仲谷鳰")
    expect(first).to_contain_text("2,760 人评分")
    expect(first.locator(".rank-note")).to_contain_text("小糸侑")
    page.get_by_role("link", name="读者票选 2026").click()
    expect(page.locator(".rank-results h2")).to_have_text("读者票选 2026")
    page.get_by_role("link", name="日本大奖").click()
    expect(page.locator(".rank-results h2")).to_have_text("年度漫画大赏")
    expect(page.locator(".rank-number")).to_have_count(0)
    page.get_by_role("link", name="社交热度").click()
    expect(first.locator(".rank-source")).to_have_attribute("href", "https://example.org/post")
    expect(first.locator(".rank-source")).to_have_attribute("target", "_blank")
    page.get_by_role("link", name="编辑推荐").click()
    expect(page.locator(".rank-results h2")).to_have_text("编辑部选书")
    missing = page.locator(".rank-work").last
    expect(missing.locator("img")).to_have_count(0)
    missing.click()
    page.wait_for_url(has_query(q="还未收录的漫画 & More"))
    page.go_back()
    expect(page.locator(".rank-results h2")).to_have_text("编辑部选书")
    page.keyboard.press("/")
    expect(page.locator("#q")).to_be_focused()


def test_rankings_filters_restore_and_share(page: Page, fake: Fake) -> None:
    page.add_init_script("""
        Object.defineProperty(navigator, 'share', {value: ({url}) => { window.shared = url; }});
    """)
    page.goto("/rankings")
    page.get_by_role("link", name="Bangumi").click()
    page.get_by_role("link", name="百合", exact=True).click()
    page.get_by_role("link", name="综合口碑").click()
    page.wait_for_url(has_query(board="acclaimed", genre="百合"))
    page.reload()
    expect(page.locator(".rank-results h2")).to_contain_text("百合")
    page.get_by_role("button", name="分享").click()
    assert page.evaluate("window.shared") == page.url
    with page.expect_response("**/api/rankings?board=acclaimed&genre=*"):
        page.get_by_role("button", name="刷新").click()
    work = page.locator(".rank-work").last
    work.scroll_into_view_if_needed()
    scroll = page.evaluate("scrollY")
    assert scroll > 0
    work.click()
    page.get_by_role("link", name="返回榜单").click()
    page.wait_for_url(has_query(board="acclaimed", genre="百合"))
    page.wait_for_function("y => Math.abs(scrollY - y) < 2", arg=scroll)
    page.get_by_role("link", name="纪实").click()
    expect(page.locator(".empty")).to_contain_text("暂无符合条件的作品")
    page.locator(".empty a").click()
    page.wait_for_url(has_query(board="acclaimed", genre=None))
    expect(page.locator(".rank-work").first).to_be_visible()


def test_rankings_retry_and_race(page: Page, fake: Fake) -> None:
    page.route("**/api/rankings*", lambda r: r.fulfill(status=503), times=1)
    page.goto("/rankings?board=bad")
    page.get_by_role("button", name="重试").click()
    page.get_by_role("link", name="查看默认榜单").click()
    pending: list[Route] = []
    page.route("**/api/rankings?board=posts", lambda route: pending.append(route))
    page.get_by_role("link", name="社交热度").click()
    expect(page.locator(".rankings .empty")).to_have_text("加载中…")
    page.get_by_role("link", name="日本大奖").click()
    expect(page.locator(".rank-results h2")).to_have_text("年度漫画大赏")
    pending.pop().fulfill(json=fake.rankings("posts", ""))
    expect(page.locator(".rank-results h2")).to_have_text("年度漫画大赏")
    page.wait_for_url(has_query(board="prize"))


@pytest.mark.parametrize("width,height", [(320, 568), (390, 844), (844, 390)])
def test_mobile_rankings(page: Page, fake: Fake, width: int, height: int) -> None:
    page.set_viewport_size({"width": width, "height": height})
    data = fake.rankings("books", "")
    data["items"][0]["title"] = "TheLongTitle" * 12
    data["items"][0]["source_url"] = "javascript:void(0)"
    for board in data["boards"]:
        board["source_url"] = "http://example.org"
    data["boards"] = [b for b in data["boards"] if b["group"] != "picks"]
    page.route("**/api/rankings*", lambda r: r.fulfill(json=data), times=1)
    page.goto("/")
    page.locator('#tabbar [data-tab="rankings"]').click()
    expect(page.locator(".rank-list")).to_be_visible()
    expect(page.locator(".rank-source")).to_have_count(0)
    expect(page.get_by_role("link", name="编辑推荐")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("link", name="Bangumi").click()
    page.get_by_role("combobox", name="题材").select_option(label="百合")
    page.wait_for_url(has_query(board="recent", genre="百合"))
    page.get_by_role("combobox", name="切换榜单").select_option(label="综合口碑")
    page.wait_for_url(has_query(board="acclaimed", genre="百合"))
    expect(page.locator(".rank-work").first).to_contain_text("终将成为你")
    page.get_by_role("link", name="日本大奖").click()
    page.wait_for_url(has_query(board="prize", genre=None))
    expect(page.locator(".rank-list")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("mobile", [True, False])
def test_combined_sources_and_genre(page: Page, fake: Fake, mobile: bool) -> None:
    if mobile:
        page.set_viewport_size({"width": 320, "height": 568})
    page.goto("/rankings")
    page.wait_for_url(has_query(board="consensus"))
    first = page.locator(".rank-item").first
    expect(first.locator(".rank-number")).to_have_count(0)
    expect(first.locator(".rank-count")).to_have_text("2 个来源收录")
    expect(first.locator(".rank-evidence b")).to_have_text("#1")
    expect(first.locator(".rank-source").first).to_have_attribute(
        "href", "https://example.org/column"
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if mobile:
        page.get_by_role("combobox", name="题材").select_option(label="百合")
        page.get_by_role("combobox", name="切换榜单").select_option(label="独立站挖宝")
    else:
        page.get_by_role("link", name="百合", exact=True).click()
        page.get_by_role("link", name="独立站挖宝").click()
    page.wait_for_url(has_query(board="discoveries", genre="百合"))
    expect(first.locator(".rank-count")).to_have_text("1 个来源收录")
    expect(first.locator(".rank-teaser")).to_contain_text("小糸侑")
    expect(first.locator(".rank-rating span").first).to_have_text("9,100 人收藏")
    expect(first.locator(".rank-evidence b")).to_have_count(0)
    first.get_by_role("link", name="书店通信").click()
    page.wait_for_url(has_query(board="indie-shelf", genre=None))
    expect(page.locator(".rank-groups [aria-current]")).to_have_text("独立站")
    page.go_back()
    page.wait_for_url(has_query(board="discoveries", genre="百合"))
    expect(first.locator(".rank-count")).to_have_text("1 个来源收录")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_updated_sort(page: Page, fake: Fake) -> None:
    page.goto("/?region=日本")
    page.get_by_role("button", name="最近更新").click()
    page.wait_for_url(has_query(region="日本", sort="updated"))
    expect(page.locator(".sort-hint")).to_contain_text("已知")
    cards = page.locator(".grid .card")
    expect(cards.first).to_have_attribute("data-id", "102")
    expect(cards.first.locator(".card-updated")).to_have_text("更新 2026-10-08")
    expect(cards.nth(2)).to_contain_text("更新日期未知")
    expect(page.locator(".summary b")).to_have_text(total_text(fake, region="日本"))
    cards.last.scroll_into_view_if_needed()
    expect(cards.nth(48)).to_contain_text("更新日期未知")
    assert any(p.sort == "updated" and p.offset > 0 for p in fake.searches)
    page.locator('[data-view="list"]').click()
    page.wait_for_url(has_query(region="日本", sort="updated", view="list"))
    expect(page.locator(".list .card-updated").first).to_have_text("更新 2026-10-08")
    page.locator('[data-sort="date"]').click()
    page.wait_for_url(has_query(region="日本", sort="date", view="list"))
    expect(page.locator(".card-updated")).to_have_count(0)
    assert not fake.checks and not fake.batches


def test_updated_sort_offline_on_mobile(page: Page, fake: Fake) -> None:
    fake.updates_available = False
    page.set_viewport_size({"width": 320, "height": 568})
    page.goto("/?q=终将&sort=updated")
    expect(page.locator(".sort-hint")).to_contain_text("暂时无法获取")
    expect(page.locator(".summary b")).to_have_text(total_text(fake, q="终将"))
    expect(page.locator(".grid .card").first).to_contain_text("更新日期未知")
    expect(page.locator('[data-sort="updated"]')).to_have_attribute("aria-pressed", "true")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("restore", [False, True])
def test_updated_snapshot_change_never_splices_offsets(
    page: Page, fake: Fake, restore: bool
) -> None:
    page.goto("/?sort=updated&view=list")
    cards = page.locator(".list .card")
    expect(cards).to_have_count(48)
    if restore:
        page.evaluate("history.replaceState({loaded:90}, '')")
        fake.search_max = 48

        def lose_connection(route: Route) -> None:
            fake.updates_available = False
            route.continue_()

        page.route("**/api/search*offset=48*", lose_connection, times=1)
        page.reload()
    else:
        fake.updates_available = False
        cards.last.scroll_into_view_if_needed()
    refresh = page.get_by_role("button", name="刷新结果")
    expect(refresh).to_be_visible()
    expect(cards).to_have_count(48)
    expect(cards.first).to_have_attribute("data-id", "102")
    refresh.click()
    expect(page.locator(".sort-hint")).to_contain_text("暂时无法获取")
    expect(cards.first).to_have_attribute("data-id", "101")
    cards.last.scroll_into_view_if_needed()
    expect(cards).to_have_count(len(fake.catalog.works))
    ids = cards.evaluate_all("els => els.map(e => e.dataset.id)")
    assert len(ids) == len(set(ids))


def test_rankings_lucky_draw_and_another(page: Page, fake: Fake) -> None:
    page.set_viewport_size({"width": 320, "height": 568})
    page.goto("/rankings?board=books")
    expect(page.locator(".rank-list")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("button", name="随机抽一本").click()
    page.wait_for_url(re.compile(r"/work/\d+$"))
    first_url = page.url
    expect(page.get_by_role("link", name="返回榜单")).to_be_visible()
    page.get_by_role("button", name="再来一本").click()
    page.wait_for_url(lambda u: u != first_url and "/work/" in u)
    page.get_by_role("link", name="返回榜单").click()
    page.wait_for_url(has_query(board="books"))
