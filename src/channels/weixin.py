"""
微信通道（OpenClaw Weixin 连接器复用）
复用 ~/.openclaw/openclaw-weixin/accounts 的登录态，通过长轮询收发文本消息。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import random
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from src.config import weixin_config
from src.memory.raw_messages import store_raw_message
from src.utils.logger import logger

# 消息处理回调类型: async def handler(sender_id, chat_id, content, msg_type, images, videos, chat_type) -> dict
MessageHandler = Callable[[str, str, str, str, list[str], list[str], str], Awaitable[dict]]

DEFAULT_BASE_URL = "https://ilinkai.weixin.qq.com"
DEFAULT_CDN_BASE_URL = "https://novac2c.cdn.weixin.qq.com/c2c"
ILINK_APP_ID = "bot"
MESSAGE_TYPE_USER = 1
MESSAGE_TYPE_BOT = 2
ITEM_TYPE_TEXT = 1
ITEM_TYPE_IMAGE = 2
ITEM_TYPE_VOICE = 3
ITEM_TYPE_FILE = 4
ITEM_TYPE_VIDEO = 5
TYPING_STATUS_TYPING = 1
TYPING_STATUS_CANCEL = 2
TYPING_KEEPALIVE_MS = 5000
CONFIG_CACHE_TTL_MS = 24 * 60 * 60 * 1000
CONFIG_CACHE_INITIAL_RETRY_MS = 2_000
CONFIG_CACHE_MAX_RETRY_MS = 60 * 60 * 1000
MESSAGE_ANALYSIS_CACHE_MAX_ITEMS = 1000
MESSAGE_ANALYSIS_SUMMARY_MAX_CHARS = 500


@dataclass
class WeixinAccount:
    account_id: str
    token: str
    base_url: str
    cdn_base_url: str
    user_id: str
    sync_file: Path
    context_file: Path
    message_cache_file: Path


@dataclass
class WeixinTypingConfig:
    typing_ticket: str
    ever_succeeded: bool
    next_fetch_at_ms: float
    retry_delay_ms: int


class WeixinTypingSession:
    def __init__(self, bot: "WeixinBot", user_id: str, typing_ticket: str):
        self._bot = bot
        self._user_id = user_id
        self._typing_ticket = typing_ticket
        self._task: asyncio.Task | None = None
        self._closed = False

    async def start(self) -> bool:
        sent = await self._bot._send_typing(self._user_id, self._typing_ticket, TYPING_STATUS_TYPING)
        if not sent:
            return False
        self._task = asyncio.create_task(self._keepalive(), name=f"wx-typing-{self._user_id[:16]}")
        return True

    async def stop(self):
        if self._closed:
            return
        self._closed = True
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        await self._bot._send_typing(self._user_id, self._typing_ticket, TYPING_STATUS_CANCEL)

    async def _keepalive(self):
        while True:
            await asyncio.sleep(TYPING_KEEPALIVE_MS / 1000.0)
            await self._bot._send_typing(self._user_id, self._typing_ticket, TYPING_STATUS_TYPING)


class WeixinBot:
    """
    微信机器人（OpenClaw 登录态复用）。

    使用方式:
        bot = WeixinBot()
        bot.on_message(my_handler)
        await bot.start()
    """

    def __init__(self, account_id: str | None = None):
        self._handler: MessageHandler | None = None
        self._client: httpx.AsyncClient | None = None
        self._running = False
        self._account: WeixinAccount | None = None
        self._forced_account_id = (account_id or "").strip()
        self._route_tag: str | None = None
        self._get_updates_buf = ""
        self._context_tokens: dict[str, str] = {}
        self._seen_ids: OrderedDict[str, None] = OrderedDict()
        self._typing_configs: dict[str, WeixinTypingConfig] = {}
        self._message_analysis_cache: OrderedDict[str, dict[str, object]] = OrderedDict()

        self._poll_timeout_ms = max(5000, int(weixin_config.poll_timeout_ms))
        self._api_timeout_ms = max(3000, int(weixin_config.api_timeout_ms))
        self._dedupe_size = max(100, int(weixin_config.dedupe_size))
        self._channel_version = self._load_channel_version()
        self._client_version = self._encode_client_version(self._channel_version)

    @staticmethod
    def discover_account_ids(state_dir: str | Path | None = None) -> list[str]:
        """发现 OpenClaw 微信已登录账号列表。"""
        root = Path(state_dir or weixin_config.state_dir).expanduser()
        index_file = root / "openclaw-weixin" / "accounts.json"
        try:
            if not index_file.exists():
                return []
            data = json.loads(index_file.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                return []
            out: list[str] = []
            for item in data:
                aid = str(item).strip()
                if aid and aid not in out:
                    out.append(aid)
            return out
        except Exception:
            return []

    def on_message(self, handler: MessageHandler):
        """注册消息处理回调"""
        self._handler = handler

    async def start(self):
        """启动微信 Bot（阻塞运行）"""
        account = self._load_account()
        if not account:
            logger.error("微信通道未配置：未找到可用 OpenClaw 微信账号，请先运行 openclaw channels login")
            return

        self._account = account
        self._route_tag = self._load_route_tag(account.account_id)
        self._get_updates_buf = self._load_get_updates_buf(account.sync_file)
        self._context_tokens = self._load_context_tokens(account.context_file)
        self._message_analysis_cache = self._load_message_analysis_cache(account.message_cache_file)

        self._running = True
        self._client = httpx.AsyncClient(verify=True, timeout=None)
        logger.info(
            f"微信通道已启动（账号: {account.account_id}，目标: {account.base_url}，CDN: {account.cdn_base_url}）"
        )

        try:
            while self._running:
                try:
                    resp = await self._get_updates()
                    await self._handle_poll_response(resp)
                except asyncio.CancelledError:
                    break
                except Exception as e:
                    logger.error(f"微信轮询异常: {e}")
                    await asyncio.sleep(2)
        finally:
            await self._close_client()
            logger.info("微信通道已停止")

    async def stop(self):
        """停止微信 Bot"""
        self._running = False
        await self._close_client()

    async def send_text(self, chat_id: str, text: str):
        """发送文本消息"""
        if not self._account:
            logger.warning("微信账号未初始化，无法发送消息")
            return
        if not text:
            return

        to_user_id = self._resolve_to_user_id(chat_id)
        if not to_user_id:
            logger.warning(f"微信发送失败：chat_id 无法解析为用户ID chat_id={chat_id}")
            return

        context_token = self._context_tokens.get(to_user_id, "")
        payload: dict = {
            "msg": {
                "from_user_id": "",
                "to_user_id": to_user_id,
                "client_id": self._generate_client_id(),
                "message_type": MESSAGE_TYPE_BOT,
                "message_state": 2,  # FINISH
                "item_list": [{"type": ITEM_TYPE_TEXT, "text_item": {"text": text}}],
            },
            "base_info": {"channel_version": self._channel_version},
        }
        if context_token:
            payload["msg"]["context_token"] = context_token

        try:
            await self._post_json("ilink/bot/sendmessage", payload, timeout_ms=self._api_timeout_ms)
            store_raw_message(
                channel="weixin",
                direction="outgoing",
                platform_msg_id="",
                msg_type="text",
                chat_type="p2p",
                created_at=None,
                content=text,
                raw_content=text,
                platform_sender_id=str(self._account.user_id or "").strip(),
                platform_chat_id=to_user_id,
                logical_sender_id=f"wxbot_{self._account.account_id}",
                logical_chat_id=chat_id,
                media={"images": 0, "videos": 0, "files": 0},
                raw_payload=payload,
            )
        except Exception as e:
            logger.error(f"微信发送失败: {e}")

    async def send_image(self, chat_id: str, image_base64: str):
        """发送图片消息（CDN 上传 + AES-128-ECB 封装）。"""
        if not self._account:
            logger.warning("微信账号未初始化，无法发送图片")
            return

        to_user_id = self._resolve_to_user_id(chat_id)
        if not to_user_id:
            logger.warning(f"微信发图失败：chat_id 无法解析为用户ID chat_id={chat_id}")
            return

        try:
            image_bytes = self._decode_image_base64(image_base64)
            uploaded = await self._upload_image_bytes(image_bytes, to_user_id)

            payload: dict = {
                "msg": {
                    "from_user_id": "",
                    "to_user_id": to_user_id,
                    "client_id": self._generate_client_id(),
                    "message_type": MESSAGE_TYPE_BOT,
                    "message_state": 2,
                    "item_list": [
                        {
                            "type": ITEM_TYPE_IMAGE,
                            "image_item": {
                                "media": {
                                    "encrypt_query_param": uploaded["download_param"],
                                    "aes_key": base64.b64encode(uploaded["aes_key"]).decode("utf-8"),
                                    "encrypt_type": 1,
                                },
                                "mid_size": uploaded["cipher_size"],
                            },
                        }
                    ],
                },
                "base_info": {"channel_version": self._channel_version},
            }

            context_token = self._context_tokens.get(to_user_id, "")
            if context_token:
                payload["msg"]["context_token"] = context_token

            await self._post_json("ilink/bot/sendmessage", payload, timeout_ms=self._api_timeout_ms)
            store_raw_message(
                channel="weixin",
                direction="outgoing",
                platform_msg_id="",
                msg_type="image",
                chat_type="p2p",
                created_at=None,
                content="[图片]",
                raw_content="",
                platform_sender_id=str(self._account.user_id or "").strip(),
                platform_chat_id=to_user_id,
                logical_sender_id=f"wxbot_{self._account.account_id}",
                logical_chat_id=chat_id,
                media={"images": 1, "videos": 0, "files": 0},
                raw_payload=payload,
            )
        except Exception as e:
            logger.error(f"微信发图失败: {e}")
            await self.send_text(chat_id, "（图片生成好了，但微信发图失败了，我先用文字回复你）")

    async def send_card(self, chat_id: str, title: str, content: str, color: str = "blue"):
        """发送卡片（降级为文本）"""
        _ = color
        card_text = f"【{title}】\n\n{content}".strip()
        await self.send_text(chat_id, card_text)

    async def _get_updates(self) -> dict:
        payload = {
            "get_updates_buf": self._get_updates_buf,
            "base_info": {"channel_version": self._channel_version},
        }
        try:
            return await self._post_json(
                "ilink/bot/getupdates",
                payload,
                timeout_ms=self._poll_timeout_ms,
            )
        except httpx.ReadTimeout:
            # 长轮询超时是正常情况
            return {
                "ret": 0,
                "msgs": [],
                "get_updates_buf": self._get_updates_buf,
            }

    async def _handle_poll_response(self, resp: dict):
        ret = resp.get("ret", 0)
        errcode = resp.get("errcode", 0)
        if ret not in (0, None) or errcode not in (0, None):
            errmsg = resp.get("errmsg", "")
            logger.warning(f"微信 getupdates 返回错误: ret={ret}, errcode={errcode}, errmsg={errmsg}")
            await asyncio.sleep(2)
            return

        next_buf = resp.get("get_updates_buf")
        if isinstance(next_buf, str) and next_buf:
            self._get_updates_buf = next_buf
            self._save_get_updates_buf()

        next_timeout = resp.get("longpolling_timeout_ms")
        if isinstance(next_timeout, int) and next_timeout > 0:
            self._poll_timeout_ms = max(5000, next_timeout)

        for msg in resp.get("msgs") or []:
            await self._handle_incoming_message(msg)

    async def _handle_incoming_message(self, msg: dict):
        msg_key = self._message_key(msg)
        if msg_key in self._seen_ids:
            return
        self._seen_ids[msg_key] = None
        while len(self._seen_ids) > self._dedupe_size:
            self._seen_ids.popitem(last=False)

        message_type = int(msg.get("message_type") or 0)
        if message_type == MESSAGE_TYPE_BOT:
            return

        sender_id = str(msg.get("from_user_id") or "").strip()
        if not sender_id:
            return

        context_token = str(msg.get("context_token") or "").strip()
        if context_token:
            self._context_tokens[sender_id] = context_token
            self._save_context_tokens()

        item_list = msg.get("item_list") or []
        images = await self._extract_images(item_list)
        has_image_item = self._has_item_type(item_list, ITEM_TYPE_IMAGE)
        raw_content = self._extract_text(item_list, sender_id=sender_id)
        content = raw_content
        image_item_count = sum(
            1 for item in item_list
            if isinstance(item, dict) and int(item.get("type") or 0) == ITEM_TYPE_IMAGE
        )
        video_item_count = sum(
            1 for item in item_list
            if isinstance(item, dict) and int(item.get("type") or 0) == ITEM_TYPE_VIDEO
        )
        file_item_count = sum(
            1 for item in item_list
            if isinstance(item, dict) and int(item.get("type") or 0) == ITEM_TYPE_FILE
        )
        voice_item_count = sum(
            1 for item in item_list
            if isinstance(item, dict) and int(item.get("type") or 0) == ITEM_TYPE_VOICE
        )
        has_media_context = (
            bool(images)
            or has_image_item
            or self._has_item_type(item_list, ITEM_TYPE_VIDEO)
            or self._has_item_type(item_list, ITEM_TYPE_FILE)
            or self._has_item_type(item_list, ITEM_TYPE_VOICE)
        )
        if not content:
            if images:
                content = "请帮我分析这张图片"
            elif has_image_item:
                content = "我发了一张图片，但系统这次没能把图片取下来，你先告诉我想看什么，或者再发一次试试"
            elif self._has_item_type(item_list, ITEM_TYPE_VIDEO):
                content = "请帮我分析这个视频"
            elif self._has_item_type(item_list, ITEM_TYPE_FILE):
                content = "我发了个文件，帮我看看重点"
            elif self._has_item_type(item_list, ITEM_TYPE_VOICE):
                content = "我发了段语音，帮我总结一下"
            else:
                content = "收到一条微信消息"

        extra = f" + {len(images)} 张图片" if images else ""
        logger.info(f"收到微信消息 {sender_id[:18]}...: {content[:50]}{extra}")

        logical_sender_id = self._compose_sender_id(sender_id)
        logical_chat_id = self._compose_chat_id(sender_id)
        msg_type_names: list[str] = []
        if raw_content:
            msg_type_names.append("text")
        if image_item_count:
            msg_type_names.append("image")
        if video_item_count:
            msg_type_names.append("video")
        if file_item_count:
            msg_type_names.append("file")
        if voice_item_count:
            msg_type_names.append("voice")
        if not msg_type_names:
            derived_msg_type = "unknown"
        elif len(msg_type_names) == 1:
            derived_msg_type = msg_type_names[0]
        else:
            derived_msg_type = "mixed"

        store_raw_message(
            channel="weixin",
            platform_msg_id=str(msg.get("message_id") or msg_key),
            msg_type=derived_msg_type,
            chat_type="p2p",
            created_at=msg.get("create_time_ms") or msg.get("create_time"),
            content=content,
            raw_content=raw_content,
            platform_sender_id=sender_id,
            platform_chat_id=sender_id,
            logical_sender_id=logical_sender_id,
            logical_chat_id=logical_chat_id,
            media={
                "images": image_item_count,
                "videos": video_item_count,
                "files": file_item_count,
                "voices": voice_item_count,
            },
            raw_payload=msg,
        )

        if not self._handler:
            return

        typing_session = await self._start_typing_session(sender_id, context_token)
        try:
            result = await self._handler(
                logical_sender_id,
                logical_chat_id,
                content,
                "image" if images else "text",
                images,
                [],
                "p2p",
            )

            if isinstance(result, dict):
                reply_text = result.get("text", "")
                reply_images = result.get("images", [])
                if reply_text:
                    await self.send_text(logical_chat_id, reply_text)
                if reply_images:
                    for img_b64 in reply_images:
                        await self.send_image(logical_chat_id, img_b64)
            elif isinstance(result, str) and result:
                await self.send_text(logical_chat_id, result)
            self._cache_message_analysis(sender_id, msg, result, has_media_context)
        finally:
            if typing_session:
                await typing_session.stop()

    def _load_account(self) -> WeixinAccount | None:
        state_dir = Path(weixin_config.state_dir).expanduser()
        weixin_dir = state_dir / "openclaw-weixin"
        accounts_dir = weixin_dir / "accounts"

        account_id = self._forced_account_id or weixin_config.account_id
        if not account_id:
            account_ids = self.discover_account_ids(state_dir)
            if isinstance(account_ids, list):
                account_id = str(account_ids[0]).strip() if account_ids else ""

        if not account_id:
            return None

        account_file = accounts_dir / f"{account_id}.json"
        account_data = self._read_json(account_file, default={})
        token = str(account_data.get("token") or "").strip()
        if not token:
            logger.error(f"微信账号 {account_id} 缺少 token，请重新执行 openclaw channels login")
            return None

        base_url = (
            weixin_config.base_url
            or str(account_data.get("baseUrl") or "").strip()
            or DEFAULT_BASE_URL
        )
        cdn_base_url = self._load_cdn_base_url(account_id, account_data)
        user_id = str(account_data.get("userId") or "").strip()

        return WeixinAccount(
            account_id=account_id,
            token=token,
            base_url=base_url.rstrip("/"),
            cdn_base_url=cdn_base_url.rstrip("/"),
            user_id=user_id,
            sync_file=accounts_dir / f"{account_id}.sync.json",
            context_file=accounts_dir / f"{account_id}.context-tokens.json",
            message_cache_file=accounts_dir / f"{account_id}.message-analysis.json",
        )

    def _load_cdn_base_url(self, account_id: str, account_data: dict | None = None) -> str:
        raw = ""
        if isinstance(account_data, dict):
            raw = str(account_data.get("cdnBaseUrl") or "").strip()
            if raw:
                return raw

        state_dir = Path(weixin_config.state_dir).expanduser()
        config_file = state_dir / "openclaw.json"
        data = self._read_json(config_file, default={})
        channels = data.get("channels") if isinstance(data, dict) else None
        if isinstance(channels, dict):
            wx = channels.get("openclaw-weixin")
            if isinstance(wx, dict):
                accounts = wx.get("accounts")
                if isinstance(accounts, dict):
                    account_cfg = accounts.get(account_id)
                    if isinstance(account_cfg, dict):
                        raw = str(account_cfg.get("cdnBaseUrl") or "").strip()
                        if raw:
                            return raw
                raw = str(wx.get("cdnBaseUrl") or "").strip()
                if raw:
                    return raw
        return DEFAULT_CDN_BASE_URL

    def _load_route_tag(self, account_id: str) -> str | None:
        state_dir = Path(weixin_config.state_dir).expanduser()
        config_file = state_dir / "openclaw.json"
        data = self._read_json(config_file, default={})
        channels = data.get("channels") if isinstance(data, dict) else None
        if not isinstance(channels, dict):
            return None
        wx = channels.get("openclaw-weixin")
        if not isinstance(wx, dict):
            return None

        accounts = wx.get("accounts")
        if isinstance(accounts, dict):
            account_cfg = accounts.get(account_id)
            if isinstance(account_cfg, dict):
                route = account_cfg.get("routeTag")
                if route is not None:
                    return str(route)

        route = wx.get("routeTag")
        return str(route) if route is not None else None

    def _load_get_updates_buf(self, sync_file: Path) -> str:
        data = self._read_json(sync_file, default={})
        buf = data.get("get_updates_buf") if isinstance(data, dict) else ""
        return str(buf or "")

    def _save_get_updates_buf(self):
        if not self._account:
            return
        payload = {"get_updates_buf": self._get_updates_buf}
        self._write_json(self._account.sync_file, payload)

    def _load_context_tokens(self, context_file: Path) -> dict[str, str]:
        data = self._read_json(context_file, default={})
        if not isinstance(data, dict):
            return {}
        out: dict[str, str] = {}
        for k, v in data.items():
            if isinstance(k, str) and isinstance(v, str) and k and v:
                out[k] = v
        return out

    def _save_context_tokens(self):
        if not self._account:
            return
        self._write_json(self._account.context_file, self._context_tokens)

    def _load_message_analysis_cache(self, cache_file: Path) -> OrderedDict[str, dict[str, object]]:
        data = self._read_json(cache_file, default={})
        out: OrderedDict[str, dict[str, object]] = OrderedDict()
        if not isinstance(data, dict):
            return out

        items = sorted(
            data.items(),
            key=lambda kv: self._safe_timestamp_sort_key(kv[1]),
        )
        for key, value in items:
            if not isinstance(key, str) or not isinstance(value, dict):
                continue
            summary = value.get("summary")
            if not isinstance(summary, str) or not summary.strip():
                continue
            updated_at_ms = value.get("updated_at_ms", 0)
            try:
                updated_at_ms = int(updated_at_ms)
            except Exception:
                updated_at_ms = 0
            out[key] = {
                "summary": summary.strip(),
                "updated_at_ms": updated_at_ms,
            }
        while len(out) > MESSAGE_ANALYSIS_CACHE_MAX_ITEMS:
            out.popitem(last=False)
        return out

    @staticmethod
    def _safe_timestamp_sort_key(value: object) -> float:
        if not isinstance(value, dict):
            return 0.0
        try:
            return float(value.get("updated_at_ms", 0) or 0)
        except Exception:
            return 0.0

    def _save_message_analysis_cache(self):
        if not self._account:
            return
        self._write_json(self._account.message_cache_file, dict(self._message_analysis_cache))

    def _cache_message_analysis(
        self,
        sender_id: str,
        msg: dict,
        result: dict | str | None,
        has_media_context: bool,
    ):
        if not has_media_context or not sender_id:
            return

        summary = self._extract_result_summary(result)
        if not summary:
            return

        ref_ids = self._collect_message_ref_ids(msg)
        if not ref_ids:
            return

        record = {
            "summary": self._truncate_text(summary, MESSAGE_ANALYSIS_SUMMARY_MAX_CHARS),
            "updated_at_ms": int(time.time() * 1000),
        }
        for ref_id in ref_ids:
            cache_key = self._make_message_analysis_key(sender_id, ref_id)
            if cache_key in self._message_analysis_cache:
                self._message_analysis_cache.pop(cache_key)
            self._message_analysis_cache[cache_key] = dict(record)

        while len(self._message_analysis_cache) > MESSAGE_ANALYSIS_CACHE_MAX_ITEMS:
            self._message_analysis_cache.popitem(last=False)
        self._save_message_analysis_cache()

    @staticmethod
    def _extract_result_summary(result: dict | str | None) -> str:
        if isinstance(result, str):
            return result.strip()
        if isinstance(result, dict):
            text = result.get("text", "")
            if isinstance(text, str):
                return text.strip()
        return ""

    @staticmethod
    def _collect_message_ref_ids(msg: dict) -> list[str]:
        out: list[str] = []
        message_id = str(msg.get("message_id") or "").strip()
        if message_id:
            out.append(message_id)
        for item in msg.get("item_list") or []:
            if not isinstance(item, dict):
                continue
            item_msg_id = str(item.get("msg_id") or "").strip()
            if item_msg_id and item_msg_id not in out:
                out.append(item_msg_id)
        return out

    @staticmethod
    def _make_message_analysis_key(sender_id: str, ref_id: str) -> str:
        return f"{sender_id}|{ref_id}"

    def _lookup_cached_message_summary(self, sender_id: str, ref_id: str) -> str:
        if not sender_id or not ref_id:
            return ""
        record = self._message_analysis_cache.get(self._make_message_analysis_key(sender_id, ref_id))
        if not isinstance(record, dict):
            return ""
        summary = record.get("summary")
        return summary.strip() if isinstance(summary, str) else ""

    async def _extract_images(self, item_list: list[dict]) -> list[str]:
        images: list[str] = []
        for item in item_list:
            if int(item.get("type") or 0) != ITEM_TYPE_IMAGE:
                continue
            image_data = await self._download_image_data_uri(item)
            if image_data:
                images.append(image_data)
        return images

    async def _download_image_data_uri(self, item: dict) -> str | None:
        if not self._client or not self._account:
            return None

        image_item = item.get("image_item") or {}
        media = image_item.get("media") or {}
        encrypted_query_param = str(media.get("encrypt_query_param") or "").strip()
        full_url = str(media.get("full_url") or "").strip()
        raw_aes_hex = str(image_item.get("aeskey") or "").strip()
        media_aes = str(media.get("aes_key") or "").strip()

        if not encrypted_query_param and not full_url:
            return None

        try:
            image_url = full_url or self._build_cdn_download_url(
                encrypted_query_param,
                self._account.cdn_base_url,
            )
            response = await self._client.get(
                image_url,
                timeout=max(5.0, self._api_timeout_ms / 1000.0),
            )
            response.raise_for_status()
            image_bytes = response.content

            if raw_aes_hex:
                image_bytes = self._decrypt_aes_ecb_pkcs7(image_bytes, bytes.fromhex(raw_aes_hex))
            elif media_aes:
                image_bytes = self._decrypt_aes_ecb_pkcs7(
                    image_bytes,
                    self._parse_media_aes_key(media_aes),
                )

            mime = self._detect_image_mime(image_bytes)
            b64 = base64.b64encode(image_bytes).decode("utf-8")
            return f"data:{mime};base64,{b64}"
        except Exception as e:
            logger.warning(f"微信图片下载/解密失败: {e}")
            return None

    async def _upload_image_bytes(self, image_bytes: bytes, to_user_id: str) -> dict[str, object]:
        if not self._client or not self._account:
            raise RuntimeError("微信客户端未初始化")

        aes_key = uuid.uuid4().bytes
        file_key = uuid.uuid4().hex
        raw_size = len(image_bytes)
        cipher_size = self._aes_ecb_padded_size(raw_size)
        raw_md5 = hashlib.md5(image_bytes).hexdigest()

        upload_meta = await self._post_json(
            "ilink/bot/getuploadurl",
            {
                "filekey": file_key,
                "media_type": 1,
                "to_user_id": to_user_id,
                "rawsize": raw_size,
                "rawfilemd5": raw_md5,
                "filesize": cipher_size,
                "no_need_thumb": True,
                "aeskey": aes_key.hex(),
                "base_info": {"channel_version": self._channel_version},
            },
            timeout_ms=self._api_timeout_ms,
        )

        upload_full_url = str(upload_meta.get("upload_full_url") or "").strip()
        upload_param = str(upload_meta.get("upload_param") or "").strip()
        if not upload_full_url and not upload_param:
            raise RuntimeError(f"微信上传缺少 upload URL: {upload_meta}")

        upload_url = upload_full_url or self._build_cdn_upload_url(
            upload_param,
            file_key,
            self._account.cdn_base_url,
        )
        cipher_bytes = self._encrypt_aes_ecb_pkcs7(image_bytes, aes_key)

        response = await self._client.post(
            upload_url,
            content=cipher_bytes,
            headers={"Content-Type": "application/octet-stream"},
            timeout=max(10.0, self._api_timeout_ms / 1000.0),
        )
        if response.status_code != 200:
            err_text = response.headers.get("x-error-message") or response.text
            raise RuntimeError(f"微信 CDN 上传失败: {response.status_code} {err_text}")

        download_param = response.headers.get("x-encrypted-param") or ""
        if not download_param:
            raise RuntimeError("微信 CDN 上传成功但缺少 x-encrypted-param")

        return {
            "aes_key": aes_key,
            "cipher_size": cipher_size,
            "download_param": download_param,
        }

    async def _post_json(self, endpoint: str, payload: dict, timeout_ms: int) -> dict:
        if not self._client or not self._account:
            raise RuntimeError("微信客户端未初始化")

        body = json.dumps(payload, ensure_ascii=False)
        headers = self._build_headers(body)
        url = f"{self._account.base_url}/{endpoint.lstrip('/')}"

        response = await self._client.post(
            url,
            content=body.encode("utf-8"),
            headers=headers,
            timeout=max(1.0, timeout_ms / 1000.0),
        )
        response.raise_for_status()

        try:
            return response.json()
        except Exception as e:
            raise RuntimeError(f"微信接口返回非 JSON: {e}") from e

    async def _start_typing_session(
        self,
        user_id: str,
        context_token: str | None = None,
    ) -> WeixinTypingSession | None:
        typing_ticket = await self._get_typing_ticket(user_id, context_token)
        if not typing_ticket:
            return None

        session = WeixinTypingSession(self, user_id, typing_ticket)
        started = await session.start()
        return session if started else None

    async def _get_typing_ticket(self, user_id: str, context_token: str | None = None) -> str:
        if not user_id:
            return ""

        now_ms = time.time() * 1000
        entry = self._typing_configs.get(user_id)
        should_fetch = entry is None or now_ms >= entry.next_fetch_at_ms

        if should_fetch:
            fetch_ok = False
            payload = {
                "ilink_user_id": user_id,
                "base_info": {"channel_version": self._channel_version},
            }
            token = (context_token or self._context_tokens.get(user_id) or "").strip()
            if token:
                payload["context_token"] = token

            try:
                resp = await self._post_json(
                    "ilink/bot/getconfig",
                    payload,
                    timeout_ms=min(self._api_timeout_ms, 10_000),
                )
                ret = resp.get("ret", 0)
                errcode = resp.get("errcode", 0)
                if ret in (0, None) and errcode in (0, None):
                    self._typing_configs[user_id] = WeixinTypingConfig(
                        typing_ticket=str(resp.get("typing_ticket") or "").strip(),
                        ever_succeeded=True,
                        next_fetch_at_ms=now_ms + random.random() * CONFIG_CACHE_TTL_MS,
                        retry_delay_ms=CONFIG_CACHE_INITIAL_RETRY_MS,
                    )
                    fetch_ok = True
                else:
                    logger.warning(
                        "微信 getconfig 返回错误 "
                        f"user={user_id[:18]}... ret={ret} errcode={errcode} errmsg={resp.get('errmsg', '')}"
                    )
            except Exception as e:
                logger.warning(f"微信 getconfig 失败 user={user_id[:18]}...: {e}")

            if not fetch_ok:
                prev_delay = entry.retry_delay_ms if entry else CONFIG_CACHE_INITIAL_RETRY_MS
                next_delay = min(prev_delay * 2, CONFIG_CACHE_MAX_RETRY_MS)
                if entry:
                    entry.next_fetch_at_ms = now_ms + next_delay
                    entry.retry_delay_ms = next_delay
                else:
                    self._typing_configs[user_id] = WeixinTypingConfig(
                        typing_ticket="",
                        ever_succeeded=False,
                        next_fetch_at_ms=now_ms + CONFIG_CACHE_INITIAL_RETRY_MS,
                        retry_delay_ms=CONFIG_CACHE_INITIAL_RETRY_MS,
                    )

        return self._typing_configs.get(user_id, WeixinTypingConfig("", False, 0, 0)).typing_ticket

    async def _send_typing(self, user_id: str, typing_ticket: str, status: int) -> bool:
        if not user_id or not typing_ticket:
            return False

        try:
            resp = await self._post_json(
                "ilink/bot/sendtyping",
                {
                    "ilink_user_id": user_id,
                    "typing_ticket": typing_ticket,
                    "status": status,
                    "base_info": {"channel_version": self._channel_version},
                },
                timeout_ms=min(self._api_timeout_ms, 10_000),
            )
            ret = resp.get("ret", 0)
            errcode = resp.get("errcode", 0)
            if ret not in (0, None) or errcode not in (0, None):
                action = "发送" if status == TYPING_STATUS_TYPING else "取消"
                logger.warning(
                    f"微信{action}输入态返回错误 user={user_id[:18]}... "
                    f"ret={ret} errcode={errcode} errmsg={resp.get('errmsg', '')}"
                )
                return False
            return True
        except Exception as e:
            action = "发送" if status == TYPING_STATUS_TYPING else "取消"
            logger.warning(f"微信{action}输入态失败 user={user_id[:18]}...: {e}")
            return False

    def _build_headers(self, body: str) -> dict[str, str]:
        if not self._account:
            return {}

        headers = {
            "Content-Type": "application/json",
            "AuthorizationType": "ilink_bot_token",
            "Authorization": f"Bearer {self._account.token}",
            "Content-Length": str(len(body.encode("utf-8"))),
            "X-WECHAT-UIN": self._random_wechat_uin(),
            "iLink-App-Id": ILINK_APP_ID,
            "iLink-App-ClientVersion": str(self._client_version),
        }
        if self._route_tag:
            headers["SKRouteTag"] = self._route_tag
        return headers

    def _extract_text(self, item_list: list[dict], sender_id: str = "", depth: int = 0) -> str:
        if depth > 3:
            return ""

        for item in item_list:
            item_type = int(item.get("type") or 0)
            ref_summary = self._extract_ref_summary(item.get("ref_msg"), sender_id, depth + 1)

            if item_type == ITEM_TYPE_TEXT:
                text = item.get("text_item", {}).get("text")
                if isinstance(text, str) and text.strip():
                    body = text.strip()
                    if ref_summary:
                        return f"[引用: {ref_summary}]\n{body}"
                    return body

            if item_type == ITEM_TYPE_VOICE:
                voice_text = item.get("voice_item", {}).get("text")
                if isinstance(voice_text, str) and voice_text.strip():
                    body = voice_text.strip()
                    if ref_summary:
                        return f"[引用: {ref_summary}]\n{body}"
                    return body

            if ref_summary:
                return f"[引用: {ref_summary}]"

        return ""

    def _extract_ref_summary(self, ref_msg: dict | None, sender_id: str, depth: int) -> str:
        if depth > 3 or not isinstance(ref_msg, dict):
            return ""

        parts: list[str] = []

        title = ref_msg.get("title")
        if isinstance(title, str) and title.strip():
            parts.append(self._truncate_text(title.strip()))

        ref_item = ref_msg.get("message_item")
        if isinstance(ref_item, dict):
            cached_summary = self._lookup_cached_message_summary(
                sender_id,
                str(ref_item.get("msg_id") or "").strip(),
            )
            ref_body = self._extract_text([ref_item], sender_id, depth)
            if ref_body:
                parts.append(self._truncate_text(ref_body))
            else:
                media_desc = self._describe_message_item(ref_item)
                if media_desc:
                    parts.append(media_desc)
            if cached_summary:
                parts.append(f"上次解析: {self._truncate_text(cached_summary, 220)}")

        deduped: list[str] = []
        seen: set[str] = set()
        for part in parts:
            if part and part not in seen:
                deduped.append(part)
                seen.add(part)

        return " | ".join(deduped)

    @staticmethod
    def _describe_message_item(item: dict) -> str:
        item_type = int(item.get("type") or 0)
        if item_type == ITEM_TYPE_IMAGE:
            return "图片"
        if item_type == ITEM_TYPE_VIDEO:
            return "视频"
        if item_type == ITEM_TYPE_VOICE:
            return "语音"
        if item_type == ITEM_TYPE_FILE:
            file_name = item.get("file_item", {}).get("file_name")
            if isinstance(file_name, str) and file_name.strip():
                return f"文件: {file_name.strip()}"
            return "文件"
        return ""

    @staticmethod
    def _truncate_text(text: str, limit: int = 120) -> str:
        normalized = " ".join(str(text).split())
        if len(normalized) <= limit:
            return normalized
        return f"{normalized[:limit]}..."

    @staticmethod
    def _has_item_type(item_list: list[dict], item_type: int) -> bool:
        for item in item_list:
            if int(item.get("type") or 0) == item_type:
                return True
        return False

    @staticmethod
    def _message_key(msg: dict) -> str:
        message_id = msg.get("message_id")
        if message_id is not None:
            return f"id:{message_id}"
        seq = msg.get("seq")
        if seq is not None:
            return f"seq:{seq}"
        from_user_id = msg.get("from_user_id") or ""
        ts = msg.get("create_time_ms") or ""
        return f"fallback:{from_user_id}:{ts}:{uuid.uuid4().hex[:8]}"

    def _compose_chat_id(self, user_id: str) -> str:
        if not self._account:
            return user_id
        return f"wx:{self._account.account_id}:{user_id}"

    def _compose_sender_id(self, user_id: str) -> str:
        """
        多微信账号隔离 sender_id，避免不同账号下同一 user_id 共用记忆/限流桶。
        采用文件路径安全字符，兼容 memory/users/{sender_id}/ 目录。
        """
        if not self._account:
            return user_id
        return f"wxu_{self._account.account_id}__{user_id}"

    def _resolve_to_user_id(self, chat_id: str) -> str:
        if not chat_id:
            return ""
        if chat_id.startswith("wx:"):
            parts = chat_id.split(":", 2)
            if len(parts) != 3:
                return ""
            account_id, user_id = parts[1], parts[2]
            if not self._account:
                return ""
            if account_id != self._account.account_id:
                logger.warning(
                    f"微信账号不匹配，目标账号={account_id}，当前账号={self._account.account_id}"
                )
                return ""
            return user_id.strip()
        return chat_id.strip()

    @staticmethod
    def _decode_image_base64(image_base64: str) -> bytes:
        data = (image_base64 or "").strip()
        if not data:
            raise ValueError("图片 base64 为空")
        if data.startswith("data:"):
            _, _, data = data.partition(",")
        return base64.b64decode(data)

    @staticmethod
    def _detect_image_mime(data: bytes) -> str:
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if data.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
            return "image/gif"
        if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            return "image/webp"
        if data.startswith(b"BM"):
            return "image/bmp"
        return "image/png"

    @staticmethod
    def _build_cdn_download_url(encrypted_query_param: str, cdn_base_url: str) -> str:
        return (
            f"{cdn_base_url.rstrip('/')}/download"
            f"?encrypted_query_param={quote(encrypted_query_param, safe='')}"
        )

    @staticmethod
    def _build_cdn_upload_url(upload_param: str, file_key: str, cdn_base_url: str) -> str:
        return (
            f"{cdn_base_url.rstrip('/')}/upload"
            f"?encrypted_query_param={quote(upload_param, safe='')}"
            f"&filekey={quote(file_key, safe='')}"
        )

    @staticmethod
    def _parse_media_aes_key(aes_key_base64: str) -> bytes:
        decoded = base64.b64decode(aes_key_base64)
        if len(decoded) == 16:
            return decoded
        if len(decoded) == 32:
            try:
                text = decoded.decode("ascii")
            except Exception as e:
                raise ValueError("微信 media.aes_key 解析失败") from e
            if len(text) == 32 and all(ch in "0123456789abcdefABCDEF" for ch in text):
                return bytes.fromhex(text)
        raise ValueError("微信 media.aes_key 不是 16 字节原始 key，也不是 32 位 hex 字符串")

    @staticmethod
    def _encrypt_aes_ecb_pkcs7(data: bytes, key: bytes) -> bytes:
        padder = padding.PKCS7(128).padder()
        padded = padder.update(data) + padder.finalize()
        cipher = Cipher(algorithms.AES(key), modes.ECB())
        encryptor = cipher.encryptor()
        return encryptor.update(padded) + encryptor.finalize()

    @staticmethod
    def _decrypt_aes_ecb_pkcs7(data: bytes, key: bytes) -> bytes:
        cipher = Cipher(algorithms.AES(key), modes.ECB())
        decryptor = cipher.decryptor()
        padded = decryptor.update(data) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        return unpadder.update(padded) + unpadder.finalize()

    @staticmethod
    def _aes_ecb_padded_size(size: int) -> int:
        return ((size // 16) + 1) * 16

    @staticmethod
    def _read_json(path: Path, default):
        try:
            if not path.exists():
                return default
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default

    @staticmethod
    def _write_json(path: Path, data: dict):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            path.chmod(0o600)
        except Exception as e:
            logger.warning(f"写入微信状态文件失败 {path}: {e}")

    @staticmethod
    def _generate_client_id() -> str:
        return f"wx-{uuid.uuid4().hex[:24]}"

    @staticmethod
    def _random_wechat_uin() -> str:
        value = random.randint(0, 2**32 - 1)
        return base64.b64encode(str(value).encode("utf-8")).decode("utf-8")

    @staticmethod
    def _encode_client_version(version: str) -> int:
        # 规则：0x00MMNNPP（major/minor/patch 各 8 bit）
        parts = version.split(".")
        major = int(parts[0]) if len(parts) > 0 and parts[0].isdigit() else 0
        minor = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        patch = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        return ((major & 0xFF) << 16) | ((minor & 0xFF) << 8) | (patch & 0xFF)

    @staticmethod
    def _load_channel_version() -> str:
        pkg = Path.home() / ".openclaw" / "extensions" / "openclaw-weixin" / "package.json"
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
            version = str(data.get("version") or "").strip()
            if version:
                return version
        except Exception:
            pass
        return "0.0.0"

    async def _close_client(self):
        if self._client:
            try:
                await self._client.aclose()
            finally:
                self._client = None
