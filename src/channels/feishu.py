"""
飞书通道
基于 lark-oapi SDK，使用 WebSocket 长连接接收消息（无需公网 IP）。
支持文本消息和图片消息的收发。
"""

import asyncio
import base64
import json
import threading
from collections import OrderedDict
from typing import Callable, Awaitable

from src.config import feishu_config
from src.memory.raw_messages import store_raw_message
from src.utils.logger import logger

try:
    import lark_oapi as lark
    from lark_oapi.api.im.v1 import (
        CreateMessageRequest,
        CreateMessageRequestBody,
        CreateImageRequest,
        CreateImageRequestBody,
        GetMessageResourceRequest,
        P2ImMessageReceiveV1,
    )
    FEISHU_AVAILABLE = True
except ImportError:
    FEISHU_AVAILABLE = False
    lark = None

# 消息处理回调类型: async def handler(sender_id, chat_id, content, msg_type, images, videos, chat_type) -> dict
# 返回 {"text": str, "images": list[str]}
MessageHandler = Callable[[str, str, str, str, list[str], list[str], str], Awaitable[dict]]


class FeishuBot:
    """
    飞书机器人：WebSocket 长连接模式。
    
    使用方式:
        bot = FeishuBot()
        bot.on_message(my_handler)  # 注册消息处理器
        await bot.start()           # 启动（阻塞）
    """
    
    def __init__(self):
        self._client = None
        self._ws_client = None
        self._ws_thread: threading.Thread | None = None
        self._handler: MessageHandler | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._running = False
        # 消息去重缓存
        self._seen_ids: OrderedDict[str, None] = OrderedDict()
    
    def on_message(self, handler: MessageHandler):
        """注册消息处理回调"""
        self._handler = handler

    @staticmethod
    def _infer_chat_type(chat_id: str) -> str:
        if chat_id.startswith("ou_"):
            return "p2p"
        if chat_id.startswith("oc_"):
            return "group"
        return "unknown"
    
    async def start(self):
        """启动飞书 Bot（阻塞运行）"""
        if not FEISHU_AVAILABLE:
            logger.error("飞书 SDK 未安装，请执行: pip install lark-oapi")
            return
        
        if not feishu_config.app_id or not feishu_config.app_secret:
            logger.error("飞书 APP_ID 或 APP_SECRET 未配置")
            return
        
        self._running = True
        self._loop = asyncio.get_running_loop()
        
        # 创建 Lark Client（用于发消息）
        self._client = lark.Client.builder() \
            .app_id(feishu_config.app_id) \
            .app_secret(feishu_config.app_secret) \
            .log_level(lark.LogLevel.INFO) \
            .build()
        
        # 创建事件处理器（监听消息接收事件）
        event_handler = lark.EventDispatcherHandler.builder("", "") \
            .register_p2_im_message_receive_v1(self._on_message_sync) \
            .build()
        
        # 创建 WebSocket 长连接客户端
        self._ws_client = lark.ws.Client(
            feishu_config.app_id,
            feishu_config.app_secret,
            event_handler=event_handler,
            log_level=lark.LogLevel.INFO,
        )
        
        # 在独立线程启动 WebSocket
        def run_ws():
            try:
                self._ws_client.start()
            except Exception as e:
                logger.error(f"飞书 WebSocket 异常: {e}")
        
        self._ws_thread = threading.Thread(target=run_ws, daemon=True)
        self._ws_thread.start()
        
        logger.info("飞书 Bot 已启动 (WebSocket 长连接，无需公网 IP)")
        
        # 保持运行
        while self._running:
            await asyncio.sleep(1)
    
    async def stop(self):
        """停止飞书 Bot"""
        self._running = False
        logger.info("飞书 Bot 已停止")
    
    async def send_text(self, chat_id: str, text: str):
        """发送文本消息"""
        if not self._client:
            logger.warning("飞书客户端未初始化")
            return

        receive_id_type = "chat_id" if chat_id.startswith("oc_") else "open_id"
        content = json.dumps({"text": text}, ensure_ascii=False)

        request = CreateMessageRequest.builder() \
            .receive_id_type(receive_id_type) \
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(chat_id)
                .msg_type("text")
                .content(content)
                .build()
            ).build()

        try:
            response = self._client.im.v1.message.create(request)
            if not response.success():
                logger.error(f"发送失败: code={response.code}, msg={response.msg}")
            else:
                logger.debug(f"文本消息已发送至 {chat_id}")
                response_data = getattr(response, "data", None)
                store_raw_message(
                    channel="feishu",
                    direction="outgoing",
                    platform_msg_id=str(getattr(response_data, "message_id", "") or "").strip(),
                    msg_type="text",
                    chat_type=self._infer_chat_type(chat_id),
                    created_at=None,
                    content=text,
                    raw_content=content,
                    platform_chat_id=chat_id,
                    logical_sender_id="feishu_bot",
                    logical_chat_id=chat_id,
                    media={"images": 0, "videos": 0, "files": 0},
                    raw_payload={
                        "receive_id_type": receive_id_type,
                        "receive_id": chat_id,
                        "msg_type": "text",
                        "content": content,
                    },
                )
        except Exception as e:
            logger.error(f"发送消息异常: {e}")

    async def send_image(self, chat_id: str, image_base64: str):
        """
        发送图片消息。

        Args:
            chat_id: 目标会话 ID
            image_base64: 图片的 base64 编码数据（纯 base64，不含 data:image 前缀）
        """
        if not self._client:
            logger.warning("飞书客户端未初始化")
            return

        try:
            import io
            # 先上传图片到飞书获取 image_key
            image_bytes = base64.b64decode(image_base64)
            image_file = io.BytesIO(image_bytes)
            image_file.name = "image.png"

            upload_request = CreateImageRequest.builder() \
                .request_body(
                    CreateImageRequestBody.builder()
                    .image_type("message")
                    .image(image_file)
                    .build()
                ).build()

            upload_response = self._client.im.v1.image.create(upload_request)
            if not upload_response.success():
                logger.error(f"图片上传失败: code={upload_response.code}, msg={upload_response.msg}")
                return

            image_key = upload_response.data.image_key

            # 发送图片消息
            receive_id_type = "chat_id" if chat_id.startswith("oc_") else "open_id"
            content = json.dumps({"image_key": image_key})

            request = CreateMessageRequest.builder() \
                .receive_id_type(receive_id_type) \
                .request_body(
                    CreateMessageRequestBody.builder()
                    .receive_id(chat_id)
                    .msg_type("image")
                    .content(content)
                    .build()
                ).build()

            response = self._client.im.v1.message.create(request)
            if not response.success():
                logger.error(f"图片发送失败: code={response.code}, msg={response.msg}")
            else:
                logger.debug(f"图片消息已发送至 {chat_id}")
                response_data = getattr(response, "data", None)
                store_raw_message(
                    channel="feishu",
                    direction="outgoing",
                    platform_msg_id=str(getattr(response_data, "message_id", "") or "").strip(),
                    msg_type="image",
                    chat_type=self._infer_chat_type(chat_id),
                    created_at=None,
                    content="[图片]",
                    raw_content=content,
                    platform_chat_id=chat_id,
                    logical_sender_id="feishu_bot",
                    logical_chat_id=chat_id,
                    media={"images": 1, "videos": 0, "files": 0},
                    raw_payload={
                        "receive_id_type": receive_id_type,
                        "receive_id": chat_id,
                        "msg_type": "image",
                        "content": content,
                    },
                )
        except Exception as e:
            logger.error(f"发送图片异常: {e}")

    async def send_card(self, chat_id: str, title: str, content: str, color: str = "blue"):
        """
        发送飞书互动卡片消息（Markdown 富文本）。
        适合研究报告、数据分析、日反思等结构化内容。

        Args:
            chat_id: 目标会话 ID
            title: 卡片标题
            content: Markdown 格式的正文内容
            color: 标题颜色（blue/green/orange/red/purple）
        """
        if not self._client:
            logger.warning("飞书客户端未初始化")
            return

        # 飞书卡片 JSON 模板
        card = {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": color,
            },
            "elements": [
                {
                    "tag": "markdown",
                    "content": content,
                },
            ],
        }

        receive_id_type = "chat_id" if chat_id.startswith("oc_") else "open_id"
        card_content = json.dumps(card, ensure_ascii=False)

        request = CreateMessageRequest.builder() \
            .receive_id_type(receive_id_type) \
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(chat_id)
                .msg_type("interactive")
                .content(card_content)
                .build()
            ).build()

        try:
            response = self._client.im.v1.message.create(request)
            if not response.success():
                logger.error(f"卡片发送失败: code={response.code}, msg={response.msg}")
                # 降级为普通文本
                await self.send_text(chat_id, f"**{title}**\n\n{content}")
            else:
                logger.debug(f"卡片消息已发送至 {chat_id}")
                response_data = getattr(response, "data", None)
                store_raw_message(
                    channel="feishu",
                    direction="outgoing",
                    platform_msg_id=str(getattr(response_data, "message_id", "") or "").strip(),
                    msg_type="interactive",
                    chat_type=self._infer_chat_type(chat_id),
                    created_at=None,
                    content=f"【{title}】\n\n{content}".strip(),
                    raw_content=card_content,
                    platform_chat_id=chat_id,
                    logical_sender_id="feishu_bot",
                    logical_chat_id=chat_id,
                    media={"images": 0, "videos": 0, "files": 0},
                    raw_payload={
                        "receive_id_type": receive_id_type,
                        "receive_id": chat_id,
                        "msg_type": "interactive",
                        "content": card,
                    },
                )
        except Exception as e:
            logger.error(f"发送卡片异常: {e}")
            # 降级为普通文本
            await self.send_text(chat_id, f"**{title}**\n\n{content}")

    async def download_image(self, message_id: str, image_key: str) -> str | None:
        """
        下载飞书消息中的图片，返回 base64 data URI。
        优先使用 SDK API，失败则用 httpx 直接请求。

        Args:
            message_id: 消息 ID
            image_key: 图片 key

        Returns:
            base64 data URI 字符串，失败返回 None
        """
        if not self._client:
            return None

        logger.debug(f"下载图片: message_id={message_id}, image_key={image_key}")

        raw = await self._download_resource_bytes(message_id, image_key, "image")
        if not raw:
            logger.error("图片下载失败，请检查飞书应用 im:resource 权限")
            return None

        b64 = base64.b64encode(raw).decode("utf-8")
        return f"data:image/png;base64,{b64}"

    # iPhone 原始视频码率极高（36s ≈ 27MB），直传不现实
    # 策略：允许下载大视频 → ffmpeg 压缩到 720p → 再 base64 传 API
    _VIDEO_DOWNLOAD_LIMIT = 50 * 1024 * 1024   # 下载上限 50MB（约 iPhone 1080p 1分钟）
    _VIDEO_API_LIMIT = 10 * 1024 * 1024        # 传 API 上限 10MB（base64 后 ~13MB，4GB 服务器安全）

    async def download_video(self, message_id: str, file_key: str) -> str | None:
        """
        下载飞书消息中的视频，必要时 ffmpeg 压缩，返回 base64 data URI。
        流程：下载原始视频 → 若 >10MB 则 ffmpeg 压缩(720p+CRF28) → base64 编码。

        Args:
            message_id: 消息 ID
            file_key: 文件 key

        Returns:
            base64 data URI 字符串，失败返回 None
        """
        if not self._client:
            return None

        logger.debug(f"下载视频: message_id={message_id}, file_key={file_key}")

        raw = await self._download_resource_bytes(message_id, file_key, "file")
        if not raw:
            logger.error("视频下载失败，请检查飞书应用 im:resource 权限")
            return None

        raw_mb = len(raw) / 1024 / 1024
        if len(raw) > self._VIDEO_DOWNLOAD_LIMIT:
            logger.warning(f"视频过大: {raw_mb:.1f}MB，超出 50MB 下载限制")
            return None

        # 小视频（≤10MB）直接使用，无需压缩
        if len(raw) <= self._VIDEO_API_LIMIT:
            logger.debug(f"视频较小({raw_mb:.1f}MB)，直接使用")
            b64 = base64.b64encode(raw).decode("utf-8")
            return f"data:video/mp4;base64,{b64}"

        # 大视频：写入临时文件 → ffmpeg 压缩 → 读取结果
        import tempfile
        from pathlib import Path

        input_path = Path(tempfile.mktemp(suffix=".mp4"))
        output_path = input_path.with_suffix(".compressed.mp4")
        try:
            input_path.write_bytes(raw)
            del raw  # 及时释放原始字节（可能几十 MB）

            logger.info(f"视频 {raw_mb:.1f}MB 超过 10MB，开始 ffmpeg 压缩(720p)...")
            ok = await self._compress_video(input_path, output_path)
            if not ok:
                return None

            compressed_size = output_path.stat().st_size
            compressed_mb = compressed_size / 1024 / 1024
            if compressed_size > self._VIDEO_API_LIMIT:
                logger.warning(f"压缩后仍超限: {compressed_mb:.1f}MB，视频可能太长")
                return None

            logger.info(f"视频压缩完成: {raw_mb:.1f}MB → {compressed_mb:.1f}MB")
            data = output_path.read_bytes()
            b64 = base64.b64encode(data).decode("utf-8")
            return f"data:video/mp4;base64,{b64}"
        finally:
            input_path.unlink(missing_ok=True)
            output_path.unlink(missing_ok=True)

    @staticmethod
    async def _compress_video(input_path: "Path", output_path: "Path") -> bool:
        """
        ffmpeg 压缩视频到 720p（AI 理解不需要高码率画质）。
        iPhone 36s/27MB → 压缩后约 3-4MB。
        """
        import shutil

        if not shutil.which("ffmpeg"):
            logger.warning(
                "ffmpeg 未安装，无法压缩大视频。"
                "请安装: sudo apt install ffmpeg (Linux) 或 brew install ffmpeg (macOS)"
            )
            return False

        cmd = [
            "ffmpeg", "-i", str(input_path),
            "-vf", "scale=-2:720",
            "-c:v", "libx264", "-preset", "fast", "-crf", "28",
            "-c:a", "aac", "-b:a", "64k",
            "-t", "120",
            "-movflags", "+faststart",
            "-loglevel", "warning",
            "-y", str(output_path),
        ]

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=90)

            if proc.returncode != 0:
                logger.warning(f"ffmpeg 压缩失败(code={proc.returncode}): {stderr.decode()[-300:]}")
                return False
            return True

        except asyncio.TimeoutError:
            logger.warning("ffmpeg 压缩超时(90s)，视频可能太长")
            proc.kill()
            return False
        except Exception as e:
            logger.warning(f"ffmpeg 压缩异常: {e}")
            return False

    async def _download_resource_bytes(
        self, message_id: str, resource_key: str, resource_type: str = "image",
    ) -> bytes | None:
        """
        通用资源下载（图片 type=image，视频/文件 type=file）。
        优先 SDK，失败则 httpx 备用。返回原始字节。
        """
        result = await self._download_via_sdk(message_id, resource_key, resource_type)
        if result:
            return result
        return await self._download_via_http(message_id, resource_key, resource_type)

    async def _download_via_sdk(
        self, message_id: str, resource_key: str, resource_type: str = "image",
    ) -> bytes | None:
        """通过 lark SDK 下载资源"""
        try:
            request = GetMessageResourceRequest.builder() \
                .message_id(message_id) \
                .file_key(resource_key) \
                .type(resource_type) \
                .build()

            loop = asyncio.get_running_loop()
            response = await loop.run_in_executor(
                None, self._client.im.v1.message_resource.get, request
            )

            if not response.success():
                logger.warning(f"SDK 资源下载失败: code={response.code}, msg={response.msg}")
                return None

            data = None
            if hasattr(response, 'file') and response.file:
                data = response.file.read()
            elif hasattr(response, 'data') and response.data:
                if hasattr(response.data, 'file') and response.data.file:
                    data = response.data.file.read()

            if not data:
                logger.warning("SDK 下载返回空数据")
                return None

            logger.debug(f"SDK 下载成功: {len(data)} bytes (type={resource_type})")
            return data

        except Exception as e:
            logger.warning(f"SDK 资源下载异常: {type(e).__name__}: {e}")
            return None

    async def _download_via_http(
        self, message_id: str, resource_key: str, resource_type: str = "image",
    ) -> bytes | None:
        """通过 httpx 直接调用飞书 API 下载资源（备用方案）"""
        try:
            import httpx

            token = await self._get_tenant_token()
            if not token:
                logger.warning("获取 tenant_access_token 失败")
                return None

            url = f"https://open.feishu.cn/open-apis/im/v1/messages/{message_id}/resources/{resource_key}"
            params = {"type": resource_type}
            headers = {"Authorization": f"Bearer {token}"}

            # 视频文件可达 50MB，需要更长超时
            timeout = 120 if resource_type == "file" else 60
            async with httpx.AsyncClient(verify=True, timeout=timeout) as client:
                resp = await client.get(url, headers=headers, params=params)

            if resp.status_code != 200:
                logger.warning(f"HTTP 资源下载失败: status={resp.status_code}, body={resp.text[:200]}")
                return None

            if not resp.content or len(resp.content) < 100:
                logger.warning(f"HTTP 下载数据过小: {len(resp.content)} bytes")
                return None

            logger.debug(f"HTTP 下载成功: {len(resp.content)} bytes (type={resource_type})")
            return resp.content

        except Exception as e:
            logger.warning(f"HTTP 资源下载异常: {type(e).__name__}: {e}")
            return None

    async def _get_tenant_token(self) -> str | None:
        """获取飞书 tenant_access_token"""
        try:
            import httpx
            url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
            payload = {
                "app_id": feishu_config.app_id,
                "app_secret": feishu_config.app_secret,
            }
            async with httpx.AsyncClient(verify=True, timeout=10) as client:
                resp = await client.post(url, json=payload)
            data = resp.json()
            if data.get("code") == 0:
                return data.get("tenant_access_token")
            logger.warning(f"获取 token 失败: {data}")
            return None
        except Exception as e:
            logger.warning(f"获取 token 异常: {e}")
            return None
    
    def _on_message_sync(self, data: "P2ImMessageReceiveV1") -> None:
        """
        同步消息回调（从 WebSocket 线程调用）。
        将异步处理调度到主事件循环。
        """
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self._on_message(data), self._loop)
    
    async def _on_message(self, data: "P2ImMessageReceiveV1") -> None:
        """处理收到的飞书消息（支持文本、图片、视频）"""
        try:
            event = data.event
            message = event.message
            sender = event.sender

            # 消息去重
            msg_id = message.message_id
            if msg_id in self._seen_ids:
                return
            self._seen_ids[msg_id] = None
            while len(self._seen_ids) > 500:
                self._seen_ids.popitem(last=False)

            # 忽略 Bot 自己的消息
            if sender.sender_type == "bot":
                return

            sender_id = (
                sender.sender_id.open_id
                if sender.sender_id and sender.sender_id.open_id
                else "unknown"
            )
            chat_id = message.chat_id
            chat_type = message.chat_type  # "p2p" 或 "group"
            msg_type = message.message_type
            raw_content = message.content or ""
            images: list[str] = []
            videos: list[str] = []
            image_count = 0
            video_count = 0
            file_count = 0

            # 解析消息内容
            if msg_type == "text":
                try:
                    content = json.loads(message.content).get("text", "")
                except json.JSONDecodeError:
                    content = message.content or ""

            elif msg_type == "image":
                # 下载图片并转为 base64
                try:
                    image_content = json.loads(message.content)
                    image_key = image_content.get("image_key", "")
                    if image_key:
                        image_count = 1
                        image_data = await self.download_image(msg_id, image_key)
                        if image_data:
                            images.append(image_data)
                            content = "请帮我分析这张图片"
                        else:
                            content = "你发了一张图片，但我没能下载成功，可以再发一次吗？"
                    else:
                        content = "收到图片，但无法解析图片数据"
                except Exception as e:
                    logger.warning(f"解析图片消息失败: {e}")
                    content = "收到图片，但解析出了点问题"

            elif msg_type == "post":
                # 富文本消息：用户同时发送文字+图片/视频时，飞书包装为 post 类型
                try:
                    post_content = json.loads(message.content)
                    text_parts = []
                    image_keys = []
                    video_keys = []
                    # post 结构可能带语言包装（zh_cn）或直接是 content 数组
                    body = post_content
                    if "zh_cn" in post_content:
                        body = post_content["zh_cn"]
                    elif "en_us" in post_content:
                        body = post_content["en_us"]
                    # 遍历富文本段落，提取文字、图片、视频
                    for paragraph in body.get("content", []):
                        for element in paragraph:
                            tag = element.get("tag", "")
                            if tag == "text":
                                text_parts.append(element.get("text", ""))
                            elif tag == "img":
                                ik = element.get("image_key", "")
                                if ik:
                                    image_keys.append(ik)
                            elif tag == "media":
                                fk = element.get("file_key", "")
                                if fk:
                                    video_keys.append(fk)
                            elif tag == "a":
                                text_parts.append(element.get("text", ""))
                    image_count = len(image_keys)
                    video_count = len(video_keys)
                    # 下载所有图片
                    for ik in image_keys:
                        image_data = await self.download_image(msg_id, ik)
                        if image_data:
                            images.append(image_data)
                    # 下载所有视频
                    for fk in video_keys:
                        video_data = await self.download_video(msg_id, fk)
                        if video_data:
                            videos.append(video_data)
                    # 拼接文字内容
                    content = "".join(text_parts).strip()
                    if not content and videos:
                        content = "请帮我分析这个视频"
                    elif not content and images:
                        content = "请帮我分析这张图片"
                    elif not content:
                        content = "收到富文本消息，但未提取到有效内容"
                except Exception as e:
                    logger.warning(f"解析富文本消息失败: {e}")
                    content = "收到消息，但解析出了点问题，可以再发一次吗？"

            elif msg_type == "media":
                # 视频消息：下载视频传递给处理管道
                try:
                    media_content = json.loads(message.content)
                    file_key = media_content.get("file_key", "")
                    if file_key:
                        video_count = 1
                        video_data = await self.download_video(msg_id, file_key)
                        if video_data:
                            videos.append(video_data)
                            content = "请帮我分析这个视频"
                        else:
                            content = "视频处理失败了，可能太长或太大，建议发 2 分钟以内的短视频试试～"
                    else:
                        content = "收到视频，但无法解析视频数据"
                except Exception as e:
                    logger.warning(f"解析视频消息失败: {e}")
                    content = "收到视频，但解析出了点问题"

            elif msg_type == "file":
                file_count = 1
                content = "收到！文件能力正在成长中，目前支持文字、图片和视频～"
            else:
                content = f"收到！暂不支持 {msg_type} 类型消息，试试发文字、图片或视频吧～"

            if not content:
                return

            extra = ""
            if images:
                extra += f" + {len(images)} 张图片"
            if videos:
                extra += f" + {len(videos)} 个视频"
            logger.info(f"收到飞书消息 [{chat_type}] {sender_id}: {content[:50]}{extra}")

            sender_id_payload = {}
            sender_id_obj = getattr(sender, "sender_id", None)
            for field in ("open_id", "user_id", "union_id"):
                value = getattr(sender_id_obj, field, None)
                if value:
                    sender_id_payload[field] = value

            reply_to = chat_id if chat_type == "group" else sender_id
            store_raw_message(
                channel="feishu",
                platform_msg_id=msg_id,
                msg_type=msg_type,
                chat_type=chat_type,
                created_at=getattr(message, "create_time", None),
                content=content,
                raw_content=raw_content,
                platform_sender_id=sender_id,
                platform_chat_id=chat_id,
                logical_sender_id=sender_id,
                logical_chat_id=reply_to,
                media={
                    "images": image_count,
                    "videos": video_count,
                    "files": file_count,
                },
                raw_payload={
                    "message_id": msg_id,
                    "chat_id": chat_id,
                    "chat_type": chat_type,
                    "message_type": msg_type,
                    "content": raw_content,
                    "create_time": getattr(message, "create_time", None),
                    "sender_type": getattr(sender, "sender_type", ""),
                    "sender_id": sender_id_payload,
                },
            )

            # ── 群消息智能过滤 ──
            if chat_type == "group":
                from src.channels.group_filter import should_reply_in_group, record_group_message
                # 记录所有群消息到缓存（无论是否回复，为 LLM 决策提供上下文）
                record_group_message(chat_id, sender_id, content)
                # 检测 @Bot：飞书文本中 @机器人 用 @_user_1 占位符
                is_mentioned = "@_user_1" in content
                # 两级过滤决策
                should_reply = await should_reply_in_group(
                    chat_id, sender_id, content, is_mentioned,
                )
                if not should_reply:
                    logger.debug(f"群消息静默跳过: {content[:30]}")
                    return
                # 清理 @占位符，避免传给 LLM 时出现无意义的标记
                if is_mentioned:
                    content = content.replace("@_user_1", "").strip()

            # 调用注册的处理器
            if self._handler:
                result = await self._handler(
                    sender_id, reply_to, content, msg_type, images, videos, chat_type,
                )

                # 处理回复（支持文本 + 图片）
                if isinstance(result, dict):
                    reply_text = result.get("text", "")
                    reply_images = result.get("images", [])
                    if reply_text:
                        await self.send_text(reply_to, reply_text)
                    for img_b64 in reply_images:
                        await self.send_image(reply_to, img_b64)
                elif isinstance(result, str) and result:
                    await self.send_text(reply_to, result)

        except Exception as e:
            logger.error(f"处理飞书消息异常: {e}")
