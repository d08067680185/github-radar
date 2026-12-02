"""APScheduler：每日采集 → 快照 → 评分 的流水线。"""
import logging

from apscheduler.schedulers.background import BackgroundScheduler

from app.db import SessionLocal
from app.models import CollectLog
from app.collector.discover import discover, prune_stale
from app.collector.snapshot import take_snapshots
from app.scorer.compute import compute_all
from app.config import settings
from app.scorer.summarize import summarize_backfill
from app.cache import invalidate_all, acquire_job_lock

logger = logging.getLogger(__name__)

_scheduler: BackgroundScheduler | None = None
RETRY_DELAY_MIN = 60    # 流水线出错后多久补跑一次（只补一次）


def _alert(exc: Exception):
    """上报异常：Sentry(若启用) + collect_logs。"""
    try:
        import sentry_sdk
        sentry_sdk.capture_exception(exc)
    except Exception:  # noqa: BLE001  sentry 未装/未配置则忽略
        pass


def daily_pipeline(lock_name: str = "daily_pipeline"):
    """发现 → 快照 → 评分 → 失效缓存。失败则上报告警,不中断进程，并在 1 小时后补跑一次。"""
    if not acquire_job_lock(lock_name):
        logger.info("daily_pipeline 今日已由其他 worker 执行，本次跳过（多 worker 去重）")
        return
    db = SessionLocal()
    try:
        logger.info("=== 每日流水线开始 ===")
        discover(db)
        take_snapshots(db)
        compute_all(db)
        prune_stale(db)
        try:
            from app.analytics import prune_old
            n = prune_old(db, days=90)
            if n:
                logger.info("清理过期分析事件 %d 条", n)
        except Exception:
            logger.exception("分析事件清理出错（不影响其余流水线）")
        try:
            if settings.summarize_enabled:
                summarize_backfill(db)  # best-effort：无 key/余额不足时内部已优雅跳过
        except Exception:
            logger.exception("AI 简介步骤出错（不影响其余流水线）")
        invalidate_all()
        logger.info("=== 每日流水线完成 ===")
    except Exception as e:  # noqa: BLE001
        logger.exception("每日流水线出错")
        _alert(e)
        _schedule_retry(lock_name)
        try:
            db.rollback()
            db.add(CollectLog(task="pipeline", status="error", detail=str(e)[:1000]))
            db.commit()
        except Exception:  # noqa: BLE001
            logger.exception("写入失败日志也出错")
    finally:
        db.close()


def _schedule_retry(lock_name: str):
    """首轮出错才补跑，补跑再失败就不再排（2026-12-01 一次 GitHub 坏响应让当天整天没数据，36 小时告警响了一夜）"""
    if lock_name != "daily_pipeline" or _scheduler is None:
        return
    from datetime import datetime, timedelta, timezone
    try:
        _scheduler.add_job(daily_pipeline, "date", run_date=datetime.now(timezone.utc) + timedelta(minutes=RETRY_DELAY_MIN),
                           kwargs={"lock_name": "daily_pipeline_retry"}, id="daily_pipeline_retry", replace_existing=True)
        logger.info("已安排 %d 分钟后补跑每日流水线", RETRY_DELAY_MIN)
    except Exception:  # noqa: BLE001
        logger.exception("安排补跑失败")


def weekly_digest():
    """每周：先存档本周精选（无论 SMTP），再给订阅者发邮件（SMTP 未配置则跳过）。"""
    if not acquire_job_lock("weekly_digest"):
        logger.info("weekly_digest 今日已由其他 worker 执行，本次跳过（多 worker 去重）")
        return
    from app.mailer import send_weekly_digest
    from app.digest import archive_current_digest
    from app.cache import invalidate_all
    db = SessionLocal()
    try:
        rec = archive_current_digest(db)
        logger.info("本周周报已存档：%s（%d 项）", rec.week_date, rec.item_count)
        invalidate_all()  # 让 /digest 列表立即可见
        sent = send_weekly_digest(db)
        logger.info("每周周报任务完成，发送 %d 封", sent)
    except Exception as e:  # noqa: BLE001
        logger.exception("每周周报任务出错")
        _alert(e)
    finally:
        db.close()


def check_releases():
    """检查关注项目的新 release 并发邮件通知。"""
    if not acquire_job_lock("check_releases"):
        logger.info("check_releases 今日已由其他 worker 执行，本次跳过（多 worker 去重）")
        return
    import asyncio
    from app.notifier import check_release_notifications
    try:
        asyncio.run(check_release_notifications())
    except Exception:
        logger.exception("发版通知检查异常")


def start_scheduler() -> BackgroundScheduler:
    global _scheduler
    scheduler = BackgroundScheduler(timezone="UTC")
    _scheduler = scheduler
    # 每天 UTC 02:00 跑（避开 GitHub 高峰）
    scheduler.add_job(daily_pipeline, "cron", hour=2, minute=0, id="daily_pipeline")
    # 每周一 UTC 03:00 发周报（流水线之后，数据已最新）
    scheduler.add_job(weekly_digest, "cron", day_of_week="mon", hour=3, minute=0, id="weekly_digest")
    # 每天 UTC 06:00 检查发版通知（流水线完成后 4 小时）
    scheduler.add_job(check_releases, "cron", hour=6, minute=0, id="check_releases")
    scheduler.start()
    logger.info("调度器已启动：每日 UTC 02:00 流水线 + 每周一 03:00 周报 + 每日 06:00 发版通知")
    return scheduler
