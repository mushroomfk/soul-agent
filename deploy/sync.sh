#!/bin/bash
# ============================================================
# 本地 → 服务器 同步脚本
# 只同步代码和配置，永远不覆盖服务器上的记忆数据（memory/）。
#
# 用法:
#   bash deploy/sync.sh 你的服务器IP          # 同步代码
#   bash deploy/sync.sh 你的服务器IP restart   # 同步代码 + 自动重启服务
#
# 示例:
#   bash deploy/sync.sh 43.138.xxx.xxx
#   bash deploy/sync.sh 43.138.xxx.xxx restart
# ============================================================

set -e

SERVER_IP="${1:?请提供服务器 IP，用法: bash deploy/sync.sh 你的服务器IP}"
MODE="${2:-sync}"  # sync（默认）| restart
SSH_USER="${3:-ubuntu}"  # SSH 用户名，默认 ubuntu（腾讯云 Lighthouse）
REMOTE_DIR="/opt/Aibot"
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"

echo "=========================================="
echo "  同步到服务器: $SERVER_IP"
echo "  本地目录: $PROJECT_DIR"
echo "  远程目录: $REMOTE_DIR"
echo "  模式: $MODE"
echo "=========================================="

# 通用排除项（不传到服务器的文件）
# memory/ 永远不同步，服务器记忆是 Bot 的，不允许覆盖
EXCLUDE_ARGS=(
    --exclude '/memory'
    --exclude '.venv'
    --exclude '__pycache__'
    --exclude '*.pyc'
    --exclude '.DS_Store'
    --exclude '.env'
    --exclude 'logs'
    --exclude '.bot.pid'
    --exclude '.git'
    --exclude '.cursor'
    --exclude '.vscode'
    --exclude '.idea'
    --exclude 'output'
    --exclude 'com.xhs-bot.plist'
)

echo ""
echo "开始 rsync..."

# 自动检测无密码密钥（Cursor 终端不支持交互式密码输入）
SSH_KEY="$HOME/.ssh/id_ed25519_nopass"
SSH_OPTS=""
if [ -f "$SSH_KEY" ]; then
    SSH_OPTS="-e \"ssh -i $SSH_KEY -o IdentitiesOnly=yes\""
fi

eval rsync -avz --progress $SSH_OPTS \
    "${EXCLUDE_ARGS[@]}" \
    "$PROJECT_DIR/" \
    "${SSH_USER}@${SERVER_IP}:${REMOTE_DIR}/"

echo ""
echo "✓ 同步完成"

# restart 模式：同步后自动重启服务
if [ "$MODE" = "restart" ]; then
    echo ""
    echo "重启 Bot 服务..."
    SSH_CMD="ssh"
    if [ -f "$SSH_KEY" ]; then
        SSH_CMD="ssh -i $SSH_KEY -o IdentitiesOnly=yes"
    fi
    $SSH_CMD "${SSH_USER}@${SERVER_IP}" "sudo cp /opt/Aibot/deploy/aibot.service /etc/systemd/system/aibot.service && sudo systemctl daemon-reload && sudo systemctl restart aibot && sleep 2 && sudo systemctl status aibot --no-pager"
    echo ""
    echo "✓ 服务已重启"
fi

echo ""
echo "=========================================="
echo "  同步完成！"
echo "=========================================="
echo ""
echo "常用命令："
echo "  查看状态:  ssh ${SSH_USER}@$SERVER_IP 'sudo systemctl status aibot'"
echo "  查看日志:  ssh ${SSH_USER}@$SERVER_IP 'sudo journalctl -u aibot -n 50'"
echo "  重启服务:  ssh ${SSH_USER}@$SERVER_IP 'sudo systemctl restart aibot'"
echo ""
