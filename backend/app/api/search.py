"""搜索 + 多条件筛选接口。"""
from fastapi import APIRouter, Depends, Query, Response, BackgroundTasks

from app.analytics import track, normalize_query, KIND_SEARCH
from sqlalchemy import select, desc, or_, func, case
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Project
from app.schemas import ProjectOut, SuggestOut
from app.cache import cached

router = APIRouter(prefix="/api", tags=["search"])

_SORT_FIELDS = {
    "score": Project.score,
    "growth": Project.growth_score,
    "stars": Project.stars,
    "activity": Project.activity_score,
}


def _escape_like(s: str) -> str:
    """转义 LIKE 通配符，避免用户输入的 % / _ 变成通配。"""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _relevance(q: str):
    """关键词相关性分层（越小越相关）：
    0 仓库名完全相等（react → react/react）
    1 仓库名前缀命中
    2 full_name 含关键词（含 owner 命中）
    3 topic 完全相等
    4 其余（仅描述 / topic 子串命中）
    """
    ql = q.strip().lower()
    esc = _escape_like(ql)
    name = func.lower(Project.name)
    return case(
        (name == ql, 0),
        (name.like(f"{esc}%", escape="\\"), 1),
        (func.lower(Project.full_name).like(f"%{esc}%", escape="\\"), 2),
        (Project.topics.any(ql), 3),
        else_=4,
    )


def _apply_filters(stmt, q, language, category, min_stars, created_after=None):
    if q and q.strip():
        pattern = f"%{_escape_like(q.strip().lower())}%"
        stmt = stmt.where(
            or_(
                func.lower(Project.full_name).like(pattern, escape="\\"),
                func.lower(Project.description).like(pattern, escape="\\"),
                func.lower(func.array_to_string(Project.topics, " ")).like(pattern, escape="\\"),
            )
        )
    if language:
        stmt = stmt.where(Project.language == language)
    if category:
        stmt = stmt.where(Project.category == category)
    if min_stars:
        stmt = stmt.where(Project.stars >= min_stars)
    if created_after:
        stmt = stmt.where(Project.created_at >= f"{created_after}-01-01")
    return stmt


@router.get("/search/suggest", response_model=list[SuggestOut])
def suggest(
    db: Session = Depends(get_db),
    q: str = Query(..., min_length=1, max_length=60, description="自动补全前缀/子串"),
    limit: int = Query(8, le=20),
):
    """搜索自动补全：按 full_name 匹配，名称前缀命中优先、再按 score。结果缓存。

    优先「名称以 q 开头」（最相关），其次「名称包含 q」，最后描述包含 q。
    """
    ql = q.strip().lower()
    if not ql:
        return []

    def loader():
        starts = f"{ql}%"
        contains = f"%{ql}%"
        # 相关性：name 前缀=0，full_name 包含=1，其余=2
        from sqlalchemy import case
        relevance = case(
            (func.lower(Project.name).like(starts), 0),
            (func.lower(Project.full_name).like(contains), 1),
            else_=2,
        )
        stmt = (
            select(Project.full_name, Project.stars, Project.language, Project.category)
            .where(
                Project.is_archived.is_(False),
                or_(
                    func.lower(Project.full_name).like(contains),
                    func.lower(Project.description).like(contains),
                ),
            )
            .order_by(relevance, desc(Project.score))
            .limit(limit)
        )
        rows = db.execute(stmt).all()
        return [
            {"full_name": r.full_name, "stars": r.stars,
             "language": r.language, "category": r.category}
            for r in rows
        ]

    return cached("suggest", {"q": ql, "limit": limit}, loader, ttl=600)


@router.get("/search", response_model=list[ProjectOut])
def search(
    response: Response,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    q: str | None = Query(None, max_length=100, description="关键词：匹配名称/描述/topics"),
    language: str | None = Query(None),
    category: str | None = Query(None),
    min_stars: int = Query(0, ge=0),
    created_after: str | None = Query(None, pattern=r"^\d{4}$"),
    sort: str = Query("score", pattern="^(score|growth|stars|activity)$"),
    limit: int = Query(50, le=200),
    offset: int = Query(0, ge=0),
):
    # 仅当有关键词、且是首页（offset=0，避免翻页重复计数）时记录搜索
    if q and offset == 0:
        nq = normalize_query(q)
        if nq:
            background.add_task(track, KIND_SEARCH, nq)
    base = _apply_filters(
        select(Project).where(Project.is_archived.is_(False)), q, language, category, min_stars, created_after
    )
    total = db.execute(
        _apply_filters(
            select(func.count()).select_from(Project).where(Project.is_archived.is_(False)),
            q, language, category, min_stars, created_after,
        )
    ).scalar_one()
    response.headers["X-Total-Count"] = str(total)

    # 有关键词且是默认排序时，先按相关性分层再按综合分：否则搜 react 时
    # react/react 会被描述里顺带提到 React 的高分项目挤到后面
    order = [desc(_SORT_FIELDS[sort])]
    if q and q.strip() and sort == "score":
        order = [_relevance(q), desc(Project.score)]
    stmt = base.order_by(*order).offset(offset).limit(limit)
    return db.execute(stmt).scalars().all()
