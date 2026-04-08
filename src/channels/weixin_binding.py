"""
微信新账号绑定服务。

在主控私聊中执行命令后：
1. 拉取新的扫码内容；
2. 返回二维码图片和操作说明；
3. 后台轮询扫码结果，必要时自动刷新二维码；
4. 登录成功后写入 OpenClaw 微信状态目录，并尝试热加载新账号。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable

import httpx

from src.config import channel_config, is_primary_sender_id, weixin_config
from src.utils.logger import logger
from src.utils.safe_io import safe_write_json

DEFAULT_QR_API_BASE_URL = "https://ilinkai.weixin.qq.com"
DEFAULT_ILINK_BOT_TYPE = "3"
ACTIVE_LOGIN_TTL_SECONDS = 5 * 60
LOGIN_TIMEOUT_SECONDS = 8 * 60
QR_POLL_TIMEOUT_SECONDS = 35
QR_POLL_INTERVAL_SECONDS = 1
MAX_QR_REFRESH_COUNT = 3

WEIXIN_BIND_COMMANDS = {
    "/wx-bind",
    "/weixin-bind",
    "/wx-login",
    "绑定新微信",
    "接入新微信",
    "新增微信",
}

SendTextCallback = Callable[[str, str], Awaitable[None]]
SendImageCallback = Callable[[str, str], Awaitable[None]]


@dataclass(slots=True)
class AccountBoundResult:
    hot_loaded: bool = False
    note: str = ""


AccountBoundCallback = Callable[[str], Awaitable[AccountBoundResult]]


@dataclass(slots=True)
class WeixinBindSession:
    chat_id: str
    session_key: str
    qrcode: str
    qr_content: str
    qr_image_base64: str | None
    started_at_monotonic: float
    current_api_base_url: str = DEFAULT_QR_API_BASE_URL
    qr_refresh_count: int = 1
    scanned_notified: bool = False
    render_warning: str = ""
    task: asyncio.Task | None = None

    def is_active(self) -> bool:
        if self.task and self.task.done():
            return False
        return (time.monotonic() - self.started_at_monotonic) < ACTIVE_LOGIN_TTL_SECONDS


class WeixinBindingService:
    def __init__(self):
        self._sessions: dict[str, WeixinBindSession] = {}
        self._lock = asyncio.Lock()
        self._send_text: SendTextCallback | None = None
        self._send_image: SendImageCallback | None = None
        self._on_account_bound: AccountBoundCallback | None = None

    def configure(
        self,
        *,
        send_text: SendTextCallback | None = None,
        send_image: SendImageCallback | None = None,
        on_account_bound: AccountBoundCallback | None = None,
    ) -> None:
        self._send_text = send_text
        self._send_image = send_image
        self._on_account_bound = on_account_bound

    async def start_or_reuse(self, chat_id: str) -> tuple[WeixinBindSession, bool]:
        async with self._lock:
            existing = self._sessions.get(chat_id)
            if existing and existing.is_active():
                return existing, False

            if existing and existing.task and not existing.task.done():
                existing.task.cancel()

            session = await self._create_session(chat_id)
            session.task = asyncio.create_task(
                self._watch_login(session),
                name=f"wx-bind-{session.session_key[:12]}",
            )
            session.task.add_done_callback(self._log_task_result)
            self._sessions[chat_id] = session
            return session, True

    async def _create_session(self, chat_id: str) -> WeixinBindSession:
        qr_payload = await self._fetch_qr_code()
        qr_image_base64, render_warning = await self._try_render_qr_image(qr_payload["qr_content"])
        return WeixinBindSession(
            chat_id=chat_id,
            session_key=uuid.uuid4().hex,
            qrcode=qr_payload["qrcode"],
            qr_content=qr_payload["qr_content"],
            qr_image_base64=qr_image_base64,
            started_at_monotonic=time.monotonic(),
            render_warning=render_warning,
        )

    async def _watch_login(self, session: WeixinBindSession) -> None:
        deadline = time.monotonic() + LOGIN_TIMEOUT_SECONDS
        try:
            while time.monotonic() < deadline:
                status = await self._poll_qr_status(
                    api_base_url=session.current_api_base_url,
                    qrcode=session.qrcode,
                )
                state = str(status.get("status") or "").strip().lower()

                if state == "wait":
                    await asyncio.sleep(QR_POLL_INTERVAL_SECONDS)
                    continue

                if state == "scaned":
                    if not session.scanned_notified:
                        session.scanned_notified = True
                        await self._push_text(
                            session.chat_id,
                            "新微信已扫码，请在手机上继续确认授权。",
                        )
                    await asyncio.sleep(QR_POLL_INTERVAL_SECONDS)
                    continue

                if state == "scaned_but_redirect":
                    redirect_host = str(status.get("redirect_host") or "").strip()
                    if redirect_host:
                        session.current_api_base_url = f"https://{redirect_host}"
                    await asyncio.sleep(QR_POLL_INTERVAL_SECONDS)
                    continue

                if state == "expired":
                    if session.qr_refresh_count >= MAX_QR_REFRESH_COUNT:
                        await self._push_text(
                            session.chat_id,
                            "微信绑定超时：二维码已多次过期，请重新发送 `/wx-bind` 获取新二维码。",
                        )
                        return

                    refreshed = await self._refresh_session_qr(session)
                    refresh_text = (
                        f"二维码已过期，已自动刷新（{refreshed.qr_refresh_count}/{MAX_QR_REFRESH_COUNT}），请用新微信重新扫码。"
                    )
                    if refreshed.qr_image_base64:
                        await self._push_text(session.chat_id, refresh_text)
                        await self._push_image(session.chat_id, refreshed.qr_image_base64)
                    else:
                        fallback_text = (
                            f"{refresh_text}\n\n"
                            "当前环境暂时无法直接发二维码图片。"
                            " 请打开下面链接展示二维码后，再让新微信扫码：\n"
                            f"{refreshed.qr_content}"
                        )
                        if refreshed.render_warning:
                            fallback_text += f"\n\n{refreshed.render_warning}"
                        await self._push_text(session.chat_id, fallback_text)
                    await asyncio.sleep(QR_POLL_INTERVAL_SECONDS)
                    continue

                if state == "confirmed":
                    await self._finalize_success(session, status)
                    return

                logger.warning(f"未知微信扫码状态: {status}")
                await asyncio.sleep(QR_POLL_INTERVAL_SECONDS)

            await self._push_text(
                session.chat_id,
                "微信绑定超时，请重新发送 `/wx-bind` 生成新二维码。",
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"微信绑定后台轮询失败: {e}")
            await self._push_text(
                session.chat_id,
                f"微信绑定流程异常中断：{e}",
            )
        finally:
            async with self._lock:
                current = self._sessions.get(session.chat_id)
                if current is session:
                    self._sessions.pop(session.chat_id, None)

    async def _refresh_session_qr(self, session: WeixinBindSession) -> WeixinBindSession:
        qr_payload = await self._fetch_qr_code()
        qr_image_base64, render_warning = await self._try_render_qr_image(qr_payload["qr_content"])
        session.qrcode = qr_payload["qrcode"]
        session.qr_content = qr_payload["qr_content"]
        session.qr_image_base64 = qr_image_base64
        session.started_at_monotonic = time.monotonic()
        session.current_api_base_url = DEFAULT_QR_API_BASE_URL
        session.scanned_notified = False
        session.qr_refresh_count += 1
        session.render_warning = render_warning
        return session

    async def _finalize_success(self, session: WeixinBindSession, status: dict) -> None:
        raw_account_id = str(status.get("ilink_bot_id") or "").strip()
        bot_token = str(status.get("bot_token") or "").strip()
        base_url = str(status.get("baseurl") or "").strip() or DEFAULT_QR_API_BASE_URL
        user_id = str(status.get("ilink_user_id") or "").strip()

        if not raw_account_id:
            raise RuntimeError("登录成功，但服务端未返回账号 ID")
        if not bot_token:
            raise RuntimeError("登录成功，但服务端未返回 bot token")

        account_id = normalize_account_id(raw_account_id)
        self._persist_account(
            account_id=account_id,
            token=bot_token,
            base_url=base_url,
            user_id=user_id,
        )

        result = AccountBoundResult(
            hot_loaded=False,
            note="账号已写入本地 OpenClaw 登录态。",
        )
        if self._on_account_bound:
            try:
                result = await self._on_account_bound(account_id)
            except Exception as e:
                logger.error(f"新微信账号热加载失败 {account_id}: {e}")
                result = AccountBoundResult(
                    hot_loaded=False,
                    note=(
                        "账号已写入本地登录态，但热加载失败。"
                        " 你可以执行 `./start.sh restart` 让新账号生效。"
                    ),
                )

        text = (
            "新微信已接入成功。\n"
            f"账号 ID: {account_id}\n"
            "这个新微信号本身已经是机器人入口。\n"
            "需要用另一个微信号给它发消息，或者把它拉进群里和它聊天。\n"
            "在这个新微信自己的会话列表里，不会额外出现一个“机器人联系人”。"
        )
        if result.note:
            text += f"\n\n{result.note}"
        await self._push_text(session.chat_id, text)

    async def _fetch_qr_code(self) -> dict[str, str]:
        url = f"{DEFAULT_QR_API_BASE_URL}/ilink/bot/get_bot_qrcode"
        timeout = httpx.Timeout(20.0, connect=10.0)
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            resp = await client.get(url, params={"bot_type": DEFAULT_ILINK_BOT_TYPE})
            resp.raise_for_status()
            data = resp.json()

        qrcode = str(data.get("qrcode") or "").strip()
        qr_content = str(data.get("qrcode_img_content") or "").strip()
        if not qrcode or not qr_content:
            raise RuntimeError(f"微信二维码响应异常: {data}")
        return {"qrcode": qrcode, "qr_content": qr_content}

    async def _poll_qr_status(self, *, api_base_url: str, qrcode: str) -> dict:
        url = f"{api_base_url.rstrip('/')}/ilink/bot/get_qrcode_status"
        timeout = httpx.Timeout(QR_POLL_TIMEOUT_SECONDS + 5, connect=10.0)
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                resp = await client.get(url, params={"qrcode": qrcode})
                resp.raise_for_status()
                data = resp.json()
                if isinstance(data, dict):
                    return data
        except httpx.TimeoutException:
            return {"status": "wait"}
        except httpx.HTTPError as e:
            logger.warning(f"微信二维码状态轮询异常，按 wait 处理: {e}")
            return {"status": "wait"}
        return {"status": "wait"}

    async def _render_qr_image(self, qr_content: str) -> str:
        script_path = Path(__file__).resolve().parents[2] / "scripts" / "render_qr_png.mjs"
        if not script_path.exists():
            raise RuntimeError(f"二维码渲染脚本不存在: {script_path}")

        node_cmd = self._resolve_node_command()

        def _run() -> str:
            completed = subprocess.run(
                [node_cmd, str(script_path), qr_content],
                capture_output=True,
                text=True,
                check=False,
            )
            if completed.returncode != 0:
                raise RuntimeError((completed.stderr or completed.stdout or "二维码渲染失败").strip())
            output = (completed.stdout or "").strip()
            if not output:
                raise RuntimeError("二维码渲染结果为空")
            return output

        return await asyncio.to_thread(_run)

    async def _try_render_qr_image(self, qr_content: str) -> tuple[str | None, str]:
        try:
            return await self._render_qr_image(qr_content), ""
        except Exception as e:
            logger.warning(f"二维码图片渲染失败，改走链接兜底: {e}")
            return None, f"二维码图片渲染失败：{e}"

    @staticmethod
    def _resolve_node_command() -> str:
        candidates = [
            shutil.which("node"),
            shutil.which("nodejs"),
            "/usr/bin/node",
            "/usr/local/bin/node",
            "/opt/homebrew/bin/node",
            "/opt/homebrew/opt/node@22/bin/node",
        ]
        for candidate in candidates:
            if not candidate:
                continue
            path = Path(candidate).expanduser()
            if path.exists() and os.access(path, os.X_OK):
                return str(path)
        raise RuntimeError(
            "当前环境未安装可用的 Node.js 运行时，无法在消息里直接渲染二维码图片。"
        )

    def _persist_account(self, *, account_id: str, token: str, base_url: str, user_id: str) -> None:
        state_root = Path(weixin_config.state_dir).expanduser() / "openclaw-weixin"
        accounts_dir = state_root / "accounts"
        accounts_dir.mkdir(parents=True, exist_ok=True)

        account_file = accounts_dir / f"{account_id}.json"
        existing = self._read_json(account_file, default={})
        payload = {
            **({} if not existing else existing),
            "token": token.strip(),
            "savedAt": datetime.now(timezone.utc).isoformat(),
            "baseUrl": base_url.strip() or DEFAULT_QR_API_BASE_URL,
        }
        if user_id.strip():
            payload["userId"] = user_id.strip()
        safe_write_json(account_file, payload)
        with contextlib.suppress(OSError):
            os.chmod(account_file, 0o600)

        account_ids = self._read_account_index(state_root)
        if account_id not in account_ids:
            account_ids.append(account_id)
        safe_write_json(state_root / "accounts.json", account_ids)

        if user_id.strip():
            self._clear_stale_accounts_for_user(
                state_root=state_root,
                current_account_id=account_id,
                user_id=user_id.strip(),
            )

        self._touch_openclaw_channel_config()

    def _clear_stale_accounts_for_user(
        self,
        *,
        state_root: Path,
        current_account_id: str,
        user_id: str,
    ) -> None:
        account_ids = self._read_account_index(state_root)
        changed = False
        for account_id in list(account_ids):
            if account_id == current_account_id:
                continue
            account_file = state_root / "accounts" / f"{account_id}.json"
            account_data = self._read_json(account_file, default={})
            if str(account_data.get("userId") or "").strip() != user_id:
                continue
            changed = True
            account_ids.remove(account_id)
            for suffix in (".json", ".sync.json", ".context-tokens.json"):
                stale_file = state_root / "accounts" / f"{account_id}{suffix}"
                with contextlib.suppress(OSError):
                    stale_file.unlink()
        if changed:
            safe_write_json(state_root / "accounts.json", account_ids)

    def _touch_openclaw_channel_config(self) -> None:
        try:
            config_path = Path.home() / ".openclaw" / "openclaw.json"
            cfg = self._read_json(config_path, default={})
            if not isinstance(cfg, dict):
                return
            channels = cfg.get("channels")
            if not isinstance(channels, dict):
                channels = {}
                cfg["channels"] = channels
            wx_cfg = channels.get("openclaw-weixin")
            if not isinstance(wx_cfg, dict):
                wx_cfg = {}
                channels["openclaw-weixin"] = wx_cfg
            wx_cfg["channelConfigUpdatedAt"] = datetime.now(timezone.utc).isoformat()
            safe_write_json(config_path, cfg)
        except Exception as e:
            logger.warning(f"更新 openclaw.json 的微信通道时间戳失败: {e}")

    @staticmethod
    def _read_json(path: Path, default):
        try:
            if not path.exists():
                return default
            data = json.loads(path.read_text(encoding="utf-8"))
            return data
        except Exception:
            return default

    def _read_account_index(self, state_root: Path) -> list[str]:
        raw = self._read_json(state_root / "accounts.json", default=[])
        if not isinstance(raw, list):
            return []
        out: list[str] = []
        for item in raw:
            account_id = str(item).strip()
            if account_id and account_id not in out:
                out.append(account_id)
        return out

    async def _push_text(self, chat_id: str, text: str) -> None:
        if self._send_text:
            await self._send_text(chat_id, text)

    async def _push_image(self, chat_id: str, image_base64: str) -> None:
        if self._send_image:
            await self._send_image(chat_id, image_base64)

    @staticmethod
    def _log_task_result(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        try:
            task.result()
        except Exception as e:
            logger.error(f"微信绑定后台任务异常退出: {e}")


binding_service = WeixinBindingService()


def configure_weixin_binding(
    *,
    send_text: SendTextCallback | None = None,
    send_image: SendImageCallback | None = None,
    on_account_bound: AccountBoundCallback | None = None,
) -> None:
    binding_service.configure(
        send_text=send_text,
        send_image=send_image,
        on_account_bound=on_account_bound,
    )


def is_weixin_bind_command(content: str) -> bool:
    normalized = " ".join((content or "").strip().lower().split()).strip("。！!，,；;")
    return normalized in WEIXIN_BIND_COMMANDS


async def maybe_handle_weixin_bind_command(
    *,
    sender_id: str,
    chat_id: str,
    content: str,
    chat_type: str,
) -> dict | None:
    if not is_weixin_bind_command(content):
        return None

    if chat_type != "p2p":
        return {
            "text": "绑定新微信只能在主控私聊里执行，避免二维码泄露到群里。",
            "images": [],
        }

    if not is_primary_sender_id(sender_id):
        return {
            "text": "这个命令只开放给主控私聊使用。",
            "images": [],
        }

    if "weixin" not in channel_config.enabled_channels:
        return {
            "text": (
                "当前实例还没启用微信通道。\n"
                "先把 `.env` 里的 `BOT_CHANNELS` 改成 `feishu,weixin`，"
                "然后重启服务，再执行 `/wx-bind`。"
            ),
            "images": [],
        }

    try:
        session, created = await binding_service.start_or_reuse(chat_id)
    except Exception as e:
        logger.error(f"发起微信绑定失败: {e}")
        return {"text": f"发起微信绑定失败：{e}", "images": []}

    if created:
        text = (
            "新微信接入二维码已生成。\n\n"
            "操作说明：\n"
            "1. 用要接入的新微信扫描下面二维码。\n"
            "2. 在手机里确认授权。\n"
            "3. 如果二维码过期，我会自动刷新并重新发你。\n"
            "4. 成功后我会在这里通知你，新微信随即可以直接给我发消息。"
        )
    else:
        text = (
            "当前已有一个进行中的微信绑定，我把最新二维码再发你一次。\n"
            "如果它过期，我也会自动刷新。"
        )

    images: list[str] = []
    if session.qr_image_base64:
        images.append(session.qr_image_base64)
    else:
        text += (
            "\n\n当前环境暂时无法直接发二维码图片。"
            " 请点击下面链接打开二维码页面，再让新微信扫码：\n"
            f"{session.qr_content}"
        )
        if session.render_warning:
            text += f"\n\n{session.render_warning}"

    return {
        "text": text,
        "images": images,
    }


def normalize_account_id(value: str | None) -> str:
    raw = (value or "").strip().lower()
    if not raw:
        return "default"
    normalized = []
    for char in raw:
        if char.isascii() and (char.isalnum() or char in {"_", "-"}):
            normalized.append(char)
        else:
            normalized.append("-")
    text = "".join(normalized).strip("-")[:64]
    return text or "default"
