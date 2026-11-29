"""API 端点集成测试（带真实测试库）。"""


def test_top_ranking_order_and_total(client, make_project):
    make_project(full_name="a/low", score=10)
    make_project(full_name="a/high", score=99)
    make_project(full_name="a/mid", score=50)
    r = client.get("/api/rankings/top?limit=2")
    assert r.status_code == 200
    body = r.json()
    assert [p["full_name"] for p in body] == ["a/high", "a/mid"]  # 按 score 降序
    assert r.headers["X-Total-Count"] == "3"


def test_top_sort_options(client, make_project):
    make_project(full_name="a/p1", score=50, stars=9000, forks=10, growth_score=20)
    make_project(full_name="a/p2", score=90, stars=1000, forks=99, growth_score=80)
    # 默认 score 降序
    assert [p["full_name"] for p in client.get("/api/rankings/top").json()] == ["a/p2", "a/p1"]
    # 按 stars
    assert [p["full_name"] for p in client.get("/api/rankings/top?sort=stars").json()] == ["a/p1", "a/p2"]
    # 按 forks
    assert [p["full_name"] for p in client.get("/api/rankings/top?sort=forks").json()] == ["a/p2", "a/p1"]
    # 按 growth
    assert [p["full_name"] for p in client.get("/api/rankings/top?sort=growth").json()] == ["a/p2", "a/p1"]
    # 非法 sort 回退 score
    assert [p["full_name"] for p in client.get("/api/rankings/top?sort=bogus").json()] == ["a/p2", "a/p1"]


def test_top_sort_newest_updated(client, make_project):
    from datetime import datetime, timezone, timedelta
    now = datetime.now(timezone.utc)
    make_project(full_name="a/old", created_at=now - timedelta(days=100), pushed_at=now - timedelta(days=50), score=80)
    make_project(full_name="a/new", created_at=now - timedelta(days=2), pushed_at=now - timedelta(days=1), score=10)
    assert [p["full_name"] for p in client.get("/api/rankings/top?sort=newest").json()] == ["a/new", "a/old"]
    assert [p["full_name"] for p in client.get("/api/rankings/top?sort=updated").json()] == ["a/new", "a/old"]


def test_top_pagination_offset(client, make_project):
    for i in range(5):
        make_project(full_name=f"a/r{i}", score=i)
    page1 = client.get("/api/rankings/top?limit=2&offset=0").json()
    page2 = client.get("/api/rankings/top?limit=2&offset=2").json()
    assert {p["full_name"] for p in page1} & {p["full_name"] for p in page2} == set()


def test_archived_excluded(client, make_project):
    make_project(full_name="a/live", is_archived=False)
    make_project(full_name="a/dead", is_archived=True)
    names = [p["full_name"] for p in client.get("/api/rankings/top").json()]
    assert "a/live" in names and "a/dead" not in names


def test_search_filters(client, make_project):
    make_project(full_name="a/py", language="Python", stars=5000)
    make_project(full_name="a/rs", language="Rust", stars=8000)
    out = client.get("/api/search?language=Rust").json()
    assert [p["full_name"] for p in out] == ["a/rs"]
    # min_stars 过滤
    out2 = client.get("/api/search?min_stars=6000").json()
    assert [p["full_name"] for p in out2] == ["a/rs"]


def test_standing_rank_and_percentile(client, make_project):
    # 同领域 4 个项目，按 score 竞赛排名
    make_project(full_name="a/top", category="ai-ml", score=90)
    make_project(full_name="a/second", category="ai-ml", score=70)
    make_project(full_name="a/third", category="ai-ml", score=50)
    make_project(full_name="a/last", category="ai-ml", score=10)
    # 别的领域不应计入
    make_project(full_name="b/other", category="web-frontend", score=99)

    out = client.get("/api/projects/a/second/standing").json()
    assert out["category"] == "ai-ml"
    assert out["rank"] == 2
    assert out["total"] == 4
    assert out["percentile"] == 50.0  # (4-2)/4*100
    assert [p["full_name"] for p in out["top"]] == ["a/top", "a/second", "a/third", "a/last"]


def test_standing_no_category(client, make_project):
    make_project(full_name="a/uncat", category=None)
    out = client.get("/api/projects/a/uncat/standing").json()
    assert out["category"] is None
    assert out["top"] == []


def test_search_keyword(client, make_project):
    make_project(full_name="a/kube", description="a kubernetes tool")
    make_project(full_name="a/other", description="something else")
    out = client.get("/api/search?q=kubernetes").json()
    assert [p["full_name"] for p in out] == ["a/kube"]


def test_search_relevance_exact_name_first(client, make_project):
    # 描述里提到 react 的高分项目不应压过仓库名正好叫 react 的项目
    make_project(full_name="x/gym", owner="x", name="gym", description="built with react", score=95)
    make_project(full_name="react/react", owner="react", name="react", description="UI library", score=60)
    make_project(full_name="y/react-native", owner="y", name="react-native", description="mobile", score=70)
    out = client.get("/api/search?q=react").json()
    assert [p["full_name"] for p in out] == ["react/react", "y/react-native", "x/gym"]
    # 显式选别的排序时不插相关性
    out2 = client.get("/api/search?q=react&sort=stars").json()
    assert len(out2) == 3


def test_search_like_wildcards_escaped(client, make_project):
    make_project(full_name="a/plain", description="nothing special")
    assert client.get("/api/search?q=%25").json() == []
    assert client.get("/api/search?q=_").json() == []


def test_project_detail_and_404(client, make_project):
    make_project(full_name="acme/widget", category="ai-ml")
    ok = client.get("/api/projects/acme/widget")
    assert ok.status_code == 200
    assert ok.json()["category_name"] == "AI / 机器学习"
    assert client.get("/api/projects/no/such").status_code == 404


def test_similar_same_category_first(client, make_project):
    make_project(full_name="me/self", category="ai-ml", language="Python", score=90)
    make_project(full_name="x/samecat", category="ai-ml", language="Go", score=80)
    make_project(full_name="y/samelang", category="devops", language="Python", score=85)
    out = client.get("/api/projects/me/self/similar").json()
    names = [p["full_name"] for p in out]
    assert "me/self" not in names                 # 排除自身
    assert names[0] == "x/samecat"                # 同领域优先于同语言


def test_map_nodes(client, make_project):
    make_project(full_name="a/low", score=10, stars=500, category="ai-ml", language="Python")
    make_project(full_name="a/high", score=99, stars=9000, category="web-frontend", language="TS")
    make_project(full_name="a/arch", score=80, is_archived=True)
    out = client.get("/api/map?limit=10").json()
    names = [n["full_name"] for n in out]
    assert names == ["a/high", "a/low"]          # 按 score 降序、排除归档
    # 精简字段齐全（含四维供侧栏），且不含 description/topics 等重字段
    n = out[0]
    assert set(n) == {"full_name", "stars", "score", "growth_score", "activity_score",
                      "health_score", "heat_score", "category", "language"}


def test_map_timeline(client, make_project, db):
    from datetime import date, timedelta
    from app.models import ProjectSnapshot
    p = make_project(full_name="a/grow", stars=5000, score=90)
    make_project(full_name="a/nohist", stars=3000, score=80)  # 无快照 → 恒定
    today = date.today()
    db.add_all([
        ProjectSnapshot(project_id=p.id, snapshot_date=today - timedelta(days=2), stars=4000, forks=0, open_issues=0),
        ProjectSnapshot(project_id=p.id, snapshot_date=today, stars=5000, forks=0, open_issues=0),
    ])
    db.commit()
    out = client.get("/api/map/timeline?days=30").json()
    assert len(out["dates"]) == 2                     # 两个快照日
    grow = next(n for n in out["nodes"] if n["full_name"] == "a/grow")
    assert grow["series"] == [4000, 5000]             # 按日期对齐
    nohist = next(n for n in out["nodes"] if n["full_name"] == "a/nohist")
    assert nohist["series"] == [3000, 3000]           # 无快照 → 当前 stars 恒定


def test_map_respects_limit(client, make_project):
    for i in range(5):
        make_project(score=i)
    assert len(client.get("/api/map?limit=3").json()) == 3


def test_score_badge_svg(client, make_project):
    make_project(full_name="acme/widget", score=87)
    r = client.get("/api/badge/acme/widget.svg")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg+xml")
    assert "<svg" in r.text and "87 / 100" in r.text
    assert "GitHub Radar" in r.text
    # 自定义 label
    r2 = client.get("/api/badge/acme/widget.svg?label=Radar+Score")
    assert "Radar Score" in r2.text


def test_score_badge_unknown_returns_grey(client):
    # 不存在的项目也返回有效 SVG（unknown），不 404，便于 <img> 嵌入
    r = client.get("/api/badge/no/such.svg")
    assert r.status_code == 200 and "unknown" in r.text


def test_topics_aggregate_and_filter(client, make_project):
    make_project(full_name="a/x", topics=["cli", "rust"], score=90)
    make_project(full_name="a/y", topics=["cli", "go"], score=80)
    make_project(full_name="a/z", topics=["web"], score=70)
    make_project(full_name="a/dead", topics=["cli"], is_archived=True)  # 归档不计
    # 热门 topic 聚合：cli 出现 2 次（排除归档）排第一
    tops = client.get("/api/topics").json()
    counts = {t["slug"]: t["count"] for t in tops}
    assert counts["cli"] == 2 and counts.get("web") == 1
    # 单 topic 项目榜（按 score 降序）
    r = client.get("/api/topic/cli")
    assert r.headers["X-Total-Count"] == "2"
    assert [p["full_name"] for p in r.json()] == ["a/x", "a/y"]


def test_search_suggest_prefix_first(client, make_project):
    make_project(full_name="vercel/next.js", name="next.js", stars=9000, score=95)
    make_project(full_name="remix-run/remix", name="remix", description="builds on next", stars=8000, score=80)
    make_project(full_name="nextauthjs/next-auth", name="next-auth", stars=5000, score=70)
    out = client.get("/api/search/suggest?q=next").json()
    names = [s["full_name"] for s in out]
    # 名称以 next 开头的排在前（next.js / next-auth），描述命中的 remix 靠后
    assert names[0] in ("vercel/next.js", "nextauthjs/next-auth")
    assert "remix-run/remix" in names and names.index("remix-run/remix") > 0
    # 精简字段
    assert set(out[0]) == {"full_name", "stars", "language", "category"}


def test_search_suggest_empty_query_rejected(client):
    assert client.get("/api/search/suggest?q=").status_code == 422


def test_movers_by_star_gain(client, make_project, db):
    from datetime import date, timedelta
    from app.models import ProjectSnapshot
    big = make_project(full_name="a/big", stars=12000)
    small = make_project(full_name="a/small", stars=1100)
    make_project(full_name="a/flat", stars=5000)   # 无快照 → 不出现
    today = date.today()
    # big: 10000→12000 (+2000), small: 1000→1100 (+100)
    db.add_all([
        ProjectSnapshot(project_id=big.id, snapshot_date=today - timedelta(days=6),
                        stars=10000, forks=0, open_issues=0),
        ProjectSnapshot(project_id=big.id, snapshot_date=today, stars=12000, forks=0, open_issues=0),
        ProjectSnapshot(project_id=small.id, snapshot_date=today - timedelta(days=6),
                        stars=1000, forks=0, open_issues=0),
        ProjectSnapshot(project_id=small.id, snapshot_date=today, stars=1100, forks=0, open_issues=0),
    ])
    db.commit()
    r = client.get("/api/rankings/movers?days=7&limit=10")
    out = r.json()
    assert [p["full_name"] for p in out] == ["a/big", "a/small"]   # 按绝对增量降序
    assert out[0]["star_gain"] == 2000
    assert out[1]["gain_pct"] == 10.0                              # 100/1000
    assert r.headers["X-Total-Count"] == "2"                       # 翻页总数
    # 翻页：offset 跳过第一个
    page2 = client.get("/api/rankings/movers?days=7&limit=1&offset=1").json()
    assert [p["full_name"] for p in page2] == ["a/small"]


def test_movers_empty_without_two_snapshots(client, make_project, db):
    from datetime import date
    from app.models import ProjectSnapshot
    p = make_project(full_name="a/one")
    db.add(ProjectSnapshot(project_id=p.id, snapshot_date=date.today(),
                           stars=100, forks=0, open_issues=0))
    db.commit()
    assert client.get("/api/rankings/movers").json() == []          # 单日快照 → 空


def test_org_aggregation(client, make_project):
    make_project(full_name="acme/a", owner="acme", category="ai-ml",
                 language="Python", stars=3000, score=90)
    make_project(full_name="acme/b", owner="acme", category="ai-ml",
                 language="Go", stars=2000, score=70)
    make_project(full_name="acme/dead", owner="acme", stars=999,
                 is_archived=True)            # 归档不计
    make_project(full_name="other/c", owner="other", stars=5000)
    r = client.get("/api/org/acme")
    assert r.status_code == 200
    body = r.json()
    assert body["owner"] == "acme"
    assert body["project_count"] == 2                      # 排除归档与他人
    assert body["total_stars"] == 5000
    assert body["avg_score"] == 80.0
    assert body["top_category"] == "ai-ml"
    assert [p["full_name"] for p in body["projects"]] == ["acme/a", "acme/b"]  # score 降序
    # 语言分布两种
    assert {c["slug"] for c in body["languages"]} == {"Python", "Go"}


def test_org_404(client, make_project):
    make_project(owner="someone")
    assert client.get("/api/org/nobody").status_code == 404


def test_stats(client, make_project):
    make_project(language="Python", category="ai-ml", stars=1000)
    make_project(language="Rust", category="devops", stars=9000)
    s = client.get("/api/stats").json()
    assert s["projects"] == 2
    assert s["languages"] == 2
    assert s["max_stars"] == 9000


def test_growth_score_normalizes_snapshot_gap(db, make_project):
    """快照断档（基准远早于 7 天前）时按实际天数折算回 7 日增长率。"""
    from datetime import date, timedelta
    from app.models import ProjectSnapshot
    from app.scorer.compute import growth_score, growth_from_rate
    today = date.today()
    p7 = make_project(full_name="g/week", stars=1100)
    p35 = make_project(full_name="g/gap", stars=1100)
    db.add_all([
        ProjectSnapshot(project_id=p7.id, snapshot_date=today - timedelta(days=7), stars=1000, forks=0, open_issues=0),
        ProjectSnapshot(project_id=p35.id, snapshot_date=today - timedelta(days=35), stars=1000, forks=0, open_issues=0),
    ])
    db.commit()
    assert growth_score(db, p7.id, 1100) == growth_from_rate(0.10)
    # 35 日 +10% 折算为 7 日 +2%
    assert abs(growth_score(db, p35.id, 1100) - growth_from_rate(0.02)) < 1e-6


def test_resolve_case_insensitive_and_renamed(client, db, make_project):
    from app.rename import record_renames
    p = make_project(full_name="facebook/react", owner="facebook", name="react", github_id=10270250)
    # discover 发现同一 github_id 换了名字 → 记别名，然后 upsert 覆盖 full_name
    assert record_renames(db, [{"github_id": 10270250, "full_name": "react/react"}]) == 1
    db.commit()
    p.full_name, p.owner = "react/react", "react"
    db.commit()

    r = client.get("/api/projects/facebook/react/resolve")
    assert r.status_code == 200 and r.json() == {"full_name": "react/react"}
    # 旧名大小写不同也能命中
    assert client.get("/api/projects/Facebook/React/resolve").json()["full_name"] == "react/react"
    # 当前名大小写不对 → 规范名
    assert client.get("/api/projects/React/REACT/resolve").json()["full_name"] == "react/react"
    # 已经是规范名 / 完全未知 / 非法字符 → 404（无跳转）
    assert client.get("/api/projects/react/react/resolve").status_code == 404
    assert client.get("/api/projects/no/such/resolve").status_code == 404
    assert client.get("/api/projects/a%20b/c/resolve").status_code == 404


def test_record_renames_ignores_unchanged(db, make_project):
    from app.rename import record_renames
    make_project(full_name="a/same", github_id=555)
    assert record_renames(db, [{"github_id": 555, "full_name": "A/Same"}, {"github_id": 999, "full_name": "x/new"}]) == 0


def test_prune_delists_instead_of_deleting(client, db, make_project):
    """prune 软下线：项目从榜单/搜索/sitemap 消失但快照保留；超过 purge 期才真删。"""
    from datetime import date, datetime, timedelta, timezone
    from app.models import Project, ProjectSnapshot
    from app.collector.discover import prune_stale
    now = datetime.now(timezone.utc)
    for i in range(3):
        make_project(full_name=f"live/p{i}", description="radar thing", last_seen_at=now)
    old = make_project(full_name="old/gone", description="radar thing", last_seen_at=now - timedelta(days=40))
    ancient = make_project(full_name="old/ancient", last_seen_at=now - timedelta(days=200), is_delisted=True)
    old_id, ancient_id = old.id, ancient.id
    db.add(ProjectSnapshot(project_id=old_id, snapshot_date=date.today(), stars=1, forks=0, open_issues=0))
    db.commit()

    assert prune_stale(db) == 1
    db.expunge_all()
    assert db.get(Project, old_id).is_delisted is True
    assert db.query(ProjectSnapshot).filter_by(project_id=old_id).count() == 1   # 快照保留
    assert db.get(Project, ancient_id) is None                                  # 下线 >180 天才真删

    names = {p["full_name"] for p in client.get("/api/rankings/top?limit=50").json()}
    assert "old/gone" not in names and "live/p0" in names
    assert "old/gone" not in {p["full_name"] for p in client.get("/api/search?q=radar").json()}
    assert "old/gone" not in {r["full_name"] for r in client.get("/api/sitemap/repos").json()}
    # 详情页仍可访问，但带 is_delisted 供前端 noindex
    d = client.get("/api/projects/old/gone").json()
    assert d["is_delisted"] is True


def test_prune_safety_valve_ignores_already_delisted(db, make_project):
    from datetime import datetime, timedelta, timezone
    from app.collector.discover import prune_stale
    now = datetime.now(timezone.utc)
    # 大量历史下线项目不应把"在线僵尸占比"算高导致误判中止
    for i in range(5):
        make_project(full_name=f"gone/{i}", last_seen_at=now - timedelta(days=60), is_delisted=True)
    for i in range(3):
        make_project(full_name=f"live/{i}", last_seen_at=now)
    make_project(full_name="new/stale", last_seen_at=now - timedelta(days=40))
    assert prune_stale(db) == 1


def test_snapshot_skips_delisted(db, make_project):
    from app.models import ProjectSnapshot
    from app.collector.snapshot import take_snapshots
    a = make_project(full_name="s/live")
    b = make_project(full_name="s/off", is_delisted=True)
    assert take_snapshots(db) == 1
    assert db.query(ProjectSnapshot).filter_by(project_id=b.id).count() == 0
    assert db.query(ProjectSnapshot).filter_by(project_id=a.id).count() == 1


def test_sitemap_repos_lastmod(client, make_project):
    from datetime import datetime, timezone
    make_project(full_name="m/x", pushed_at=datetime(2026, 1, 2, tzinfo=timezone.utc))
    out = client.get("/api/sitemap/repos").json()
    row = next(r for r in out if r["full_name"] == "m/x")
    assert row["lastmod"] is not None


def test_status_reports_missing_summaries(client, make_project):
    make_project(full_name="ms/a", readme_summary="中", readme_summary_en="en")
    make_project(full_name="ms/b", readme_summary="中", readme_summary_en=None)
    r = client.get("/status").json()
    assert r["missing_summaries"] == 1
