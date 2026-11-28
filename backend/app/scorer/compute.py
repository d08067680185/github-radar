"""综合评分。

score = 0.15*growth + 0.25*activity + 0.25*health + 0.35*heat
冷启动期 growth 无快照 → 置 0，并把权重临时归一化到其余三项。

2026-11-29 调权（原 0.30/0.25/0.25/0.20）：综合榜定位是「长期靠谱」，
旧权重 + 7 日 20% 即满分的线性 growth 让前 50 里 44 个是不到一年的新项目，
React/VSCode 排到 200~300 名。现在：growth 降权并改对数曲线（不再大面积 100 分
并列）、health 纳入存续时间。正在火的新项目由 Trending/新星榜（按 growth_score
排序，不受综合权重影响）负责展示。
"""
import logging
import math
from datetime import date, datetime, timezone, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Project, ProjectSnapshot, CollectLog
from app.scorer.classify import classify

logger = logging.getLogger(__name__)

W_GROWTH, W_ACTIVITY, W_HEALTH, W_HEAT = 0.15, 0.25, 0.25, 0.35

# heat 归一化基准：log10(stars) 大致落在 [2.7(=500), 5.3(=200k)]
_HEAT_LO, _HEAT_HI = math.log10(500), math.log10(200_000)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def heat_score(stars: int) -> float:
    """log 平滑，避免超级项目碾压。归一化到 0~100。"""
    if stars <= 0:
        return 0.0
    v = math.log10(stars)
    pct = (v - _HEAT_LO) / (_HEAT_HI - _HEAT_LO)
    return max(0.0, min(1.0, pct)) * 100


def activity_score(pushed_at: datetime | None, last_release_at: datetime | None) -> float:
    """基于最近 push / release 距今天数做指数衰减。"""
    if pushed_at is None:
        return 0.0
    days = (_now() - pushed_at).days
    # 半衰期 ~30 天：30 天前的活跃度算一半
    push_part = math.exp(-days / 43.0) * 80  # 满分 80
    rel_part = 0.0
    if last_release_at is not None:
        rdays = (_now() - last_release_at).days
        rel_part = math.exp(-rdays / 90.0) * 20  # release 加分，满分 20
    return max(0.0, min(100.0, push_part + rel_part))


def health_score(p: Project) -> float:
    """工程规范 + 存续时间：license 25 / 描述 15 / topics 每个 3(≤15) / 主页 10 /
    未归档 5 / 存续时间 ≤30（满 2 年拿满，按天线性）。"""
    score = 0.0
    if p.license:
        score += 25
    if p.description:
        score += 15
    if p.topics:
        score += min(len(p.topics), 5) * 3  # 最多 15
    if p.homepage:
        score += 10
    if not p.is_archived:
        score += 5
    created = getattr(p, "created_at", None)
    if created is not None:
        age_days = max(0, (_now() - created).days)
        score += min(1.0, age_days / 730) * 30
    return min(100.0, score)


# growth 曲线：对数映射，7 日增长 1%≈18、5%≈46、20%≈77、≥50%=100
_GROWTH_UNIT, _GROWTH_CAP = 0.01, 0.50


def growth_from_rate(rate: float) -> float:
    """7 日增长率 → 0~100。对数曲线：低增长段有区分度，高增长不会大面积并列满分。"""
    if rate <= 0:
        return 0.0
    v = math.log1p(rate / _GROWTH_UNIT) / math.log1p(_GROWTH_CAP / _GROWTH_UNIT)
    return min(1.0, v) * 100


def growth_score(db: Session, project_id: int, current_stars: int) -> float | None:
    """近 7 日 star 增速归一化。无足够快照返回 None（冷启动）。

    取「≤7 天前最近一条」快照作基准。若快照有断档（如站点暂停一个月后恢复），
    基准可能远早于 7 天前——此时按实际间隔天数把增长率折算回 7 日口径，
    否则 35 天的增量会被当成 7 天，增长分被放大数倍。
    """
    today = date.today()
    cutoff = today - timedelta(days=7)
    row = db.execute(
        select(ProjectSnapshot.stars, ProjectSnapshot.snapshot_date)
        .where(
            ProjectSnapshot.project_id == project_id,
            ProjectSnapshot.snapshot_date <= cutoff,
        )
        .order_by(ProjectSnapshot.snapshot_date.desc())
        .limit(1)
    ).first()
    if row is None:
        return None
    snap, snap_date = row
    rate = (current_stars - snap) / max(snap, 1)
    days = (today - snap_date).days
    if days > 7:
        rate *= 7 / days  # 折算为 7 日增长率
    return growth_from_rate(rate)


def compute_all(db: Session) -> int:
    projects = db.query(Project).all()
    for p in projects:
        heat = heat_score(p.stars)
        activity = activity_score(p.pushed_at, p.last_release_at)
        health = health_score(p)
        growth = growth_score(db, p.id, p.stars)

        if growth is None:
            # 冷启动：把 growth 权重按比例分摊给其余三项
            denom = W_ACTIVITY + W_HEALTH + W_HEAT
            total = (
                W_ACTIVITY * activity + W_HEALTH * health + W_HEAT * heat
            ) / denom
            growth = 0.0
        else:
            total = (
                W_GROWTH * growth + W_ACTIVITY * activity
                + W_HEALTH * health + W_HEAT * heat
            )

        p.growth_score = round(growth, 2)
        p.activity_score = round(activity, 2)
        p.health_score = round(health, 2)
        p.heat_score = round(heat, 2)
        p.score = round(total, 2)
        p.category = classify(p.topics, p.language, p.description, p.readme_summary_en)

    db.add(CollectLog(task="score", status="ok", repos_affected=len(projects)))
    db.commit()
    logger.info("评分完成，处理 %d 个项目", len(projects))
    return len(projects)
