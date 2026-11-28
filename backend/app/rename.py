"""改名/转移仓库的旧名解析：让 /repo/旧owner/旧name 这类旧链接能跳到新地址。

解析顺序（便宜的在前）：
1. full_name 大小写不敏感匹配（/repo/React/React → react/react）
2. project_aliases 表（discover 入库时记录的改名）
3. 向 GitHub REST 反查：改名仓库会 301 到 /repositories/{id}，拿 id 对 github_id。
   有全局小时预算 + 未命中负缓存，防止有人扫随机 URL 烧配额。
"""
import logging
import re
import time

import httpx
from sqlalchemy import select, func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Project, ProjectAlias

logger = logging.getLogger(__name__)

# GitHub owner/仓库名合法字符
_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_GH_HOURLY_BUDGET = 60
_MISS_TTL = 86400


def record_renames(db: Session, repos: list[dict]) -> int:
    """discover 入库前调用：按 github_id 对比库内 full_name，变化的记为别名。"""
    by_id = {r["github_id"]: r["full_name"] for r in repos if r.get("github_id")}
    if not by_id:
        return 0
    rows = db.execute(
        select(Project.id, Project.github_id, Project.full_name)
        .where(Project.github_id.in_(list(by_id)))
    ).all()
    n = 0
    for pid, gid, old in rows:
        new = by_id.get(gid)
        if new and old and new.lower() != old.lower():
            _save_alias(db, old, pid)
            n += 1
    if n:
        logger.info("记录改名仓库别名 %d 个", n)
    return n


def _save_alias(db: Session, old_full_name: str, project_id: int) -> None:
    stmt = pg_insert(ProjectAlias).values(old_full_name=old_full_name.lower(), project_id=project_id)
    db.execute(stmt.on_conflict_do_update(
        index_elements=["old_full_name"], set_={"project_id": stmt.excluded.project_id}
    ))


def _redis():
    from app import ratelimit
    return ratelimit._redis


def _github_lookup_id(owner: str, name: str) -> int | None:
    """向 GitHub 查该名字当前对应的仓库 id（自动跟随改名 301）。受预算与负缓存约束。"""
    tokens = settings.token_list
    if not tokens:
        return None
    key = f"{owner}/{name}".lower()
    r = _redis()
    miss_key = f"ghradar:rl:resolve-miss:{key}"
    budget_key = f"ghradar:rl:resolve-gh:{int(time.time()) // 3600}"
    if r is not None:
        try:
            if r.exists(miss_key):
                return None
            used = r.incr(budget_key)
            if used == 1:
                r.expire(budget_key, 3600)
            if used > _GH_HOURLY_BUDGET:
                return None
        except Exception as e:  # noqa: BLE001
            logger.warning("resolve 预算检查失败，跳过 GitHub 反查：%s", e)
            return None
    gid = None
    try:
        resp = httpx.get(
            f"https://api.github.com/repos/{owner}/{name}",
            headers={"Authorization": f"Bearer {tokens[0]}", "Accept": "application/vnd.github+json"},
            follow_redirects=True, timeout=8.0,
        )
        if resp.status_code == 200:
            gid = resp.json().get("id")
    except Exception as e:  # noqa: BLE001
        logger.warning("GitHub 反查 %s 失败：%s", key, e)
        return None  # 网络错误不写负缓存
    if gid is None and r is not None:
        try:
            r.setex(miss_key, _MISS_TTL, 1)
        except Exception:  # noqa: BLE001
            pass
    return gid


def resolve_full_name(db: Session, owner: str, name: str) -> str | None:
    """把（可能过时/大小写不对的）owner/name 解析成库里的规范 full_name；查不到返回 None。"""
    if not (_NAME_RE.match(owner) and _NAME_RE.match(name)):
        return None
    lower = f"{owner}/{name}".lower()

    hit = db.execute(
        select(Project.full_name).where(func.lower(Project.full_name) == lower)
    ).scalars().first()
    if hit:
        return hit

    hit = db.execute(
        select(Project.full_name)
        .join(ProjectAlias, ProjectAlias.project_id == Project.id)
        .where(ProjectAlias.old_full_name == lower)
    ).scalar_one_or_none()
    if hit:
        return hit

    gid = _github_lookup_id(owner, name)
    if gid is None:
        return None
    p = db.execute(select(Project).where(Project.github_id == gid)).scalar_one_or_none()
    if p is None:
        return None
    _save_alias(db, lower, p.id)
    db.commit()
    return p.full_name
