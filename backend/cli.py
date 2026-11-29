"""命令行工具：手动跑各阶段，方便调试。

用法：
  python cli.py initdb        # 建表
  python cli.py discover      # 发现+入库（需 GITHUB_TOKENS）
  python cli.py snapshot      # 写当日快照
  python cli.py score         # 重算评分
  python cli.py pipeline      # 全流程
  python cli.py seed          # 灌入假数据（无需 token，验证闭环用）
"""
import sys

from app.db import init_db, SessionLocal


def cmd_initdb():
    init_db()
    print("✅ 建表完成")


def cmd_discover():
    from app.collector.discover import discover
    db = SessionLocal()
    try:
        n = discover(db)
        print(f"✅ discover 完成：{n} 个仓库")
    finally:
        db.close()


def cmd_snapshot():
    from app.collector.snapshot import take_snapshots
    db = SessionLocal()
    try:
        n = take_snapshots(db)
        print(f"✅ snapshot 完成：{n} 条")
    finally:
        db.close()


def cmd_score():
    from app.scorer.compute import compute_all
    from app.cache import invalidate_all
    db = SessionLocal()
    try:
        n = compute_all(db)
        invalidate_all()  # 评分变了，榜单缓存须失效
        print(f"✅ score 完成：{n} 个项目（缓存已失效）")
    finally:
        db.close()


def cmd_summarize():
    from app.scorer.summarize import summarize_backfill
    db = SessionLocal()
    try:
        n = summarize_backfill(db)
        print(f"✅ summarize 完成：{n} 条双语简介（中文 readme_summary + 英文 readme_summary_en）")
    finally:
        db.close()


def cmd_backfill():
    """回填历史 star（top 项目，周度点位，幂等）。跑完自动重算评分。"""
    from app.collector.backfill import backfill
    from app.scorer.compute import compute_all
    from app.cache import invalidate_all
    db = SessionLocal()
    try:
        n = backfill(db)
        compute_all(db)
        invalidate_all()
        print(f"✅ backfill 完成：写入 {n} 条历史快照（已重算评分+失效缓存）")
    finally:
        db.close()


def cmd_prune():
    from app.collector.discover import prune_stale
    db = SessionLocal()
    try:
        n = prune_stale(db)
        print(f"✅ prune 完成：软下线 {n} 个僵尸项目（快照保留）")
    finally:
        db.close()


def cmd_digest():
    """给所有活跃订阅者发本周精选周报（SMTP 未配置则跳过）。"""
    from app.mailer import send_weekly_digest
    db = SessionLocal()
    try:
        n = send_weekly_digest(db)
        print(f"✅ digest 完成：发送 {n} 封周报" if n else "ℹ️ 未发送（无订阅者或 SMTP 未配置）")
    finally:
        db.close()


def cmd_digest_preview():
    """把本周周报渲染成 HTML 写到 digest_preview.html，浏览器打开即可预览。"""
    from app.digest import build_weekly_digest, render_weekly_html
    db = SessionLocal()
    try:
        items = build_weekly_digest(db, limit=10)
        html = render_weekly_html(items, "#preview", "zh")
        with open("digest_preview.html", "w", encoding="utf-8") as f:
            f.write(html)
        print(f"✅ 已渲染 {len(items)} 个项目 → digest_preview.html（浏览器打开预览）")
    finally:
        db.close()


def cmd_digest_archive():
    """把本周精选存档到 digest_archives（幂等），供 /digest 历史页浏览。"""
    from app.digest import archive_current_digest
    from app.cache import invalidate_all
    db = SessionLocal()
    try:
        rec = archive_current_digest(db)
        invalidate_all()
        print(f"✅ 已存档本周精选：{rec.week_date}（{rec.item_count} 项）")
    finally:
        db.close()


def cmd_pipeline():
    cmd_discover()
    cmd_snapshot()
    cmd_score()


def cmd_seed():
    """无 token 时灌入若干真实开源项目的假数据，验证评分+页面闭环。"""
    from datetime import datetime, timezone, timedelta
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from app.models import Project
    from app.scorer.compute import compute_all

    now = datetime.now(timezone.utc)
    samples = [
        ("facebook/react", "JavaScript", 230000, 47000, 800, "MIT", now - timedelta(days=1), ["ui", "frontend", "library"]),
        ("torvalds/linux", "C", 180000, 53000, 0, "GPL-2.0", now - timedelta(days=0), ["kernel", "os"]),
        ("rust-lang/rust", "Rust", 97000, 12000, 9000, "MIT", now - timedelta(days=1), ["compiler", "language"]),
        ("python/cpython", "Python", 63000, 30000, 1700, "PSF-2.0", now - timedelta(days=1), ["language", "interpreter"]),
        ("ggerganov/llama.cpp", "C++", 70000, 10000, 400, "MIT", now - timedelta(days=0), ["ai", "llm", "inference"]),
        ("oldproject/abandoned", "Perl", 1200, 90, 300, None, now - timedelta(days=900), []),
    ]
    db = SessionLocal()
    try:
        for i, (full, lang, stars, forks, issues, lic, pushed, topics) in enumerate(samples):
            owner, name = full.split("/")
            stmt = pg_insert(Project).values(
                github_id=900000 + i, full_name=full, owner=owner, name=name,
                description=f"Demo seed for {full}", homepage="https://example.com",
                language=lang, topics=topics, license=lic,
                stars=stars, forks=forks, open_issues=issues, watchers=stars,
                pushed_at=pushed, created_at=now - timedelta(days=2000),
                last_release_at=pushed,
            ).on_conflict_do_update(
                index_elements=["github_id"],
                set_={"stars": stars, "pushed_at": pushed, "language": lang},
            )
            db.execute(stmt)
        db.commit()
        compute_all(db)
        print(f"✅ seed 完成：{len(samples)} 个项目并已评分")
    finally:
        db.close()


def cmd_export_missing():
    """导出缺简介的项目为 JSONL（按综合分降序），供离线/会话内生成简介。
    用法：python cli.py export-missing [输出路径，默认 stdout]"""
    import json
    from sqlalchemy import select, or_
    from app.models import Project
    out = open(sys.argv[2], "w") if len(sys.argv) > 2 else sys.stdout
    db = SessionLocal()
    try:
        rows = db.execute(
            select(Project).where(
                Project.is_archived.is_(False),
                or_(Project.readme_summary.is_(None), Project.readme_summary == "",
                    Project.readme_summary_en.is_(None), Project.readme_summary_en == ""),
            ).order_by(Project.score.desc())
        ).scalars().all()
        for p in rows:
            out.write(json.dumps({
                "id": p.id, "full_name": p.full_name, "language": p.language,
                "topics": (p.topics or [])[:8], "description": (p.description or "")[:300],
            }, ensure_ascii=False) + "\n")
        print(f"导出 {len(rows)} 个缺简介项目", file=sys.stderr)
    finally:
        if out is not sys.stdout:
            out.close()
        db.close()


def cmd_import_summaries():
    """导入简介：JSON 文件 {project_id: [中文, 英文]}。只填空字段，不覆盖已有，幂等。
    用法：python cli.py import-summaries 文件.json"""
    import json
    from app.models import Project
    from app.cache import invalidate_all
    data = json.load(open(sys.argv[2]))
    db = SessionLocal()
    n = 0
    try:
        for pid, pair in data.items():
            p = db.get(Project, int(pid))
            if p is None or not isinstance(pair, list) or len(pair) != 2:
                continue
            zh, en = (pair[0] or "").strip(), (pair[1] or "").strip()
            if zh and not p.readme_summary:
                p.readme_summary = zh[:300]
                n += 1
            if en and not p.readme_summary_en:
                p.readme_summary_en = en[:300]
                n += 1
        db.commit()
        invalidate_all()
        print(f"✅ 导入 {n} 个简介字段（{len(data)} 个项目）")
    finally:
        db.close()


COMMANDS = {
    "export-missing": cmd_export_missing, "import-summaries": cmd_import_summaries,
    "initdb": cmd_initdb, "discover": cmd_discover, "snapshot": cmd_snapshot,
    "score": cmd_score, "prune": cmd_prune, "summarize": cmd_summarize,
    "backfill": cmd_backfill,
    "digest": cmd_digest, "digest-preview": cmd_digest_preview,
    "digest-archive": cmd_digest_archive,
    "pipeline": cmd_pipeline, "seed": cmd_seed,
}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(__doc__)
        sys.exit(1)
    COMMANDS[sys.argv[1]]()
