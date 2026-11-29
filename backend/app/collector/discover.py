"""发现新项目并 upsert 入库。

多维度发现：合并三路候选池，互补覆盖（按 github_id 去重）
  1. head   头部按 star —— 全站最高星，长期靠谱
  2. rising 新秀 —— 近期创建已有 star，成长快的黑马
  3. active 活跃中小 —— star 中小但近期持续更新，潜力股
"""
import logging
from datetime import datetime, date, timedelta, timezone

from sqlalchemy import update, delete, select, func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Project, CollectLog
from app.collector.github_client import GitHubClient

logger = logging.getLogger(__name__)


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    # GitHub 返回 ISO8601，如 2024-01-02T03:04:05Z
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# 入库时需要做时间字段解析的列
_DT_FIELDS = ("created_at", "pushed_at", "last_release_at")

# 旗舰项目种子表：保证这些「众所周知该上榜」的巨头一定被收录，
# 不因 star 区间分片偶发漏抓 + 30 天 prune 而消失（曾观察到 facebook/react 凭空消失）。
# 按名直取详情（fetch_repos_by_names），与 trending 路同机制合并。
# 注意用**当前规范名**：仓库改组织/改名后 GraphQL repository() 不跟 301 重定向，
# 旧名会取不到。例：react 已从 facebook 组织搬到 react 组织（facebook/react→react/react）。
FLAGSHIP_REPOS = [
    "react/react", "react/react-native", "vuejs/core", "vuejs/vue", "angular/angular",
    "sveltejs/svelte", "torvalds/linux", "microsoft/vscode", "tensorflow/tensorflow",
    "pytorch/pytorch", "kubernetes/kubernetes", "rust-lang/rust", "golang/go", "python/cpython",
    "nodejs/node", "denoland/deno", "flutter/flutter",
    "django/django", "rails/rails", "laravel/laravel", "spring-projects/spring-boot",
    "vercel/next.js", "facebook/docusaurus", "redis/redis", "postgres/postgres",
    "elastic/elasticsearch", "apache/kafka", "moby/moby", "ollama/ollama",
    "huggingface/transformers", "langchain-ai/langchain", "ggml-org/llama.cpp",
]

# AI Agent Skills 细分领域：按 topic 主动发现（head/rising/active 三路纯按 star/时间，
# 覆盖不到这类 star 不算顶尖但数量可观的新兴领域，曾漏抓 anbeime/skill 等）。
# 注意：GitHub 仓库搜索的 topic: 限定符不支持 OR 组合（实测 "topic:a OR topic:b" 命中数恒为 0），
# 必须逐 topic 单独查询再合并去重。
SKILL_TOPICS = [
    "claude-skills", "agent-skills", "claude-skill", "agent-skill",
    "claude-code-skill", "skill-md", "agentskills",
]


def discover(db: Session, min_stars: int | None = None, max_repos: int | None = None) -> int:
    """拉取热门仓库并 upsert。返回处理的仓库数。"""
    min_stars = min_stars or settings.discover_min_stars
    max_repos = max_repos or settings.discover_max_repos

    today = date.today()
    rising_since = (today - timedelta(days=settings.discover_rising_days)).isoformat()
    active_since = (today - timedelta(days=settings.discover_active_days)).isoformat()

    client = GitHubClient()
    try:
        # 三路发现，按 github_id 合并去重
        merged: dict[int, dict] = {}
        breakdown: dict[str, int] = {}

        strategies = [
            ("head", dict(min_stars=min_stars, max_total=max_repos)),
            ("rising", dict(min_stars=settings.discover_rising_min_stars,
                            max_total=settings.discover_rising_max,
                            extra_q=f"created:>={rising_since}")),
            ("active", dict(min_stars=settings.discover_active_min_stars,
                            max_total=settings.discover_active_max,
                            extra_q=f"pushed:>={active_since}",
                            star_max=settings.discover_active_star_max)),
        ]
        for name, kwargs in strategies:
            found = client.search_repos_sharded(**kwargs)
            new = sum(1 for r in found if r["github_id"] not in merged)
            for r in found:
                merged[r["github_id"]] = r
            breakdown[name] = len(found)
            logger.info("策略 %s：抓 %d 个（新增 %d）", name, len(found), new)

        # 第四路：官方 Trending 页（best-effort，失败不影响主流程）
        try:
            from app.collector.trending import fetch_trending_names
            t_names = fetch_trending_names()
            existing = {r["full_name"] for r in merged.values()}
            missing = [n for n in t_names if n not in existing]
            t_found = client.fetch_repos_by_names(missing) if missing else []
            for r in t_found:
                merged[r["github_id"]] = r
            breakdown["trending"] = len(t_names)
            logger.info("策略 trending：页面 %d 个（补抓详情 %d）", len(t_names), len(t_found))
        except Exception as e:
            logger.warning("Trending 抓取失败（跳过）：%s", e)
            breakdown["trending"] = 0

        # 第五路：旗舰种子表（best-effort）—— 保证巨头一定在库，补 sharding 漏抓
        try:
            existing = {r["full_name"] for r in merged.values()}
            missing = [n for n in FLAGSHIP_REPOS if n not in existing]
            f_found = client.fetch_repos_by_names(missing) if missing else []
            for r in f_found:
                merged[r["github_id"]] = r
            breakdown["flagship"] = len(f_found)
            if missing:
                logger.info("策略 flagship：种子 %d 缺失，补抓 %d", len(missing), len(f_found))
        except Exception as e:
            logger.warning("旗舰种子抓取失败（跳过）：%s", e)
            breakdown["flagship"] = 0

        # 第六路：AI Agent Skills 细分领域（按 topic 主动发现，best-effort）
        try:
            skills_found = 0
            for topic in SKILL_TOPICS:
                found = client.search_repos_sharded(
                    min_stars=30, max_total=150, extra_q=f"topic:{topic}",
                )
                for r in found:
                    if r["github_id"] not in merged:
                        skills_found += 1
                    merged[r["github_id"]] = r
            breakdown["skills"] = skills_found
            logger.info("策略 skills：%d 个 topic，新增 %d", len(SKILL_TOPICS), skills_found)
        except Exception as e:
            logger.warning("skills 主题发现失败（跳过）：%s", e)
            breakdown["skills"] = 0

        repos = list(merged.values())
        quota = client.quota_remaining
    except Exception as e:
        db.add(CollectLog(task="discover", status="error", detail=str(e)[:1000]))
        db.commit()
        raise
    finally:
        client.close()

    # 入库前按 github_id 记录改名（upsert 会覆盖 full_name，之后就查不到旧名了）
    try:
        from app.rename import record_renames
        record_renames(db, repos)
    except Exception as e:  # noqa: BLE001  别名是锦上添花，失败不影响入库
        logger.warning("记录改名别名失败：%s", e)
        db.rollback()

    now = datetime.now(timezone.utc)
    count = 0
    for r in repos:
        row = dict(r)
        for f in _DT_FIELDS:
            row[f] = _parse_dt(row.get(f))
        row["last_seen_at"] = now  # 本次命中 → 刷新存活时间戳
        row["is_delisted"] = False  # 曾软下线的项目再次被发现 → 自动复位

        stmt = pg_insert(Project).values(**row)
        # 已存在则更新变动字段（不动 score，由评分任务负责）
        update_cols = {
            c: stmt.excluded[c]
            for c in (
                "full_name", "owner", "name", "description", "homepage",
                "language", "topics", "license", "stars", "forks",
                "watchers", "open_issues", "is_archived",
                "created_at", "pushed_at", "last_release_at", "last_seen_at",
                "is_delisted",
            )
        }
        stmt = stmt.on_conflict_do_update(
            index_elements=["github_id"], set_=update_cols
        )
        db.execute(stmt)
        count += 1

    bd = ", ".join(f"{k}={v}" for k, v in breakdown.items())
    db.add(CollectLog(
        task="discover", status="ok", repos_affected=count,
        detail=f"[{bd}] 合并去重={count}, min_stars={min_stars}, quota_left={quota}",
    ))
    db.commit()
    logger.info("discover 完成：三路合并去重后 %d 个（%s，剩余配额 %s）", count, bd, quota)
    return count


def prune_stale(db: Session, stale_days: int | None = None, purge_days: int = 180) -> int:
    """软下线僵尸项目：超过 N 天未被任何发现策略命中（删除/转移/长期跌出阈值）。

    2026-11-29 起不再硬删除：硬删会经 FK CASCADE 连带删掉 project_snapshots，
    项目暂时跌出阈值再回来时增长历史清零。现改为置 is_delisted=True（不出现在任何
    公开榜单/搜索/sitemap，快照保留），再次被 discover 命中时自动复位。
    下线超过 purge_days 仍未回来的才真正删除。返回本次新下线条数。

    安全阀：在线项目里"僵尸"占比 > 50% 多半是采集异常（last_seen 没刷新），中止。
    """
    stale_days = stale_days or settings.discover_stale_days
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=stale_days)

    live = select(func.count()).select_from(Project).where(Project.is_delisted.is_(False))
    total = db.execute(live).scalar_one()
    stale_count = db.execute(live.where(Project.last_seen_at < cutoff)).scalar_one()

    if total > 0 and stale_count / total > 0.5:
        logger.warning("prune 中止：僵尸占比 %.0f%% 过高，疑似采集异常", stale_count / total * 100)
        db.add(CollectLog(task="prune", status="error",
                          detail=f"aborted: stale {stale_count}/{total} too high"))
        db.commit()
        return 0

    db.execute(
        update(Project)
        .where(Project.is_delisted.is_(False), Project.last_seen_at < cutoff)
        .values(is_delisted=True)
    )
    purge_cutoff = now - timedelta(days=purge_days)
    purged = db.execute(
        delete(Project).where(Project.is_delisted.is_(True), Project.last_seen_at < purge_cutoff)
    ).rowcount or 0
    db.add(CollectLog(task="prune", status="ok", repos_affected=stale_count,
                      detail=f"delisted {stale_count} (> {stale_days}d unseen), purged {purged} (> {purge_days}d)"))
    db.commit()
    logger.info("prune 完成：下线 %d 个（>%d 天未见），彻底清理 %d 个（>%d 天）",
                stale_count, stale_days, purged, purge_days)
    return stale_count