from pathlib import Path
import sys
from datetime import datetime, timedelta
from unittest.mock import patch, AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.scheduler.outreach import (
    DECAY_TIERS,
    SILENCE_CUTOFF_DAYS,
    OUTREACH_JSON_RESPONSE_EXAMPLE,
    _build_outreach_system_prompt,
    _get_decay_params,
    _cooldown_ok,
    _assigned_hours,
)


# ── prompt 模板测试 ──

def test_outreach_prompt_keeps_literal_json_schema():
    prompt = _build_outreach_system_prompt("星哥")
    assert "星哥" in prompt
    assert OUTREACH_JSON_RESPONSE_EXAMPLE in prompt


# ── 衰减参数计算 ──

def _mock_last_conv(days_ago: float):
    """构造 _get_last_conversation_at 的 mock，返回 days_ago 天前的时间"""
    return datetime.now() - timedelta(days=days_ago)


@patch("src.scheduler.outreach._get_last_conversation_at")
def test_decay_active_user(mock_last):
    """0-3 天活跃用户：正常频率"""
    mock_last.return_value = _mock_last_conv(1)
    result = _get_decay_params("user_a")
    assert result == (3, 2)


@patch("src.scheduler.outreach._get_last_conversation_at")
def test_decay_slightly_silent(mock_last):
    """3-7 天稍沉默：降低频率"""
    mock_last.return_value = _mock_last_conv(5)
    result = _get_decay_params("user_b")
    assert result == (2, 4)


@patch("src.scheduler.outreach._get_last_conversation_at")
def test_decay_noticeably_silent(mock_last):
    """7-14 天明显沉默：大幅降低"""
    mock_last.return_value = _mock_last_conv(10)
    result = _get_decay_params("user_c")
    assert result == (1, 12)


@patch("src.scheduler.outreach._get_last_conversation_at")
def test_decay_long_silent(mock_last):
    """14-30 天长期沉默：每天最多一次"""
    mock_last.return_value = _mock_last_conv(20)
    result = _get_decay_params("user_d")
    assert result == (1, 24)


@patch("src.scheduler.outreach._get_last_conversation_at")
def test_decay_cutoff(mock_last):
    """>30 天：停止触达"""
    mock_last.return_value = _mock_last_conv(35)
    result = _get_decay_params("user_e")
    assert result is None


@patch("src.scheduler.outreach._get_last_conversation_at")
def test_decay_no_conversation_record(mock_last):
    """无对话记录：停止触达"""
    mock_last.return_value = None
    result = _get_decay_params("user_f")
    assert result is None


@patch("src.scheduler.outreach._get_last_conversation_at")
def test_decay_boundary_exactly_3_days(mock_last):
    """边界值：正好 3 天（含微量误差），落在活跃档或稍沉默档"""
    mock_last.return_value = _mock_last_conv(2.99)
    result = _get_decay_params("user_g")
    assert result == (3, 2)


@patch("src.scheduler.outreach._get_last_conversation_at")
def test_decay_boundary_just_over_3_days(mock_last):
    """边界值：刚超过 3 天，进入稍沉默档"""
    mock_last.return_value = _mock_last_conv(3.1)
    result = _get_decay_params("user_h")
    assert result == (2, 4)


# ── 冷却检查 + 动态参数 ──

@patch("src.scheduler.outreach._get_last_conversation_at", return_value=None)
@patch("src.scheduler.outreach.get_outreach_target")
def test_cooldown_respects_dynamic_max(mock_target, mock_last):
    """动态 max_per_day 生效：今日已达上限时拒绝"""
    mock_target.return_value = {
        "date": datetime.now().strftime("%Y-%m-%d"),
        "count_today": 1,
        "last_at": "",
    }
    # max_per_day=1，已触达 1 次 → 应被拒绝
    ok, reason = _cooldown_ok("user_x", max_per_day=1, min_interval_hours=2)
    assert not ok
    assert "上限" in reason


@patch("src.scheduler.outreach._get_last_conversation_at", return_value=None)
@patch("src.scheduler.outreach.get_outreach_target")
def test_cooldown_respects_dynamic_interval(mock_target, mock_last):
    """动态 min_interval_hours 生效：间隔不足时拒绝"""
    mock_target.return_value = {
        "date": datetime.now().strftime("%Y-%m-%d"),
        "count_today": 0,
        "last_at": (datetime.now() - timedelta(hours=3)).isoformat(),
    }
    # min_interval_hours=12，3 小时前刚触达 → 应被拒绝
    ok, reason = _cooldown_ok("user_y", max_per_day=3, min_interval_hours=12)
    assert not ok
    assert "不足" in reason


# ── 多用户遍历 ──

@pytest.mark.anyio
@patch("src.scheduler.outreach._think_for_user", new_callable=AsyncMock)
@patch("src.config.list_user_ids", return_value=["u1", "u2", "u3"])
async def test_proactive_think_iterates_all_users(mock_ids, mock_think):
    """proactive_think 遍历所有用户"""
    from src.scheduler.outreach import proactive_think

    mock_think.return_value = False

    with patch("src.scheduler.proactive._bot_ref", new=MagicMock()):
        await proactive_think()

    assert mock_think.call_count == 3
    called_uids = [call.args[0] for call in mock_think.call_args_list]
    assert called_uids == ["u1", "u2", "u3"]


@pytest.mark.anyio
@patch("src.scheduler.outreach._think_for_user", new_callable=AsyncMock)
@patch("src.config.list_user_ids", return_value=["u1", "u2", "u3"])
async def test_proactive_think_isolates_errors(mock_ids, mock_think):
    """单用户异常不影响其他用户"""
    from src.scheduler.outreach import proactive_think

    mock_think.side_effect = [Exception("boom"), False, True]

    with patch("src.scheduler.proactive._bot_ref", new=MagicMock()):
        await proactive_think()

    assert mock_think.call_count == 3


# ── 时段分散 ──

def test_assigned_hours_within_range():
    """分配时段在 8-22 范围内"""
    hours = _assigned_hours("user_a", 3)
    assert all(8 <= h <= 22 for h in hours)
    assert len(hours) == 3


def test_assigned_hours_count_matches_slots():
    """slot_count 对应分配时段数量"""
    assert len(_assigned_hours("user_b", 1)) == 1
    assert len(_assigned_hours("user_b", 3)) == 3
    assert len(_assigned_hours("user_b", 5)) == 5


def test_assigned_hours_deterministic():
    """同一天同一用户，多次调用结果一致"""
    h1 = _assigned_hours("user_c", 3)
    h2 = _assigned_hours("user_c", 3)
    assert h1 == h2


def test_assigned_hours_differ_across_users():
    """不同用户的时段分配不同（大概率）"""
    h1 = _assigned_hours("user_x", 3)
    h2 = _assigned_hours("user_y", 3)
    # 15 个时段里选 3 个，完全相同的概率很低
    assert h1 != h2


def test_assigned_hours_sorted():
    """返回的时段是升序排列的"""
    hours = _assigned_hours("user_d", 5)
    assert hours == sorted(hours)


def test_assigned_hours_cap_at_available():
    """slot_count 超过可用时段时，返回全部时段"""
    hours = _assigned_hours("user_e", 100)
    assert hours == list(range(8, 23))
