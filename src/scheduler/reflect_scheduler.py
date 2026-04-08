"""
定时调度器
管理所有定时任务：
- 每日早问候：工作日 9:00
- 每日反思：每天 23:30
- 周反思：每周日 23:50
- 周报推送：每周一 9:30
"""

from __future__ import annotations

import asyncio

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from src.utils.logger import logger

# 全局调度器实例
_scheduler: AsyncIOScheduler | None = None


async def _run_daily_reflect() -> None:
    """日反思定时任务：遍历所有用户"""
    logger.info("⏰ 定时任务触发：日反思（全用户）")
    try:
        from src.reflect.engine import daily_reflect_all_users
        await daily_reflect_all_users()
        logger.info("日反思完成（全用户）")
    except Exception as e:
        logger.error(f"日反思任务异常: {e}")


async def _run_weekly_reflect() -> None:
    """周反思定时任务：遍历所有用户"""
    logger.info("⏰ 定时任务触发：周反思（全用户）")
    try:
        from src.reflect.engine import weekly_reflect_all_users
        await weekly_reflect_all_users()
        logger.info("周反思完成（全用户）")
    except Exception as e:
        logger.error(f"周反思任务异常: {e}")


async def _run_daily_greeting() -> None:
    """每日早问候"""
    logger.info("⏰ 定时任务触发：每日早问候")
    try:
        from src.scheduler.proactive import daily_greeting
        await daily_greeting()
    except Exception as e:
        logger.error(f"每日问候异常: {e}")


async def _run_weekly_report() -> None:
    """周报推送"""
    logger.info("⏰ 定时任务触发：周报推送")
    try:
        from src.scheduler.proactive import push_weekly_report
        await push_weekly_report()
    except Exception as e:
        logger.error(f"周报推送异常: {e}")


async def _run_proactive_think() -> None:
    """自主触达：Bot 定期审视是否主动联系用户"""
    logger.info("⏰ 定时任务触发：自主触达审视")
    try:
        from src.scheduler.outreach import proactive_think
        await proactive_think()
    except Exception as e:
        logger.error(f"自主触达异常: {e}")


async def _run_consolidation() -> None:
    """记忆沉淀与过期清理"""
    logger.info("⏰ 定时任务触发：记忆沉淀与清理")
    try:
        from src.memory.consolidation import consolidate_and_cleanup
        await consolidate_and_cleanup()
    except Exception as e:
        logger.error(f"记忆沉淀异常: {e}")


async def _run_dreaming() -> None:
    """Dreaming：按用户执行 REM/deep 夜间巩固"""
    logger.info("⏰ 定时任务触发：Dreaming 夜间巩固")
    try:
        from src.memory.dreaming import run_dreaming_all_users
        await run_dreaming_all_users()
    except Exception as e:
        logger.error(f"Dreaming 异常: {e}")


async def _run_proactive_evolve() -> None:
    """主动进化循环：检查未处理的进化机会"""
    logger.info("⏰ 定时任务触发：主动进化循环")
    try:
        from src.evolve.engine import proactive_evolve
        await proactive_evolve()
    except Exception as e:
        logger.error(f"主动进化异常: {e}")


async def _run_auto_research() -> None:
    """自主研究：深夜自动选题 + spawn 子 Agent 后台调研"""
    logger.info("⏰ 定时任务触发：自主研究")
    try:
        from src.scheduler.auto_research import auto_research_think
        await auto_research_think()
    except Exception as e:
        logger.error(f"自主研究异常: {e}")


async def _run_mem0_health_check() -> None:
    """Mem0 向量库容量检查（仅告警，不删除）"""
    logger.info("⏰ 定时任务触发：Mem0 健康检查")
    try:
        from src.memory.semantic import semantic_memory_stats
        import asyncio
        # semantic_memory_stats 是同步函数，放到线程中避免阻塞
        await asyncio.to_thread(semantic_memory_stats)
    except Exception as e:
        logger.error(f"Mem0 健康检查异常: {e}")


async def _run_heartbeat() -> None:
    """系统心跳巡检：6 项健康检查 + 自修复 + 异常上报"""
    try:
        from src.scheduler.heartbeat import run_heartbeat
        await run_heartbeat()
    except Exception as e:
        logger.error(f"心跳巡检异常: {e}")


def start_scheduler() -> AsyncIOScheduler:
    """启动反思调度器"""
    global _scheduler
    if _scheduler is not None:
        return _scheduler

    # 全局默认：coalesce=True 合并重复触发，max_instances=1 防重叠
    _scheduler = AsyncIOScheduler(job_defaults={
        "coalesce": True,
        "max_instances": 1,
    })

    # ── 后台任务（休眠后必须补执行，grace_time=12h，醒来即补）──

    _scheduler.add_job(
        _run_daily_reflect,
        CronTrigger(hour=23, minute=30),
        id="daily_reflect",
        name="每日反思",
        replace_existing=True,
        misfire_grace_time=43200,  # 12 小时：即使第二天中午前醒来也能补
    )

    _scheduler.add_job(
        _run_consolidation,
        CronTrigger(hour=23, minute=35),
        id="memory_consolidation",
        name="记忆沉淀与清理",
        replace_existing=True,
        misfire_grace_time=43200,
    )

    _scheduler.add_job(
        _run_weekly_reflect,
        CronTrigger(day_of_week="sun", hour=23, minute=50),
        id="weekly_reflect",
        name="每周反思",
        replace_existing=True,
        misfire_grace_time=43200,
    )

    _scheduler.add_job(
        _run_dreaming,
        CronTrigger(hour=0, minute=10),
        id="dreaming",
        name="Dreaming 夜间巩固",
        replace_existing=True,
        misfire_grace_time=43200,
    )

    _scheduler.add_job(
        _run_mem0_health_check,
        CronTrigger(day_of_week="sun", hour=23, minute=55),
        id="mem0_health_check",
        name="Mem0 健康检查",
        replace_existing=True,
        misfire_grace_time=43200,
    )

    # ── 即时性任务（错过就跳过，grace_time=300s = 5 分钟）──

    _scheduler.add_job(
        _run_daily_greeting,
        CronTrigger(day_of_week="mon-fri", hour=9, minute=0),
        id="daily_greeting",
        name="每日早问候",
        replace_existing=True,
        misfire_grace_time=300,
    )

    _scheduler.add_job(
        _run_weekly_report,
        CronTrigger(day_of_week="mon", hour=9, minute=30),
        id="weekly_report",
        name="周报推送",
        replace_existing=True,
        misfire_grace_time=300,
    )

    _scheduler.add_job(
        _run_proactive_think,
        CronTrigger(hour="8-22", minute=0),
        id="proactive_think",
        name="自主触达审视",
        replace_existing=True,
        misfire_grace_time=300,
    )

    _scheduler.add_job(
        _run_proactive_evolve,
        CronTrigger(hour=14, minute=15),
        id="proactive_evolve",
        name="主动进化循环",
        replace_existing=True,
        misfire_grace_time=43200,
    )

    _scheduler.add_job(
        _run_auto_research,
        CronTrigger(hour=1, minute=0),
        id="auto_research",
        name="自主研究",
        replace_existing=True,
        misfire_grace_time=43200,  # 后台任务，补执行
    )

    # ── 心跳巡检（每 30 分钟，错过就跳过）──

    _scheduler.add_job(
        _run_heartbeat,
        CronTrigger(minute="*/30"),
        id="heartbeat",
        name="系统心跳检查",
        replace_existing=True,
        misfire_grace_time=300,
    )

    _scheduler.start()
    logger.info(
        "定时调度器已启动 — "
        "早问候: 工作日 9:00 | 日反思: 每天 23:30 | "
        "记忆沉淀: 每天 23:35 | Dreaming: 每天 00:10 | 周反思: 周日 23:50 | "
        "Mem0检查: 周日 23:55 | 周报推送: 周一 9:30 | "
        "自主触达: 8-22点每小时 | 主动进化: 每天 14:15 | "
        "自主研究: 每天 01:00 | 心跳巡检: 每 30 分钟"
    )
    return _scheduler


def stop_scheduler() -> None:
    """停止调度器"""
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
        logger.info("反思调度器已停止")


def get_scheduler() -> AsyncIOScheduler | None:
    """获取调度器实例（供心跳巡检检查调度器健康状态）"""
    return _scheduler
