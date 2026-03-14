#!/bin/bash
# ============================================================
# 服务器一键初始化脚本
# 在全新 Ubuntu 22.04 服务器上执行，自动完成：
#   1. 系统依赖安装（Python 3.11、编译工具链）
#   2. Swap 空间创建（2GB，防 OOM）
#   3. Python 虚拟环境 + 项目依赖安装（可选安装 Playwright 浏览器）
#   4. Embedding 模型预下载（bge-base-zh-v1.5）
#   5. systemd 服务注册（开机自启 + 崩溃重启）
#
# 用法: ssh root@你的服务器IP
#        cd /opt/Aibot
#        bash deploy/setup.sh
# ============================================================

set -e  # 遇错即停

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
echo "=========================================="
echo "  小红书运营陪伴 Bot - 服务器初始化"
echo "  项目目录: $PROJECT_DIR"
echo "=========================================="

# ── 1. 系统依赖 ──────────────────────────────
echo ""
echo "[1/5] 安装系统依赖..."

# 检测 Python >= 3.11
PYTHON_CMD=""
for cmd in python3.12 python3.11 python3; do
    if command -v "$cmd" &> /dev/null; then
        ver=$("$cmd" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
        major=$(echo "$ver" | cut -d. -f1)
        minor=$(echo "$ver" | cut -d. -f2)
        if [ "$major" -ge 3 ] && [ "$minor" -ge 11 ]; then
            PYTHON_CMD="$cmd"
            echo "  ✓ 已找到 $PYTHON_CMD ($ver)"
            break
        fi
    fi
done

if [ -z "$PYTHON_CMD" ]; then
    echo "  未找到 Python >= 3.11，开始安装..."
    sudo apt update
    sudo apt install -y software-properties-common
    sudo add-apt-repository -y ppa:deadsnakes/ppa
    sudo apt update
    sudo apt install -y python3.11 python3.11-venv python3.11-dev
    PYTHON_CMD="python3.11"
    echo "  ✓ Python 3.11 已安装"
fi

# 确保 venv 模块可用
sudo apt install -y "$(basename "$PYTHON_CMD")-venv" 2>/dev/null || true

# 编译工具链（lxml、chromadb 等需要）+ ffmpeg（视频压缩）
sudo apt install -y build-essential libxml2-dev libxslt1-dev git curl ffmpeg
echo "  ✓ 系统依赖安装完成"


# ── 2. Swap 空间 ─────────────────────────────
echo ""
echo "[2/5] 配置 Swap 空间..."

if [ "$(swapon --show | wc -l)" -gt 0 ]; then
    echo "  ✓ Swap 已存在，跳过"
    swapon --show
else
    echo "  创建 2GB Swap..."
    sudo fallocate -l 2G /swapfile
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile
    sudo swapon /swapfile
    # 写入 fstab 实现开机自动挂载
    echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
    # 调优：降低 swap 使用倾向（内存充足时少用 swap）
    sudo sysctl vm.swappiness=10
    echo 'vm.swappiness=10' | sudo tee -a /etc/sysctl.conf
    echo "  ✓ 2GB Swap 已创建并启用"
fi


# ── 3. Python 虚拟环境 + 依赖 ─────────────────
echo ""
echo "[3/5] 安装 Python 依赖..."

cd "$PROJECT_DIR"

# 确保日志目录存在
mkdir -p logs

if [ ! -d ".venv" ]; then
    "$PYTHON_CMD" -m venv .venv
    echo "  ✓ 虚拟环境已创建（$PYTHON_CMD）"
fi

source .venv/bin/activate

# 升级 pip
pip install --upgrade pip

# 安装项目依赖
pip install -e .

echo "  ✓ Python 依赖安装完成"

# 可选：安装 Playwright Chromium 浏览器（约 500MB）
# 用法: INSTALL_BROWSER=true bash deploy/setup.sh
if [ "${INSTALL_BROWSER:-false}" = "true" ]; then
    echo ""
    echo "  [浏览器] 正在安装 Playwright Chromium..."
    echo "  （约 500MB 磁盘 + ~300MB 运行内存）"
    .venv/bin/playwright install chromium --with-deps
    echo "  ✓ Playwright Chromium 安装完成"
else
    echo "  ℹ 跳过 Playwright 浏览器（如需浏览器自动化: INSTALL_BROWSER=true bash deploy/setup.sh）"
fi


# ── 4. 预下载 Embedding 模型 ──────────────────
echo ""
echo "[4/5] 预下载 Embedding 模型（bge-base-zh-v1.5，约 400MB）..."
echo "  首次下载可能需要几分钟，请耐心等待..."

# 设置 HuggingFace 中国镜像（国内服务器直连 huggingface.co 极慢或不可达）
export HF_ENDPOINT=https://hf-mirror.com

# 通过 Python 触发 sentence-transformers 下载模型
.venv/bin/python -c "
from sentence_transformers import SentenceTransformer
print('  正在下载模型（使用 hf-mirror.com 镜像）...')
model = SentenceTransformer('BAAI/bge-base-zh-v1.5')
# 验证模型可用
result = model.encode(['测试'])
print(f'  ✓ 模型下载并验证成功（向量维度: {len(result[0])}）')
"

echo "  ✓ Embedding 模型已就绪"


# ── 5. 注册 systemd 服务 ──────────────────────
echo ""
echo "[5/5] 注册 systemd 服务..."

sudo cp "$PROJECT_DIR/deploy/aibot.service" /etc/systemd/system/aibot.service
sudo systemctl daemon-reload
sudo systemctl enable aibot
echo "  ✓ systemd 服务已注册（开机自启已启用）"


# ── 完成 ──────────────────────────────────────
echo ""
echo "=========================================="
echo "  初始化完成！"
echo "=========================================="
echo ""
echo "接下来的步骤："
echo "  1. 配置环境变量:  cp .env.example .env && nano .env"
echo "  2. 启动 Bot:      sudo systemctl start aibot"
echo "  3. 查看状态:      sudo systemctl status aibot"
echo "  4. 查看日志:      journalctl -u aibot -f"
echo "                    或 tail -f logs/bot.log"
echo ""
