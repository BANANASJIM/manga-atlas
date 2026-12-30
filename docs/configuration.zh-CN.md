# 配置

[English](configuration.md) | **简体中文**

MangaAtlas 没有配置文件也能运行。想改动什么，就创建 `~/.config/manga-atlas/config.toml`（遵循 `$XDG_CONFIG_HOME`），只写你要改的项。[`src/manga_atlas/config.py`](../src/manga_atlas/config.py) 中 `Settings` 的每个字段都可以在配置文件里设置，名称、默认值和各项的作用都以该文件为准。未知的键会报错；列表会替换默认列表，而不是追加到它后面。

[`config.example.toml`](../config.example.toml) 可以作为起点。

## 常用设置

| 设置项 | 作用 |
| --- | --- |
| `port`、`host` | Web 应用监听的地址（`127.0.0.1:4568`）。因为没有登录认证，默认仅监听回环地址。 |
| `allowed_hosts` | 除本机外额外放行的 `Host` 头白名单（供可信家庭局域网访问，例如 `["192.0.2.10"]`）。 |
| `ssl_certfile`、`ssl_keyfile` | 可选的 TLS 证书与私钥路径（需成对设置），用于本地签名 HTTPS（例如 `mkcert`；证书 SAN 建议同时包含 `127.0.0.1` 以便本机 `warm` 校验）。 |
| `suwayomi_url` | 你的 Suwayomi 服务器（`http://127.0.0.1:4567`）。即使 MangaAtlas 开放到家庭局域网，也请让 Suwayomi 保持仅监听本机。 |
| `data_dir` | 存放目录、缓存和 `state.db` 的位置。 |
| `sources` | 要检查哪些 Suwayomi 源，按顺序排列（见下文）。 |
| `jawiki_enabled`、`wikidata_zh_enabled`、`yurimiru_enabled` | 关闭额外的标签和标题来源；不用日文维基百科和 ゆりみる，首次构建会快得多。 |
| `source_interval_s`、`source_timeout_s` | 对同一个源的两次请求之间的间隔，以及单次请求最长等待多久。 |
| `cache_hit_ttl_days`、`cache_miss_ttl_days` | 找到的或没找到的答案各自被信任多久。 |

## 榜单更新

打开 `/rankings` 可查看本机榜单。外部榜保留原名次、日期和来源。X 话题从[いまバズ](https://imabazu.com/anime/)的动画与漫画帖子榜中筛选，每部作品保留排名最高的一条，所以会跳号。[Oricon](https://www.oricon.co.jp/rank/obc/w/) 周销量按单卷统计。

Bangumi 榜使用本地目录。`ranking_genres`、`ranking_limit`、`ranking_min_votes`、`ranking_recent_years` 分别控制题材、榜单长度、评分人数门槛和近年范围。发现页的「最近更新」按本机 Suwayomi 已缓存的最新章节上传时间排序，未知日期排在最后。此排序不会请求漫画源，默认缓存 60 秒，可通过 `search_uploads_ttl_s` 调整。「日期」仍指作品发行日。

「多榜入选」要求至少两个来源收录，可用 `ranking_min_sources` 提高门槛。同一奖项的不同部门只计一次，年度榜只取最新一届。先比较来源数，再比较原榜相对名次和 Bangumi 口碑。没有排名的推荐计入来源数。每项下方可打开原榜或原文。「独立站挖宝」单列独立站推荐、未进入这一期主流榜的作品，优先看近期、较少人收藏的漫画。两者均可筛选题材。

建库后运行 `manga-atlas refresh-rankings` 核对外部榜单。可选的 `manga-atlas-rankings.timer` 在每周三上午执行。各来源独立更新，程序写入 `data_dir/rankings/`，网页下次读取就能看到。遇到网络或格式错误时保留上次有效数据。页面的刷新按钮只重读本地榜单。

可用 `--only x`、`--only oricon`、`--only comic-days`、`--only community`、`--only indie` 或 `--only annual` 单独核对一组。周更来源包含 X 话题、Oricon 销量与 [Comic DAYS](https://comic-days.com/ranking)（综合青年漫与悬疑分类）；社区垂直票选来自[みんなのランキング](https://ranking.net/)。独立站使用[次に読む漫画](https://www.thenextmanga.com/)的主题选书、[マンガ一巻読破](https://happysad.jugem.jp/)的首卷书评、[みんなのブック](https://minnanobook.com/picks)的每周推荐、[漫画ユートピア](https://manga-utopia.com/topics)的每月新卷精选、[Real Sound Book](https://realsound.jp/book/) 的编辑年度精选与[マンガペディア](https://mangapedia.com/gd/)的主题选书。年榜程序从奖项官网、历届榜单和公告发现新一届结果，保留旧版链接。编辑选读是有日期的特辑，不参与综合榜计票。外站改版时可从日志查看未更新的来源。

部分漫画源用首次抓取时间填充缺失的上传日期。「最近更新」忽略与抓取时间在同一秒的记录，再从同部漫画的其他已匹配来源中取最新日期。确实在上传当秒抓到的章节也会被排除。

```sh
systemctl --user list-timers manga-atlas-rankings.timer
journalctl --user -u manga-atlas-rankings.service -n 40
```

## 漫画源

`sources` 的每一项是一个表：

```toml
[[sources]]
id = "5161357527629843269"   # Suwayomi 的源 id
name = "Shonen Jump+"        # 显示在作品页上
lang = "ja"                  # "ja"：按原名搜索；"zh"（默认）：中文源
enabled = true               # false 会保留这一项，但从不去询问该源
lists_authors = false        # 如果它的搜索结果带有作者名，设为 true
```

默认值是各出版社自家的日文网站。设置 `sources` 会替换这份默认列表，所以要把你想用的源全部列出来；`config.example.toml` 列出了默认的源，并示范了中文源怎么写。

要找到某个源的 id，可以向你的 Suwayomi 服务器查询你已安装的源：

```sh
curl -s http://127.0.0.1:4567/api/graphql -H 'Content-Type: application/json' \
  -d '{"query": "{ sources { nodes { id name lang } } }"}'
```

`lang` 请用 `ja` 或 `zh`。其他值会按中文搜索，但没有其余的中文处理：「检查本页」先问中文源、另一种译名、`lists_authors`。

`lists_authors` 只对中文源有意义：如果某个源的搜索结果带有作者，MangaAtlas 就能区分「以另一种译名列出的作品」和「该作者的其他作品」，然后把这个标题也拿到其他中文源上搜索。

## 用克隆的仓库运行服务

`deploy/` 里的 unit 文件运行的是 `~/.local/bin/manga-atlas`，它由 `uv tool install .` 放在那里。如果想改为运行开发用的副本，就让 unit 指向它的虚拟环境：

```sh
systemctl --user edit manga-atlas.service
# [Service]
# ExecStart=
# ExecStart=/path/to/manga-atlas/.venv/bin/manga-atlas serve
```

`manga-atlas-build.service` 同理，把命令换成 `build`。`manga-atlas-rankings.service` 则用 `refresh-rankings`。
