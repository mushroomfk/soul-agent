"""
实时时间感知 Context Provider
在 build_context 阶段注入当前时间、星期、时段、节日/节气、黄金时段提醒，零 API 调用。
每次 agent 调用前会再次刷新，确保时间始终实时。
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from src.memory.context_provider import ContextProvider, ContextStrategy
from src.utils.logger import logger

if TYPE_CHECKING:
    from src.pipeline import ChatContext

# ──────────────────────────────────────────────
# 时段定义
# ──────────────────────────────────────────────

PERIODS: list[tuple[tuple[int, int], tuple[str, str]]] = [
    ((0, 5), ("凌晨", "夜深了，注意休息")),
    ((5, 8), ("早晨", "早起的灵感最珍贵")),
    ((8, 11), ("上午", "上午适合专注创作")),
    ((11, 13), ("中午", "午间休息一下")),
    ((13, 17), ("下午", "下午适合内容规划和数据复盘")),
    ((17, 19), ("傍晚", "傍晚是小红书流量高峰前奏")),
    ((19, 22), ("晚上", "晚间是小红书流量黄金时段")),
    ((22, 24), ("深夜", "深夜适合复盘和思考明天的内容")),
]

WEEKDAY_CN = ("一", "二", "三", "四", "五", "六", "日")

# ──────────────────────────────────────────────
# 小红书发布黄金时段（基于平台用户活跃高峰）
# ──────────────────────────────────────────────

# (开始小时, 结束小时, 提示)
GOLDEN_HOURS: list[tuple[int, int, str]] = [
    (7, 9, "早高峰黄金时段：通勤时段用户刷小红书高峰，适合发布日常/早安类内容"),
    (11, 14, "午间黄金时段：午休刷手机高峰，适合发布种草/教程/美食类内容"),
    (17, 19, "晚高峰预热时段：下班通勤，适合发布轻松治愈/下班日常类内容"),
    (19, 22, "晚间黄金时段：全天流量最高峰，适合发布精心准备的重点内容"),
]

# ──────────────────────────────────────────────
# 节日/节气/电商节点（扩充版）
# (月, 日) -> (名称, 运营建议)
# ──────────────────────────────────────────────

SPECIAL_DATES: dict[tuple[int, int], tuple[str, str]] = {
    # 公历节日
    (1, 1): ("元旦", "新年开篇内容、年度总结/展望，互动话题'新年第一天做了什么'"),
    (2, 14): ("情人节", "情侣相关内容高流量，单身友好视角也受欢迎，山野浪漫主题"),
    (3, 8): ("妇女节/女神节", "女性赋能、自我关爱内容高峰，艺术疗愈天然契合"),
    (3, 12): ("植树节", "自然环保主题，山野绿植内容"),
    (4, 1): ("愚人节", "趣味互动内容，法斗搞笑日常"),
    (4, 22): ("世界地球日", "环保自然主题，山野生态"),
    (5, 1): ("劳动节", "假期出行、山野打卡、工作坊引流黄金期"),
    (5, 4): ("五四青年节", "青年话题、成长故事"),
    (5, 12): ("母亲节", "亲情温暖内容，陪伴/疗愈主题天然契合"),
    (6, 1): ("儿童节", "童心/治愈向内容，法斗卖萌"),
    (6, 18): ("618", "电商节点，避免硬广但可借势'治愈型好物'种草"),
    (6, 21): ("父亲节", "亲情向内容"),
    (7, 1): ("建党节", "正能量内容"),
    (8, 1): ("建军节", "正能量内容"),
    (9, 10): ("教师节", "感恩/成长话题"),
    (10, 1): ("国庆节", "长假出行、山野打卡黄金期，工作坊引流重点"),
    (10, 31): ("万圣节", "创意变装/氛围感内容，法斗cos"),
    (11, 11): ("双十一", "电商热点，可发'不花钱的疗愈方式'反向种草"),
    (12, 24): ("平安夜", "氛围感内容、冬日温暖主题"),
    (12, 25): ("圣诞节", "节日氛围内容，山野冬日"),
    (12, 31): ("跨年", "年终总结、跨年仪式感内容"),
    # 节气（按常见公历近似日）
    (2, 4): ("立春", "春天来了，万物复苏主题，山野早春内容"),
    (3, 5): ("惊蛰", "春雷始鸣，自然觉醒主题"),
    (3, 20): ("春分", "春日平衡、赏花踏青内容"),
    (4, 5): ("清明", "踏青/自然/怀旧内容，山野春日"),
    (4, 20): ("谷雨", "春末雨季，山野雨景氛围感"),
    (5, 5): ("立夏", "夏天开始，户外/山野避暑主题"),
    (5, 21): ("小满", "小满未满，生活哲学内容"),
    (6, 21): ("夏至", "夏日最长天，户外活动高峰"),
    (7, 7): ("小暑", "盛夏来临，山野避暑"),
    (7, 22): ("大暑", "最热时节，清凉治愈向"),
    (8, 7): ("立秋", "秋天来了，秋日美学内容开始"),
    (9, 7): ("白露", "秋意渐浓，山野秋景"),
    (9, 23): ("秋分", "秋日平衡，丰收/感恩主题"),
    (10, 8): ("寒露", "深秋，红叶/山野秋色"),
    (10, 23): ("霜降", "晚秋，温暖治愈向内容"),
    (11, 7): ("立冬", "冬天开始，温暖/围炉/手作主题"),
    (11, 22): ("小雪", "初雪期待，冬日氛围感"),
    (12, 7): ("大雪", "山野雪景，冬日山居"),
    (12, 22): ("冬至", "团圆/温暖主题，冬日工作坊引流"),
    (1, 20): ("大寒", "最冷时节，温暖治愈向"),
}


def _get_period(now: datetime) -> tuple[str, str]:
    """根据当前小时返回时段名与提示。"""
    h = now.hour
    for (start, end), (label, tip) in PERIODS:
        if start <= h < end:
            return (label, tip)
    return ("晚上", "晚间是小红书流量黄金时段")


def _get_golden_hour(now: datetime) -> str | None:
    """若当前处于小红书黄金发布时段，返回提示。"""
    h = now.hour
    for start, end, tip in GOLDEN_HOURS:
        if start <= h < end:
            return tip
    return None


def _get_special_date(now: datetime) -> tuple[str, str] | None:
    """若当天为特殊日期则返回(名称, 运营建议)，否则返回 None。"""
    return SPECIAL_DATES.get((now.month, now.day))


def _format_time_12h(now: datetime) -> str:
    """格式化为 12 小时制，如 下午3点25分。"""
    h, m = now.hour, now.minute
    period_name, _ = _get_period(now)
    if h == 0:
        hour_12 = 12
    elif h <= 12:
        hour_12 = h
    else:
        hour_12 = h - 12
    return f"{period_name}{hour_12}点{m:02d}分"


def format_time_context(now: datetime | None = None, session_start: datetime | None = None) -> str:
    """
    生成供 system_prompt 使用的时间上下文文本。
    若未传入 now 则使用当前本地时间。
    若传入 session_start，则计算对话持续时间。
    """
    if now is None:
        now = datetime.now()
    period_name, period_tip = _get_period(now)
    weekday_cn = "周" + WEEKDAY_CN[now.weekday()]
    date_str = f"{now.year}年{now.month}月{now.day}日"
    time_str = _format_time_12h(now)

    lines = [
        "## 当前时间",
        "",
        f"{date_str} {weekday_cn} {time_str}",
        f"时段：{period_name}（{period_tip}）",
        "",
        "> 对话历史中每条用户消息带有 `[M/D HH:MM]` 时间戳，仅代表该消息的发送时间。",
        "> 你回复时必须以本段「当前时间」为准，不要被历史消息中的时间表述带偏。",
    ]

    # 黄金时段提示
    golden = _get_golden_hour(now)
    if golden:
        lines.append(f"📌 **发布黄金时段**：{golden}")

    # 节日/节气
    special = _get_special_date(now)
    if special:
        name, advice = special
        lines.append("")
        lines.append(f"今日特殊日期：**{name}**")
        lines.append(f"运营建议：{advice}")

    # 对话持续时间
    if session_start:
        delta = now - session_start
        minutes = int(delta.total_seconds() / 60)
        if minutes >= 1:
            lines.append("")
            lines.append(f"本轮对话已持续约 {minutes} 分钟。")

    return "\n".join(lines)


class TimeAwarenessProvider(ContextProvider):
    """
    时间感知 Provider：注入当前时间、星期、时段、黄金时段及节日提醒。
    key: time_awareness
    """

    def __init__(self):
        super().__init__("time_awareness", ContextStrategy.REPLACE)

    async def provide(self, ctx: "ChatContext") -> str | None:
        # 记录 build_context 时间戳到 metadata，供 agent 调用前刷新
        ctx.metadata["_time_build_at"] = datetime.now()
        content = format_time_context()
        logger.info("时间感知已注入 system_prompt")
        return content


def refresh_time_in_prompt(ctx: "ChatContext") -> None:
    """
    在 agent 调用前刷新 system_prompt 中的时间块。
    替换 context_parts["time_awareness"] 为最新时间，并重新拼接 system_prompt。
    """
    from src.memory.context_provider import ContextRegistry

    session_start = ctx.metadata.get("_time_build_at")
    fresh = format_time_context(session_start=session_start)
    ctx.context_parts["time_awareness"] = fresh

    # 按 DEFAULT_ORDER 重新拼接 system_prompt（保持与 build_context 一致）
    order = list(ContextRegistry.DEFAULT_ORDER)
    for key in ctx.context_parts:
        if key not in order:
            order.append(key)
    parts = [ctx.context_parts[k] for k in order if k in ctx.context_parts and ctx.context_parts[k]]
    ctx.system_prompt = "\n\n---\n\n".join(parts) if parts else ""
