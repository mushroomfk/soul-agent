"""
心跳巡检系统（OpenClaw 式）
每 30 分钟执行 6 项健康检查，写 HEARTBEAT.md 清单。
检测到异常时触发自修复引擎，修不好上报管理员。

6 项检查：API 连通性、内存文件完整性、调度器状态、磁盘用量、进程内存、错误率。
"""

from __future__ import annotations

import asyncio
import json
import platform
import resource
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from src.config import MEMORY_DIR, SOUL_DIR, AI_GENERATED_DIR, llm_config
from src.utils.logger import logger
from src.utils.safe_io import safe_write_json, safe_write_text

# ── 常量 ──────────────────────────────────────

HEARTBEAT_MD_PATH = AI_GENERATED_DIR / "HEARTBEAT.md"
HEARTBEAT_HISTORY_DIR = MEMORY_DIR / "heartbeat"
MAX_HEARTBEAT_FILES = 48  # 24 小时 × 每 30 分钟 = 48 个历史文件

# API 探测超时
API_PROBE_TIMEOUT = 15

# 磁盘阈值
DISK_WARNING_MB = 500
DISK_CRITICAL_MB = 100

# 进程内存阈值 (MB)，3.7GB 服务器上 Python 进程（含 Embedding 模型 + ChromaDB）基线约 800MB
MEMORY_WARNING_MB = 1536

# 错误率阈值（每 30 分钟）
ERROR_WARNING_COUNT = 10
ERROR_CRITICAL_COUNT = 50

# 进程启动时间（用于计算 uptime）
_process_start_time: float = time.time()

# 最新健康报告（供 watchdog_loop STATUS 使用）
latest_health_report: dict[str, Any] = {}


# ── 主入口 ──────────────────────────────────

async def run_heartbeat() -> dict[str, Any]:
    """
    主心跳函数，由 APScheduler 每 30 分钟调用。

    流程：
    1. 并发执行所有健康检查
    2. 综合判定整体状态
    3. 异常项触发自修复
    4. 恢复的项解除熔断
    5. 写 HEARTBEAT.md + 历史文件
    6. 反复异常发进化信号
    """
    global latest_health_report

    # 1. 并发执行检查
    checks = await _run_all_checks()

    # 2. 综合判定
    overall = _compute_overall_status(checks)

    report = {
        "timestamp": datetime.now().isoformat(),
        "overall": overall,
        "checks": checks,
        "uptime_hours": (time.time() - _process_start_time) / 3600,
    }

    # 3. 异常时触发修复
    repair_result = None
    if overall != "ok":
        try:
            from src.repair.engine import attempt_repair
            repair_result = await attempt_repair(report)
            report["repair"] = repair_result
        except Exception as e:
            logger.error(f"自修复引擎调用失败: {e}")
            report["repair"] = {"error": str(e)}

    # 4. 写 HEARTBEAT.md
    md_content = _render_heartbeat_md(report, repair_result)
    try:
        safe_write_text(HEARTBEAT_MD_PATH, md_content)
    except Exception as e:
        logger.error(f"写 HEARTBEAT.md 失败: {e}")

    # 5. 写历史文件
    _save_heartbeat_history(report)
    _cleanup_old_heartbeats()

    # 6. 反复异常发进化信号
    await _emit_health_evolve_signals(checks)

    # 7. 系统健康时执行「微思考」——让心跳不只是运维，还能产出想法
    if overall == "ok":
        await _micro_think()

    latest_health_report = report
    logger.info(f"心跳巡检完成: {overall}")
    return report


# ── 6 项健康检查 ──────────────────────────────

async def _run_all_checks() -> dict[str, dict]:
    """并发执行所有检查"""
    loop = asyncio.get_event_loop()

    # API 检查是 async 的，调度器检查需要在主线程访问 APScheduler
    api_task = asyncio.create_task(_check_api_connectivity())
    scheduler_task = asyncio.create_task(_check_scheduler_status_async())

    # 纯 I/O 同步检查放到线程池
    memory_task = loop.run_in_executor(None, _check_memory_integrity)
    disk_task = loop.run_in_executor(None, _check_disk_usage)
    process_task = loop.run_in_executor(None, _check_process_memory)
    error_task = loop.run_in_executor(None, _check_error_rate)

    results = await asyncio.gather(
        api_task, scheduler_task, memory_task,
        disk_task, process_task, error_task,
        return_exceptions=True,
    )

    check_names = [
        "api_connectivity", "scheduler_status", "memory_integrity",
        "disk_usage", "process_memory", "error_rate",
    ]

    checks = {}
    for name, result in zip(check_names, results):
        if isinstance(result, Exception):
            checks[name] = {"status": "degraded", "error": str(result)}
        else:
            checks[name] = result

    return checks


async def _check_api_connectivity() -> dict[str, Any]:
    """
    API 连通性检查：向探针模型发 1-token 请求，带重试。
    单次超时判 degraded，连续全部失败才 critical，避免误报。
    """
    probe_model = llm_config.chat_fallback_model or llm_config.aux_model
    last_error = ""

    # 最多尝试 2 次（首次 + 1 次重试），减少偶发超时误报
    for attempt in range(2):
        start = time.monotonic()
        try:
            from src.config import get_async_llm_client

            client = get_async_llm_client(probe_model)
            resp = await asyncio.wait_for(
                client.chat.completions.create(
                    model=probe_model,
                    messages=[{"role": "user", "content": "ping"}],
                    max_tokens=1,
                ),
                timeout=API_PROBE_TIMEOUT,
            )
            latency_ms = (time.monotonic() - start) * 1000

            return {
                "status": "ok",
                "latency_ms": round(latency_ms),
                "model": probe_model,
            }

        except asyncio.TimeoutError:
            last_error = f"超时 ({API_PROBE_TIMEOUT}s)"
        except Exception as e:
            err_str = str(e)[:100]
            # 429 限流不代表网关不可达，降为 degraded 而非 critical
            if "429" in err_str:
                return {"status": "degraded", "error": err_str, "model": probe_model}
            last_error = err_str

        # 重试前短暂等待
        if attempt < 1:
            await asyncio.sleep(3)

    # 两次全部失败才 critical
    return {"status": "critical", "error": last_error, "model": probe_model}


def _check_memory_integrity() -> dict[str, Any]:
    """
    内存文件完整性检查：验证关键文件可解析。
    """
    # JSON 文件列表
    json_files = [
        MEMORY_DIR / "mind_state.json",
        MEMORY_DIR / "timeline.json",
        MEMORY_DIR / "evolution" / "state.json",
        MEMORY_DIR / "evolution" / "genes.json",
    ]
    # Markdown 文件列表
    md_files = [
        AI_GENERATED_DIR / "personality.md",
        SOUL_DIR / "persona.md",
    ]

    total = len(json_files) + len(md_files)
    corrupted = []

    for f in json_files:
        if not f.exists():
            corrupted.append(str(f))
            continue
        try:
            content = f.read_text(encoding="utf-8").strip()
            if not content:
                corrupted.append(str(f))
                continue
            json.loads(content)
        except (json.JSONDecodeError, Exception):
            corrupted.append(str(f))

    for f in md_files:
        if not f.exists() or f.stat().st_size == 0:
            corrupted.append(str(f))

    valid = total - len(corrupted)
    if corrupted:
        status = "critical" if len(corrupted) > 2 else "degraded"
    else:
        status = "ok"

    return {
        "status": status,
        "files_checked": total,
        "valid": valid,
        "corrupted_files": corrupted,
    }


async def _check_scheduler_status_async() -> dict[str, Any]:
    """
    调度器状态检查的 async 包装。
    APScheduler 在主线程创建，从主线程（事件循环线程）访问更安全。
    """
    return _check_scheduler_status()


def _check_scheduler_status() -> dict[str, Any]:
    """
    调度器状态检查：APScheduler 是否在运行、job 数量是否正常。
    """
    try:
        from src.scheduler.reflect_scheduler import get_scheduler

        scheduler = get_scheduler()
        if scheduler is None:
            return {"status": "critical", "running": False, "job_count": 0, "missed_jobs": []}

        running = scheduler.running
        jobs = scheduler.get_jobs()
        job_count = len(jobs)

        # 检查是否有 job 的 next_run_time 在过去（漏跑）
        now = datetime.now(jobs[0].next_run_time.tzinfo) if jobs and jobs[0].next_run_time else datetime.now()
        missed = []
        for job in jobs:
            if job.next_run_time and job.next_run_time < now - timedelta(minutes=5):
                missed.append(job.id)

        if not running:
            status = "critical"
        elif missed:
            status = "degraded"
        else:
            status = "ok"

        return {
            "status": status,
            "running": running,
            "job_count": job_count,
            "missed_jobs": missed,
        }

    except Exception as e:
        return {"status": "degraded", "error": str(e)[:100], "running": False, "job_count": 0, "missed_jobs": []}


def _check_disk_usage() -> dict[str, Any]:
    """
    磁盘用量检查：检查 Bot 所在分区的可用空间。
    """
    try:
        usage = shutil.disk_usage(MEMORY_DIR)
        free_gb = usage.free / (1024 ** 3)
        total_gb = usage.total / (1024 ** 3)
        free_mb = usage.free / (1024 ** 2)

        # memory/ 目录大小
        memory_dir_mb = _get_dir_size_mb(MEMORY_DIR)

        if free_mb < DISK_CRITICAL_MB:
            status = "critical"
        elif free_mb < DISK_WARNING_MB:
            status = "warning"
        else:
            status = "ok"

        return {
            "status": status,
            "free_gb": round(free_gb, 1),
            "total_gb": round(total_gb, 1),
            "memory_dir_mb": round(memory_dir_mb, 1),
        }

    except Exception as e:
        return {"status": "degraded", "error": str(e)[:100]}


def _check_process_memory() -> dict[str, Any]:
    """
    进程内存检查：当前进程 RSS（非峰值）。
    Linux 从 /proc/self/status 读 VmRSS（准确反映当前占用），
    macOS fallback 到 resource.getrusage 的 ru_maxrss（峰值近似）。
    """
    try:
        rss_mb = _get_current_rss_mb()
        status = "warning" if rss_mb > MEMORY_WARNING_MB else "ok"
        return {"status": status, "rss_mb": round(rss_mb)}
    except Exception as e:
        return {"status": "ok", "error": str(e)[:100], "rss_mb": 0}


def _get_current_rss_mb() -> float:
    """获取当前进程 RSS (MB)。Linux 读 /proc，macOS fallback ru_maxrss"""
    # Linux: /proc/self/status 的 VmRSS 是精确的当前 RSS
    proc_status = Path("/proc/self/status")
    if proc_status.exists():
        for line in proc_status.read_text().splitlines():
            if line.startswith("VmRSS:"):
                # 格式: "VmRSS:    123456 kB"
                return int(line.split()[1]) / 1024
    # macOS fallback: ru_maxrss 是峰值（字节），不是当前值，但无更好选择
    ru = resource.getrusage(resource.RUSAGE_SELF)
    if platform.system() == "Darwin":
        return ru.ru_maxrss / (1024 * 1024)
    return ru.ru_maxrss / 1024


def _check_error_rate() -> dict[str, Any]:
    """
    错误率检查：扫描最近 30 分钟日志中的 ERROR/WARNING 数量。
    """
    today = datetime.now().strftime("%Y-%m-%d")
    log_file = Path("logs") / f"bot_{today}.log"

    if not log_file.exists():
        return {"status": "ok", "errors_30m": 0, "warnings_30m": 0, "top_errors": []}

    try:
        cutoff = datetime.now() - timedelta(minutes=30)
        cutoff_str = cutoff.strftime("%Y-%m-%d %H:%M")

        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()

        errors = 0
        warnings = 0
        error_samples = []

        for line in reversed(lines):
            # loguru 格式: "2026-02-28 14:30:00 | ERROR   | ..."
            if len(line) < 20:
                continue

            timestamp_part = line[:16]  # "2026-02-28 14:30"
            if timestamp_part < cutoff_str:
                break  # 日志是时间顺序的，到达 30 分钟前就停

            if "| ERROR" in line:
                errors += 1
                if len(error_samples) < 3:
                    error_samples.append(line[:150])
            elif "| WARNING" in line:
                warnings += 1

        if errors >= ERROR_CRITICAL_COUNT:
            status = "critical"
        elif errors >= ERROR_WARNING_COUNT:
            status = "warning"
        else:
            status = "ok"

        return {
            "status": status,
            "errors_30m": errors,
            "warnings_30m": warnings,
            "top_errors": error_samples,
        }

    except Exception as e:
        return {"status": "ok", "error": str(e)[:100], "errors_30m": 0, "warnings_30m": 0, "top_errors": []}


# ── HEARTBEAT.md 渲染 ────────────────────────

def _compute_overall_status(checks: dict[str, dict]) -> str:
    """综合所有检查项，判定整体状态"""
    statuses = [c.get("status", "ok") for c in checks.values()]
    if "critical" in statuses:
        return "critical"
    if "degraded" in statuses or "warning" in statuses:
        return "degraded"
    return "ok"


def _render_heartbeat_md(report: dict, repair_result: dict | None) -> str:
    """渲染 OpenClaw 风格的 HEARTBEAT.md 清单"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M CST")
    overall = report.get("overall", "ok").upper()
    uptime = report.get("uptime_hours", 0)

    lines = [
        "# Heartbeat Report",
        f"Last check: {now}",
        f"Overall: {overall}",
        f"Uptime: {uptime:.1f} hours",
        "",
        "## Checklist",
    ]

    checks = report.get("checks", {})
    check_labels = {
        "api_connectivity": "API Connectivity",
        "memory_integrity": "Memory Integrity",
        "scheduler_status": "Scheduler Status",
        "disk_usage": "Disk Usage",
        "process_memory": "Process Memory",
        "error_rate": "Error Rate",
    }

    repaired_checks = set()
    if repair_result:
        repaired_checks = set(repair_result.get("repaired", []))

    for check_name, label in check_labels.items():
        result = checks.get(check_name, {})
        status = result.get("status", "ok").upper()
        detail = _format_check_detail(check_name, result)

        if status == "OK":
            marker = "[x]"
        else:
            marker = "[!]"

        repair_note = ""
        if check_name in repaired_checks:
            repair_note = " → 已自动修复 ✓"

        lines.append(f"- {marker} {label}: {status} ({detail}){repair_note}")

    # 近期修复记录
    lines.append("")
    lines.append("## Recent Repairs")
    if repair_result and (repair_result.get("repaired") or repair_result.get("failed")):
        for name in repair_result.get("repaired", []):
            lines.append(f"- [{now[:16]}] {name}: 自动修复成功")
        for name in repair_result.get("failed", []):
            lines.append(f"- [{now[:16]}] {name}: 修复失败，等待重试")
    else:
        lines.append("- None")

    # 上报状态
    lines.append("")
    lines.append("## Escalated (已上报管理员)")
    escalated = repair_result.get("escalated", []) if repair_result else []
    if escalated:
        for name in escalated:
            lines.append(f"- [{now[:16]}] {name}: 修复失败，已上报等待人工处理")
    else:
        lines.append("- 无")

    lines.append("")
    return "\n".join(lines)


def _format_check_detail(check_name: str, result: dict) -> str:
    """格式化单项检查的详情文本"""
    if check_name == "api_connectivity":
        if result.get("status") == "ok":
            return f"latency: {result.get('latency_ms', '?')}ms"
        return result.get("error", "unknown error")[:60]

    if check_name == "memory_integrity":
        valid = result.get("valid", 0)
        total = result.get("files_checked", 0)
        return f"{valid}/{total} files valid"

    if check_name == "scheduler_status":
        count = result.get("job_count", 0)
        missed = len(result.get("missed_jobs", []))
        if missed:
            return f"{count} jobs, {missed} missed"
        return f"{count} jobs active"

    if check_name == "disk_usage":
        return f"{result.get('free_gb', '?')} GB free"

    if check_name == "process_memory":
        return f"{result.get('rss_mb', '?')} MB RSS"

    if check_name == "error_rate":
        return f"{result.get('errors_30m', 0)} errors in 30m"

    return str(result.get("status", "?"))


# ── 历史文件管理 ──────────────────────────────

def _save_heartbeat_history(report: dict) -> None:
    """保存心跳历史到 memory/heartbeat/"""
    HEARTBEAT_HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    filename = datetime.now().strftime("%Y-%m-%d_%H%M") + ".json"
    filepath = HEARTBEAT_HISTORY_DIR / filename
    try:
        safe_write_json(filepath, report)
    except Exception as e:
        logger.debug(f"心跳历史保存失败: {e}")


def _cleanup_old_heartbeats() -> None:
    """清理超过 MAX_HEARTBEAT_FILES 的历史文件（FIFO）"""
    if not HEARTBEAT_HISTORY_DIR.exists():
        return
    files = sorted(HEARTBEAT_HISTORY_DIR.glob("*.json"))
    if len(files) <= MAX_HEARTBEAT_FILES:
        return
    for f in files[: len(files) - MAX_HEARTBEAT_FILES]:
        try:
            f.unlink()
        except Exception:
            pass


# ── 进化信号 ──────────────────────────────────

async def _emit_health_evolve_signals(checks: dict[str, dict]) -> None:
    """
    反复异常时注入 system_health 信号到进化引擎。
    判定标准：24h 内同一检查项 >= 3 次非 ok。
    """
    recurrence = _count_recent_anomalies()

    for check_name, count in recurrence.items():
        if count < 3:
            continue

        status = checks.get(check_name, {}).get("status", "?")
        signal = {
            "type": "system_health",
            "detail": f"{check_name} 持续异常 ({count} 次/24h): {status}",
            "urgency": 0.6 if count >= 3 else 0.3,
            "source": "heartbeat",
            "timestamp": datetime.now().isoformat(),
        }

        try:
            from src.evolve.engine import _load_state, _save_state
            state = _load_state()
            signals = state.get("recent_signals", [])
            signals.append(signal)
            # 保持上限
            state["recent_signals"] = signals[-50:]
            _save_state(state)
            logger.info(f"进化信号: {check_name} 持续异常 ({count} 次/24h)")
        except Exception as e:
            logger.debug(f"进化信号注入失败: {e}")


def _count_recent_anomalies() -> dict[str, int]:
    """统计最近 24h 各检查项的异常次数"""
    if not HEARTBEAT_HISTORY_DIR.exists():
        return {}

    cutoff = datetime.now() - timedelta(hours=24)
    counts: dict[str, int] = {}

    for f in sorted(HEARTBEAT_HISTORY_DIR.glob("*.json"), reverse=True):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            ts = data.get("timestamp", "")
            if ts and ts < cutoff.isoformat():
                break

            for check_name, result in data.get("checks", {}).items():
                if result.get("status", "ok") != "ok":
                    counts[check_name] = counts.get(check_name, 0) + 1

        except Exception:
            continue

    return counts


# ── 工具函数 ──────────────────────────────────

def _get_dir_size_mb(path: Path) -> float:
    """计算目录总大小 (MB)"""
    total = 0
    try:
        for f in path.rglob("*"):
            if f.is_file():
                total += f.stat().st_size
    except Exception:
        pass
    return total / (1024 * 1024)


# ── 微思考（心跳产出）──────────────────────────

# 每 2 小时最多一次微思考（避免频繁调用 LLM）
_last_micro_think: float = 0
_MICRO_THINK_INTERVAL = 2 * 3600


async def _micro_think() -> None:
    """
    心跳附带的微思考：在系统健康时花极低成本（1 次 LLM 调用）
    想一件关于用户或当前处境的事，写入进化信号供后续使用。

    目的：让心跳从纯运维变成「Bot 在安静时也在思考」的机制。
    """
    global _last_micro_think

    now = time.time()
    if now - _last_micro_think < _MICRO_THINK_INTERVAL:
        return
    _last_micro_think = now

    # 只在白天执行微思考（8:00-22:00），深夜不浪费 token
    hour = datetime.now().hour
    if hour < 8 or hour >= 22:
        return

    try:
        from src.config import get_async_llm_client, PRIMARY_SENDER_ID
        from src.mind.state import get_outreach_sender_id
        from src.scheduler import proactive as _proactive
        from src.memory.emotional import read_profile
        from src.memory.procedural import read_strategies
        from src.utils.rate_limit import retry_with_backoff

        target_sender_id = (
            (_proactive._default_sender_id or get_outreach_sender_id() or PRIMARY_SENDER_ID).strip()
        )
        profile = read_profile(user_id=target_sender_id) or "暂不了解"
        strategies = read_strategies() or ""

        system = (
            "你是一个有内心世界的 AI 伙伴。现在是安静时刻，没有用户在跟你聊天。"
            "基于你对用户的了解，自由地想一件事——"
            "可以是对用户近况的思考、一个新发现、一个待验证的想法、或者想提醒自己的事。"
            "输出一句话即可（20-50字），不要输出 JSON。"
        )
        user_content = f"用户画像：{profile[:300]}\n策略库摘要：{strategies[:200]}"

        client = get_async_llm_client(llm_config.aux_model)
        resp = await retry_with_backoff(
            client.chat.completions.create,
            model=llm_config.aux_model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user_content},
            ],
            max_tokens=100,
            temperature=0.8,
            max_retries=1,
            base_delay=2.0,
        )
        thought = (resp.choices[0].message.content or "").strip()

        if thought and len(thought) > 5:
            # 写入进化信号，供后续进化自省或触达参考
            from src.evolve.engine import _load_state, _save_state
            state = _load_state()
            signals = state.get("recent_signals", [])
            signals.append({
                "type": "micro_think",
                "detail": thought,
                "urgency": 0.1,
                "source": "heartbeat",
                "timestamp": datetime.now().isoformat(),
            })
            state["recent_signals"] = signals[-50:]
            _save_state(state)
            logger.debug(f"心跳微思考: {thought[:60]}")

    except Exception as e:
        logger.debug(f"心跳微思考跳过: {e}")
