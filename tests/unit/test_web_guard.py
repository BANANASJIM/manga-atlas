import re
from pathlib import Path

from fastapi.testclient import TestClient

from manga_atlas.config import Settings
from manga_atlas.web.app import create_app


def test_rejects_foreign_host(client: TestClient) -> None:
    assert client.get("/api/x", headers={"host": "evil.example"}).status_code == 421


def test_configured_allowed_hosts_accept_lan_ipv6_and_default_ports(tmp_path: Path) -> None:
    settings = Settings(
        host="0.0.0.0",
        port=4568,
        allowed_hosts=("192.0.2.10", "manga.local:4568", "fd00::1"),
        data_dir=tmp_path,
    )
    with TestClient(create_app(settings), base_url="http://127.0.0.1:4568") as c:
        assert c.get("/", headers={"host": "192.0.2.10:4568"}).status_code == 200
        assert c.get("/", headers={"host": "192.0.2.10"}).status_code == 200
        assert c.get("/", headers={"host": "MANGA.LOCAL:4568"}).status_code == 200
        assert c.get("/", headers={"host": "[fd00::1]:4568"}).status_code == 200
        assert c.get("/", headers={"host": "[fd00::1]"}).status_code == 200
        assert c.get("/", headers={"host": "127.0.0.1:4568"}).status_code == 200
        assert c.get("/", headers={"host": "evil.example:4568"}).status_code == 421

    https_default = Settings(host="::1", port=443, data_dir=tmp_path)
    with TestClient(create_app(https_default), base_url="http://127.0.0.1") as c:
        assert c.get("/", headers={"host": "localhost"}).status_code == 200
        assert c.get("/", headers={"host": "[::1]"}).status_code == 200
        assert c.get("/", headers={"host": "[::1]:443"}).status_code == 200
        assert c.get("/", headers={"host": "evil.example"}).status_code == 421


def test_post_needs_header(client: TestClient) -> None:
    assert client.post("/api/anything").status_code == 403
    assert client.put("/api/reader/chapter/1/progress", json={}).status_code == 403
    assert client.delete("/api/history").status_code == 403


def test_no_cors_headers(client: TestClient) -> None:
    r = client.get("/api/nothing", headers={"origin": "https://evil.example"})
    assert "access-control-allow-origin" not in r.headers


def fetch_meta(site: str, mode: str, dest: str, user: bool = False) -> dict[str, str]:
    meta = {"sec-fetch-site": site, "sec-fetch-mode": mode, "sec-fetch-dest": dest}
    return meta | {"sec-fetch-user": "?1"} if user else meta


def test_rejects_cross_site_subresources_and_fetches(client: TestClient) -> None:
    image = fetch_meta("cross-site", "no-cors", "image")
    assert client.get("/cover/1", headers=image).status_code == 403
    assert client.get("/api/reader/manga/1/thumbnail", headers=image).status_code == 403
    assert client.get("/api/reader/manga/1/chapter/1/page/0", headers=image).status_code == 403
    xhr = fetch_meta("cross-site", "cors", "empty")
    assert client.get("/api/search", headers=xhr).status_code == 403
    assert client.get("/static/manifest.webmanifest", headers=xhr).status_code == 403
    framed = fetch_meta("cross-site", "navigate", "iframe", user=True)
    assert client.get("/", headers=framed).status_code == 403
    scripted = fetch_meta("cross-site", "navigate", "document")  # location.replace(), no click
    assert client.get("/work/1", headers=scripted).status_code == 403


def test_allows_cross_site_links_to_pages_only(client: TestClient) -> None:
    link = fetch_meta("cross-site", "navigate", "document", user=True)
    assert client.get("/", headers=link).status_code == 200
    assert client.get("/work/1", headers=link).status_code == 200
    assert client.get("/api/status", headers=link).status_code == 403
    assert client.get("/cover/1", headers=link).status_code == 403  # would fetch from Bangumi
    form = client.post("/work/1", headers=link)  # a cross-site form still lacks X-Atlas
    assert form.status_code == 403


def test_same_origin_and_same_site_pass(client: TestClient) -> None:
    for site in ("same-origin", "same-site", "none"):
        meta = fetch_meta(site, "no-cors", "image")
        assert client.get("/cover/1", headers=meta).status_code == 404  # not built, not refused


def test_spa_versions_static_assets_with_no_cache(client: TestClient) -> None:
    page = client.get("/")
    assert page.status_code == 200
    assert page.headers.get("cache-control") == "no-cache"

    css = re.search(r'href="(/static/v/[0-9a-f]+/app\.css)"', page.text)
    js = re.search(r'src="(/static/v/[0-9a-f]+/js/main\.js)"', page.text)
    assert css and js
    r_css = client.get(css.group(1))
    r_js = client.get(js.group(1))
    assert r_css.status_code == 200 and r_css.headers.get("cache-control") == "no-cache"
    assert r_js.status_code == 200 and r_js.headers.get("cache-control") == "no-cache"
    ver = js.group(1).split("/")[3]
    r_reader = client.get(f"/static/v/{ver}/js/reader.js")
    assert r_reader.status_code == 200 and r_reader.headers.get("cache-control") == "no-cache"
    assert client.get(f"/static/v/{ver}/../app.py").status_code == 404
    assert client.get("/static/js/reader.js").headers.get("cache-control") == "no-cache"
