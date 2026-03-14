"""
CLI 交互模式
无需飞书也能本地测试完整 Pipeline 的对话能力。
使用方式: python -m src.cli
"""

import asyncio
import sys

from src.main import get_pipeline, _create_pipeline
from src.utils.logger import logger


async def cli_chat():
    """命令行交互式对话"""
    print("\n" + "=" * 50)
    print("  小红书运营陪伴 Bot (Soul Edition) - CLI 模式")
    print("  输入消息开始对话，输入 'quit' 退出")
    print("  输入 'stage' 查看当前成长阶段")
    print("  输入 'reflect' 手动触发日反思")
    print("=" * 50 + "\n")

    pipeline = get_pipeline()

    while True:
        try:
            user_input = input("你: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n再见！")
            break

        if not user_input:
            continue

        if user_input.lower() == "quit":
            print("再见！下次聊～")
            break

        if user_input.lower() == "stage":
            from src.growth.stage import detect_stage
            profile = detect_stage()
            print(f"\n当前成长阶段: {profile.label}")
            print(f"行为风格:\n{profile.behavior}\n")
            continue

        if user_input.lower() == "reflect":
            print("正在执行日反思...")
            from src.reflect.engine import daily_reflect
            result = await daily_reflect()
            if result:
                print(f"\n日反思结果:\n{result}\n")
            else:
                print("今日无对话记录，跳过反思。\n")
            continue

        # 通过完整 Pipeline 处理消息
        try:
            result = await pipeline.run(
                user_message=user_input,
                sender_id="cli_user",
                chat_id="cli_direct",
                msg_type="text",
            )
            reply_text = result.get("text", "") if isinstance(result, dict) else str(result)
            reply_images = result.get("images", []) if isinstance(result, dict) else []

            print(f"\n红薯搭子: {reply_text}")
            if reply_images:
                print(f"  [附带 {len(reply_images)} 张图片]")
            print()
        except Exception as e:
            logger.error(f"CLI 对话异常: {e}")
            print(f"\n出错了: {e}\n")


if __name__ == "__main__":
    asyncio.run(cli_chat())
