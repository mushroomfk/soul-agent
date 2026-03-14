"""
systemd 集成工具
提供 sd_notify 支持，兼容非 systemd 环境（如 macOS 本地开发）。
纯 Python socket 实现，零外部依赖。

三个接口：
  - sd_notify(state): 发送状态通知（READY=1 / WATCHDOG=1 / STOPPING=1）
  - is_systemd(): 检测是否运行在 systemd 环境下
  - watchdog_loop(): 后台协程，定时发送看门狗心跳
"""

from __future__ import annotations

import asyncio
import os
import socket

from src.utils.logger import logger


def is_systemd() -> bool:
    """检查当前进程是否运行在 systemd 环境下（NOTIFY_SOCKET 环境变量存在）"""
    return bool(os.environ.get("NOTIFY_SOCKET"))


def sd_notify(state: str) -> bool:
    """
    发送 sd_notify 消息给 systemd。

    常用 state:
      - "READY=1": 服务启动完成
      - "WATCHDOG=1": 看门狗心跳
      - "STATUS=some text": 可读状态描述
      - "STOPPING=1": 开始关闭

    macOS 或非 systemd 环境自动 no-op，返回 False。
    """
    notify_socket = os.environ.get("NOTIFY_SOCKET")
    if not notify_socket:
        return False

    try:
        # systemd 使用 AF_UNIX 数据报 socket
        # NOTIFY_SOCKET 以 @ 开头表示抽象命名空间，替换为 \0
        if notify_socket.startswith("@"):
            notify_socket = "\0" + notify_socket[1:]

        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            sock.connect(notify_socket)
            sock.sendall(state.encode("utf-8"))
            return True
        finally:
            sock.close()

    except Exception as e:
        logger.debug(f"sd_notify 发送失败（不影响运行）: {e}")
        return False


async def watchdog_loop(interval_seconds: int = 50) -> None:
    """
    后台协程，每 interval_seconds 秒发送 WATCHDOG=1 给 systemd。

    WatchdogSec=120s 时，50s 间隔远小于超时的一半（60s），
    给 GC 暂停和 I/O 阻塞留足缓冲。

    运行条件：仅在 is_systemd() 为 True 时启动。
    取消方式：由 asyncio.Task.cancel() 终止。
    """
    logger.info(f"systemd watchdog 协程启动，间隔 {interval_seconds}s")

    while True:
        try:
            await asyncio.sleep(interval_seconds)
            sd_notify("WATCHDOG=1")
        except asyncio.CancelledError:
            logger.info("systemd watchdog 协程已取消")
            raise
        except Exception as e:
            # watchdog 发送失败不应中断循环
            logger.debug(f"watchdog 心跳异常: {e}")
