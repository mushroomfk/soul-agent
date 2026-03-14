"""
XHS-Downloader API 启动包装脚本
覆盖默认的 host='0.0.0.0'，仅监听本地回环地址，提高安全性。
部署到 /opt/xhs-downloader/start_api.py
"""

from asyncio import run
from main import api_server

run(api_server(host="127.0.0.1", port=5556))
