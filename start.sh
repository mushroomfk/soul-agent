#!/bin/bash
# 小红书运营陪伴 Bot 启动脚本
# 用法: ./start.sh         启动 Bot
#       ./start.sh stop    停止 Bot
#       ./start.sh status  查看状态
#       ./start.sh logs    查看日志

# 动态获取项目目录（兼容 macOS 和 Linux）
PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
PYTHON="$PROJECT_DIR/.venv/bin/python"
PID_FILE="$PROJECT_DIR/.bot.pid"
LOG_DIR="$PROJECT_DIR/logs"

# 确保日志目录存在
mkdir -p "$LOG_DIR"

# 设置 SSL 证书（仅 macOS 需要，Linux 自带系统证书）
if [ "$(uname)" = "Darwin" ]; then
    export SSL_CERT_FILE=$("$PYTHON" -c "import certifi; print(certifi.where())" 2>/dev/null || true)
fi

# 进入项目目录
cd "$PROJECT_DIR"

case "${1:-start}" in
    start)
        # 检查是否已在运行
        if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
            echo "Bot 已在运行 (PID: $(cat "$PID_FILE"))"
            exit 0
        fi

        echo "启动小红书运营陪伴 Bot..."
        # nohup 确保退出终端/Cursor 后进程不会被 SIGHUP 杀死
        nohup "$PYTHON" -m src.main >> "$LOG_DIR/bot.log" 2>&1 &
        BOT_PID=$!
        disown "$BOT_PID"
        echo "$BOT_PID" > "$PID_FILE"
        echo "Bot 已启动 (PID: $BOT_PID)"
        echo "日志: $LOG_DIR/bot.log"
        echo "提示: 推荐使用 launchctl 管理服务（开机自启 + 崩溃重启）"
        ;;

    stop)
        if [ -f "$PID_FILE" ]; then
            PID=$(cat "$PID_FILE")
            if kill -0 "$PID" 2>/dev/null; then
                echo "停止 Bot (PID: $PID)..."
                kill "$PID"
                # 等待子进程也退出
                sleep 2
                kill -9 "$PID" 2>/dev/null
                rm -f "$PID_FILE"
                echo "Bot 已停止"
            else
                echo "Bot 未在运行（PID 文件已过期）"
                rm -f "$PID_FILE"
            fi
        else
            echo "Bot 未在运行"
        fi
        ;;

    restart)
        "$0" stop
        sleep 1
        "$0" start
        ;;

    status)
        if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
            echo "Bot 运行中 (PID: $(cat "$PID_FILE"))"
        else
            echo "Bot 未运行"
        fi
        ;;

    logs)
        tail -f "$LOG_DIR/bot.log"
        ;;

    *)
        echo "用法: $0 {start|stop|restart|status|logs}"
        exit 1
        ;;
esac
