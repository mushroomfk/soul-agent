"""
自修复引擎
心跳检测到异常时触发，执行安全范围内的修复动作。
遵循 "尝试 → 熔断 → 上报" 原则：修不好就发报告给管理员。

修复动作按优先级：文件完整性 > 调度器 > API > 磁盘 > 内存。
所有操作写审计日志到 memory/repair/repair_YYYY-MM-DD.jsonl。
"""

from __future__ import annotations

import gc
import json
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from src.config import MEMORY_DIR, SOUL_DIR, llm_config
from src.utils.logger import logger
from src.utils.safe_io import safe_append_jsonl, safe_write_json, safe_write_text

# ── 常量 ──────────────────────────────────────

REPAIR_LOG_DIR = MEMORY_DIR / "repair"

# 熔断阈值：同一检查项每小时最多修 3 次
MAX_REPAIR_ATTEMPTS = 3
CIRCUIT_WINDOW_SECONDS = 3600  # 1 小时

# 修复优先级（越小越先修）
REPAIR_PRIORITY = {
    "memory_integrity": 0,
    "scheduler_status": 1,
    "api_connectivity": 2,
    "disk_usage": 3,
    "process_memory": 4,
    "error_rate": 5,  # 仅诊断，不修复
}


# ── 熔断状态 ──────────────────────────────────

@dataclass
class RepairCircuit:
    """单个检查项的熔断状态"""
    check_name: str
    attempt_count: int = 0
    first_attempt_at: float = 0.0
    escalated: bool = False
    escalated_at: float = 0.0
    # 记录每次修复尝试的摘要（用于上报）
    attempt_history: list[dict] = field(default_factory=list)

# 模块级熔断状态（进程内存中，重启自动清零）
_repair_circuits: dict[str, RepairCircuit] = {}

# API 降级状态：记录原始模型以便恢复
_original_chat_model: str | None = None


# ── 公开接口 ──────────────────────────────────

async def attempt_repair(health_report: dict[str, Any]) -> dict[str, Any]:
    """
    修复调度器主入口，由 heartbeat.run_heartbeat() 调用。

    参数:
        health_report: 心跳检查结果，格式 {"checks": {"check_name": {..., "status": "ok/degraded/critical"}}}

    返回:
        {"repaired": [...], "failed": [...], "escalated": [...], "recovered": [...]}
    """
    checks = health_report.get("checks", {})

    result = {
        "repaired": [],     # 修复成功的
        "failed": [],       # 修复失败的（还在重试窗口内）
        "escalated": [],    # 熔断上报的
        "recovered": [],    # 恢复的（之前有问题，现在 ok 了）
    }

    # 按优先级排序
    sorted_checks = sorted(
        checks.items(),
        key=lambda x: REPAIR_PRIORITY.get(x[0], 99),
    )

    for check_name, check_result in sorted_checks:
        status = check_result.get("status", "ok")

        # ok 的检查项 → 检查是否需要解除熔断
        if status == "ok":
            recovered = await _reset_circuit_if_recovered(check_name)
            if recovered:
                result["recovered"].append(check_name)
            continue

        # error_rate 只诊断不修复
        if check_name == "error_rate":
            continue

        # 检查熔断状态
        cb_status = _check_circuit_breaker(check_name)

        if cb_status == "escalated_skip":
            # 已上报过，但 API 降级场景仍尝试探测原模型恢复
            if check_name == "api_connectivity" and _original_chat_model:
                recovered = await _probe_original_model()
                if recovered:
                    llm_config.chat_model = _original_chat_model
                    logger.info(f"API 恢复（熔断中探测成功）: 切回 {_original_chat_model}")
                    _original_chat_model = None
                    _repair_circuits.pop(check_name, None)
                    result["recovered"].append(check_name)
                    _log_repair_action(check_name, f"切回原模型", True, "熔断期间探测恢复")
            continue

        if cb_status == "escalate":
            # 达到阈值，该上报了
            circuit = _repair_circuits[check_name]
            await _send_escalation_report(
                check_name, status, circuit.attempt_history, health_report,
            )
            circuit.escalated = True
            circuit.escalated_at = time.monotonic()
            result["escalated"].append(check_name)
            _log_repair_action(check_name, "escalated", False, "修复失败次数达上限，已上报")
            continue

        # 允许修复
        repair_fn = _get_repair_function(check_name)
        if not repair_fn:
            continue

        try:
            action_result = await repair_fn(check_result)
            success = action_result.get("success", False)
            action_desc = action_result.get("action", "unknown")

            # 更新熔断计数
            circuit = _repair_circuits.setdefault(
                check_name, RepairCircuit(check_name=check_name),
            )
            if not circuit.first_attempt_at:
                circuit.first_attempt_at = time.monotonic()
            circuit.attempt_count += 1
            circuit.attempt_history.append({
                "time": datetime.now().isoformat(),
                "action": action_desc,
                "success": success,
            })

            if success:
                result["repaired"].append(check_name)
                # 修复成功重置熔断
                _repair_circuits.pop(check_name, None)
                logger.info(f"自修复成功: {check_name} → {action_desc}")
            else:
                result["failed"].append(check_name)
                logger.warning(f"自修复失败: {check_name} → {action_desc}")

            _log_repair_action(check_name, action_desc, success, str(action_result))

            # 记录进化事件
            _record_repair_event(check_name, action_desc, success, status)

        except Exception as e:
            logger.error(f"修复 {check_name} 异常: {e}")
            result["failed"].append(check_name)
            _log_repair_action(check_name, "exception", False, str(e))

    return result


# ── 5 种修复动作 ──────────────────────────────

async def repair_api_connectivity(check_result: dict) -> dict[str, Any]:
    """
    API 降级修复：切换到 fallback 模型。
    已在 fallback 模式时，尝试用原始模型发 ping，成功就自动切回。
    """
    global _original_chat_model

    fallback = llm_config.chat_fallback_model

    # 已经在用 fallback → 尝试探测原始模型是否恢复
    if llm_config.chat_model == fallback and _original_chat_model:
        recovered = await _probe_original_model()
        if recovered:
            llm_config.chat_model = _original_chat_model
            logger.info(f"API 恢复: 切回原模型 {_original_chat_model}")
            orig = _original_chat_model
            _original_chat_model = None
            return {"action": f"原模型 {orig} 已恢复，切回", "success": True}
        return {"action": "已在 fallback 模式，原模型仍不可用", "success": False}

    # 如果还没有记录原始模型，先记录
    if _original_chat_model is None:
        _original_chat_model = llm_config.chat_model

    # 切换到 fallback
    llm_config.chat_model = fallback
    logger.info(f"API 降级: {_original_chat_model} → {fallback}")

    return {"action": f"切换到 fallback 模型 {fallback}", "success": True}


async def _probe_original_model() -> bool:
    """尝试用原始模型发 1-token ping，判断是否恢复可用。超时 20 秒。"""
    import asyncio
    if not _original_chat_model:
        return False
    try:
        from src.config import get_async_llm_client
        client = get_async_llm_client(_original_chat_model)
        await asyncio.wait_for(
            client.chat.completions.create(
                model=_original_chat_model,
                messages=[{"role": "user", "content": "ping"}],
                max_tokens=1,
            ),
            timeout=20,
        )
        return True
    except Exception as e:
        logger.debug(f"原模型探测失败 ({_original_chat_model}): {e}")
        return False


async def repair_memory_file(check_result: dict) -> dict[str, Any]:
    """
    内存文件损坏修复：备份损坏文件 + 重建安全默认值。
    """
    corrupted = check_result.get("corrupted_files", [])
    if not corrupted:
        return {"action": "无损坏文件", "success": True}

    repaired = []
    failed = []

    for file_path_str in corrupted:
        file_path = Path(file_path_str)
        try:
            # 备份损坏文件
            _backup_corrupted_file(file_path)

            # 重建默认值
            defaults = _get_file_defaults(file_path)
            if defaults is None:
                failed.append(file_path_str)
                continue

            if isinstance(defaults, dict):
                safe_write_json(file_path, defaults)
            elif isinstance(defaults, str):
                safe_write_text(file_path, defaults)

            repaired.append(file_path.name)

        except Exception as e:
            logger.error(f"修复文件 {file_path} 失败: {e}")
            failed.append(file_path_str)

    success = len(repaired) > 0 and len(failed) == 0
    return {
        "action": f"重建 {', '.join(repaired)}" if repaired else "无法修复",
        "repaired_files": repaired,
        "failed_files": failed,
        "success": success,
    }


async def repair_scheduler(check_result: dict) -> dict[str, Any]:
    """
    调度器修复：重启 APScheduler。
    """
    try:
        from src.scheduler.reflect_scheduler import start_scheduler, stop_scheduler

        stop_scheduler()
        start_scheduler()
        logger.info("调度器已重启")
        return {"action": "重启 scheduler", "success": True}

    except Exception as e:
        return {"action": f"重启 scheduler 失败: {e}", "success": False}


async def repair_disk_space(check_result: dict) -> dict[str, Any]:
    """
    磁盘空间修复：清理过期文件。
    安全边界：不删 soul/、不删用户数据、只清理明确过期的文件。
    """
    freed_bytes = 0

    # 1. 清理 heartbeat 文件 >48h
    heartbeat_dir = MEMORY_DIR / "heartbeat"
    freed_bytes += _cleanup_old_files(heartbeat_dir, max_age_hours=48)

    # 2. 清理日志 >7 天
    logs_dir = Path("logs")
    if logs_dir.exists():
        freed_bytes += _cleanup_old_files(logs_dir, max_age_hours=168)

    # 3. 清理修复日志 >7 天
    freed_bytes += _cleanup_old_files(REPAIR_LOG_DIR, max_age_hours=168)

    # 4. 滚动裁剪进化事件
    try:
        from src.evolve.genes import rolling_cleanup_events
        rolling_cleanup_events()
    except Exception as e:
        logger.debug(f"事件清理跳过: {e}")

    freed_mb = freed_bytes / (1024 * 1024)
    return {
        "action": f"清理过期文件，释放 {freed_mb:.1f} MB",
        "freed_mb": freed_mb,
        "success": freed_mb > 0 or check_result.get("status") == "warning",
    }


async def repair_process_memory(check_result: dict) -> dict[str, Any]:
    """
    进程内存修复：清理缓存 + 强制 GC。
    安全边界：只清内存中的缓存，聊天记录在磁盘上不丢。
    """
    from src.scheduler.heartbeat import _get_current_rss_mb

    before_mb = _get_current_rss_mb()

    # 1. 清聊天历史缓存
    try:
        from src.agent.soul_agent import _chat_cache
        cache_size = len(_chat_cache)
        _chat_cache.clear()
        logger.info(f"已清理聊天缓存: {cache_size} 个会话")
    except Exception as e:
        logger.debug(f"清理聊天缓存跳过: {e}")

    # 2. 清 LLM 客户端缓存（下次调用自动重建）
    try:
        from src.config import _async_clients
        client_count = len(_async_clients)
        _async_clients.clear()
        logger.info(f"已清理 LLM 客户端缓存: {client_count} 个")
    except Exception as e:
        logger.debug(f"清理 LLM 客户端缓存跳过: {e}")

    # 3. 强制 GC
    gc.collect()

    after_mb = _get_current_rss_mb()

    # 判断修复是否真的生效：内存降到阈值以下 或 至少释放了 50MB
    from src.scheduler.heartbeat import MEMORY_WARNING_MB
    actually_fixed = after_mb <= MEMORY_WARNING_MB or (before_mb - after_mb) > 50

    return {
        "action": f"清缓存+GC，{before_mb:.0f}MB → {after_mb:.0f}MB",
        "before_mb": before_mb,
        "after_mb": after_mb,
        "success": actually_fixed,
    }


# ── 熔断逻辑 ──────────────────────────────────

def _check_circuit_breaker(check_name: str) -> str:
    """
    检查熔断状态。
    返回:
      - 'allow': 可以修复
      - 'escalate': 达到阈值，该上报了
      - 'escalated_skip': 已上报过，跳过
    """
    circuit = _repair_circuits.get(check_name)

    if not circuit:
        return "allow"

    if circuit.escalated:
        return "escalated_skip"

    # 检查时间窗口是否过期（1 小时重置）
    elapsed = time.monotonic() - circuit.first_attempt_at
    if elapsed > CIRCUIT_WINDOW_SECONDS:
        # 窗口过期，重置计数，允许新一轮尝试
        circuit.attempt_count = 0
        circuit.first_attempt_at = 0
        circuit.attempt_history.clear()
        return "allow"

    # 窗口内达到上限
    if circuit.attempt_count >= MAX_REPAIR_ATTEMPTS:
        return "escalate"

    return "allow"


async def _reset_circuit_if_recovered(check_name: str) -> bool:
    """
    检查项恢复 ok 时调用。如果之前有熔断记录，重置并通知恢复。
    返回 True 表示从异常恢复。
    """
    circuit = _repair_circuits.pop(check_name, None)
    if not circuit:
        return False

    # 之前上报过 → 发恢复通知
    if circuit.escalated:
        await _send_recovery_notification(check_name)
        logger.info(f"问题已恢复: {check_name}（之前已上报）")

    # 恢复 API 原始模型
    global _original_chat_model
    if check_name == "api_connectivity" and _original_chat_model:
        if llm_config.chat_model != _original_chat_model:
            llm_config.chat_model = _original_chat_model
            logger.info(f"API 恢复: 切回原模型 {_original_chat_model}")
        _original_chat_model = None

    return True


# ── 飞书上报 ──────────────────────────────────

async def _send_escalation_report(
    check_name: str,
    status: str,
    attempts: list[dict],
    health_snapshot: dict,
) -> None:
    """修不好了，发详细诊断报告给管理员"""
    try:
        from src.config import PRIMARY_SENDER_ID
        from src.mind.state import get_outreach_chat_id
        from src.scheduler.proactive import _bot_ref, _default_chat_id

        report_chat_id = get_outreach_chat_id(PRIMARY_SENDER_ID) or _default_chat_id
        if not _bot_ref or not report_chat_id:
            logger.warning("无法发送上报：未设置飞书推送目标")
            return

        # 构建修复历史文本
        attempt_lines = []
        for i, a in enumerate(attempts[-MAX_REPAIR_ATTEMPTS:], 1):
            result = "成功" if a.get("success") else "失败"
            attempt_lines.append(f"  {i}. {a.get('action', '?')} → {result}")
        attempt_text = "\n".join(attempt_lines) if attempt_lines else "  无"

        # 构建建议
        suggestion = _get_repair_suggestion(check_name, status)

        # 服务器状态摘要
        checks = health_snapshot.get("checks", {})
        disk_info = checks.get("disk_usage", {})
        mem_info = checks.get("process_memory", {})
        err_info = checks.get("error_rate", {})
        server_line = (
            f"磁盘: {disk_info.get('free_gb', '?')} GB / "
            f"内存: {mem_info.get('rss_mb', '?')} MB / "
            f"错误率: {err_info.get('errors_30m', '?')}/30min"
        )

        # 最近错误日志
        log_lines = _get_recent_error_logs(5)

        content = (
            f"**问题**: {check_name} - {status}\n\n"
            f"**已尝试修复** ({len(attempts)} 次):\n{attempt_text}\n\n"
            f"**建议**: {suggestion}\n\n"
            f"**服务器状态**: {server_line}\n\n"
            f"**最近错误日志**:\n{log_lines}"
        )

        await _bot_ref.send_card(
            report_chat_id,
            title="Bot 自修复失败 - 需要你来处理",
            content=content,
            color="red",
        )
        logger.info(f"已上报管理员: {check_name} 修复失败")

    except Exception as e:
        logger.error(f"发送上报失败: {e}")


async def _send_recovery_notification(check_name: str) -> None:
    """问题恢复后通知管理员"""
    try:
        from src.config import PRIMARY_SENDER_ID
        from src.mind.state import get_outreach_chat_id
        from src.scheduler.proactive import _bot_ref, _default_chat_id

        report_chat_id = get_outreach_chat_id(PRIMARY_SENDER_ID) or _default_chat_id
        if not _bot_ref or not report_chat_id:
            return

        content = (
            f"**已恢复**: {check_name}\n"
            f"恢复时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
            f"之前已上报的问题已自动解决。"
        )

        await _bot_ref.send_card(
            report_chat_id,
            title="问题已恢复",
            content=content,
            color="green",
        )
    except Exception as e:
        logger.debug(f"恢复通知发送失败: {e}")


# ── 内部工具函数 ──────────────────────────────

def _get_repair_function(check_name: str):
    """根据检查项名称返回对应的修复函数"""
    mapping = {
        "api_connectivity": repair_api_connectivity,
        "memory_integrity": repair_memory_file,
        "scheduler_status": repair_scheduler,
        "disk_usage": repair_disk_space,
        "process_memory": repair_process_memory,
    }
    return mapping.get(check_name)


def _get_file_defaults(file_path: Path) -> dict | str | None:
    """获取文件的安全默认值"""
    name = file_path.name

    if name == "mind_state.json":
        from src.mind.state import DEFAULT_STATE
        return DEFAULT_STATE.copy()

    if name == "state.json":
        return {"recent_signals": [], "circuit_breaker": {}, "stats": {}}

    if name == "timeline.json":
        return {"entries": []}

    if name == "genes.json":
        # 尝试从种子文件恢复
        seed = SOUL_DIR / "genes_seed.json"
        if seed.exists():
            try:
                return json.loads(seed.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"genes": []}

    if name == "personality.md":
        # personality.md 不覆盖已有内容
        if file_path.exists() and file_path.stat().st_size > 0:
            return None
        return "# 性格特征\n\n（待生成）\n"

    if name == "persona.md":
        if file_path.exists() and file_path.stat().st_size > 0:
            return None
        return "# 人设\n\n（待配置）\n"

    return None


def _backup_corrupted_file(file_path: Path) -> None:
    """备份损坏文件到 memory/repair/corrupted_*"""
    if not file_path.exists():
        return
    REPAIR_LOG_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_name = f"corrupted_{file_path.name}_{timestamp}"
    backup_path = REPAIR_LOG_DIR / backup_name
    try:
        shutil.copy2(file_path, backup_path)
        logger.info(f"损坏文件已备份: {backup_path}")
    except Exception as e:
        logger.debug(f"备份失败: {e}")


def _cleanup_old_files(directory: Path, max_age_hours: int) -> int:
    """清理指定目录下超过 max_age_hours 的文件，返回释放的字节数"""
    if not directory.exists():
        return 0
    freed = 0
    cutoff = time.time() - max_age_hours * 3600
    for f in directory.iterdir():
        if f.is_file() and f.stat().st_mtime < cutoff:
            try:
                size = f.stat().st_size
                f.unlink()
                freed += size
            except Exception:
                pass
    return freed


def _log_repair_action(
    check_name: str, action: str, success: bool, detail: str,
) -> None:
    """写审计日志"""
    REPAIR_LOG_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    log_file = REPAIR_LOG_DIR / f"repair_{today}.jsonl"
    record = {
        "timestamp": datetime.now().isoformat(),
        "check_name": check_name,
        "action": action,
        "success": success,
        "detail": detail[:500],
    }
    safe_append_jsonl(log_file, record)


def _record_repair_event(
    check_name: str, action: str, success: bool, status: str,
) -> None:
    """将修复结果写入进化事件流（供 failure_learning 提取反模式）"""
    try:
        from src.evolve.genes import record_event
        record_event({
            "gene_id": "system_repair",
            "intent": "repair",
            "trigger": "heartbeat",
            "action_taken": f"修复 {check_name}: {action}",
            "outcome": "positive" if success else "negative",
            "confidence": 0.0,
            "dimensions_changed": 0,
            "signals_snapshot": [f"system_health:{check_name}:{status}"],
        })
    except Exception as e:
        logger.debug(f"记录修复事件失败: {e}")


def _get_repair_suggestion(check_name: str, status: str) -> str:
    """生成人工修复建议"""
    suggestions = {
        "api_connectivity": "检查 API 网关 (qnaigc.com) 状态，确认 API Key 有效，检查网络连通性",
        "memory_integrity": "检查磁盘是否有坏道，查看最近是否有异常写入，从备份恢复文件",
        "scheduler_status": "查看进程日志 journalctl -u aibot，考虑 systemctl restart aibot",
        "disk_usage": "SSH 登录服务器，手动清理大文件：du -sh /opt/Aibot/* | sort -hr",
        "process_memory": "可能有内存泄漏，考虑 systemctl restart aibot 重启进程",
    }
    return suggestions.get(check_name, f"检查 {check_name} 的具体异常情况")


def _get_recent_error_logs(count: int = 5) -> str:
    """获取最近 N 条 ERROR 日志"""
    today = datetime.now().strftime("%Y-%m-%d")
    log_file = Path("logs") / f"bot_{today}.log"

    if not log_file.exists():
        return "  （无日志文件）"

    try:
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        errors = [line for line in lines if "| ERROR" in line]
        recent = errors[-count:] if errors else []
        if not recent:
            return "  （最近无 ERROR 日志）"
        # 截断每行长度
        return "\n".join(f"  {line[:120]}" for line in recent)
    except Exception:
        return "  （日志读取失败）"
