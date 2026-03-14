"""
一次性迁移脚本：为已有的 Mem0 记忆批量补充 metadata（category + importance）。

用法：
    # 在项目根目录运行
    python -m scripts.migrate_mem0_metadata

    # 只预览（不写入），查看 LLM 会给出什么分类
    python -m scripts.migrate_mem0_metadata --dry-run

    # 指定用户（默认处理所有用户）
    python -m scripts.migrate_mem0_metadata --user-id default_user

注意：
    - 需要在服务器上运行（需要访问 mem0_data 目录和 LLM API）
    - 用 aux_model (gemini) 做分类，每 20 条一批，~20 次 LLM 调用
    - 已有 category 的记忆会跳过（幂等，可安全重跑）
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

# 确保能导入 src 模块
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.config import (
    get_async_llm_client, llm_config, memory_config,
    get_mem0_user_id, list_user_ids,
)
from src.memory.semantic import _get_memory, MEMORY_CATEGORIES
from src.utils.logger import logger

# 每批处理的记忆条数
BATCH_SIZE = 20
# 批次间延时（秒），避免 RPM 限流
BATCH_DELAY = 8
# 429 重试次数和退避基数
MAX_RETRIES = 3
RETRY_BASE_DELAY = 15

# 分类 LLM prompt
CLASSIFY_SYSTEM = """你是记忆分类助手。对以下记忆逐条分类并评估重要度。

分类(category)：
- fact: 客观事实（个人信息、数据、状态）
- preference: 偏好态度（喜好、风格、倾向）
- event: 事件经历（发生过的事、里程碑）
- plan: 计划目标（打算做的事、目标）
- experience: 经验教训（方法论、运营经验、总结）

重要度(importance): 0.0~1.0
- 0.2~0.3: 一般日常信息
- 0.4~0.5: 有参考价值的信息
- 0.6~0.7: 重要信息（偏好、关键数据）
- 0.8~0.9: 关键信息（核心目标、重大决策、里程碑）

严格输出 JSON 数组，每项包含 id、category、importance：
[{"id": 1, "category": "fact", "importance": 0.7}, ...]"""


async def classify_batch(memories: list[dict]) -> list[dict]:
    """
    调 LLM 对一批记忆做分类 + 评分，内置 429 重试。
    返回 [{"id": int, "category": str, "importance": float}, ...]
    """
    # 构建输入文本
    lines = []
    for i, mem in enumerate(memories, 1):
        text = mem.get("memory", mem.get("content", ""))[:100]
        lines.append(f"{i}. {text}")
    input_text = "\n".join(lines)

    client = get_async_llm_client(llm_config.aux_model)

    # 429 重试逻辑
    for attempt in range(MAX_RETRIES + 1):
        try:
            resp = await client.chat.completions.create(
                model=llm_config.aux_model,
                messages=[
                    {"role": "system", "content": CLASSIFY_SYSTEM},
                    {"role": "user", "content": input_text},
                ],
                max_tokens=1000,
                temperature=0.2,
            )
            break
        except Exception as e:
            if "429" in str(e) and attempt < MAX_RETRIES:
                wait = RETRY_BASE_DELAY * (attempt + 1)
                print(f"      429 限流，等待 {wait}s 后重试 ({attempt + 1}/{MAX_RETRIES})...")
                await asyncio.sleep(wait)
                continue
            raise

    text = (resp.choices[0].message.content or "").strip()

    # 鲁棒解析 JSON
    from src.utils.json_repair import extract_json_from_llm
    data = extract_json_from_llm(text)

    if isinstance(data, list):
        return data
    if isinstance(data, dict) and "results" in data:
        return data["results"]
    return []


def get_all_memories(m, user_id: str) -> list[dict]:
    """获取指定用户的所有 Mem0 记忆"""
    results = m.get_all(user_id=user_id, limit=10000)
    if isinstance(results, dict):
        return results.get("results", [])
    if isinstance(results, list):
        return results
    return []


async def migrate_user(
    m, user_id: str, *, dry_run: bool = False,
) -> dict:
    """
    为指定用户的记忆批量补 metadata。
    返回统计信息 {"total": int, "classified": int, "skipped": int, "failed": int}
    """
    memories = get_all_memories(m, user_id)
    stats = {"total": len(memories), "classified": 0, "skipped": 0, "failed": 0}

    if not memories:
        print(f"  用户 {user_id}: 无记忆")
        return stats

    # 过滤已有 metadata 的记忆（幂等）
    need_classify: list[dict] = []
    for mem in memories:
        meta = mem.get("metadata", {}) or {}
        if meta.get("category") and meta["category"] in MEMORY_CATEGORIES:
            stats["skipped"] += 1
            continue
        need_classify.append(mem)

    if not need_classify:
        print(f"  用户 {user_id}: {stats['total']} 条全部已有 metadata，跳过")
        return stats

    print(f"  用户 {user_id}: {len(need_classify)}/{stats['total']} 条需要分类")

    # 分批处理
    for batch_start in range(0, len(need_classify), BATCH_SIZE):
        batch = need_classify[batch_start:batch_start + BATCH_SIZE]
        batch_num = batch_start // BATCH_SIZE + 1
        total_batches = (len(need_classify) + BATCH_SIZE - 1) // BATCH_SIZE

        # 批次间延时，避免 RPM 限流（首批不等待）
        if batch_start > 0:
            print(f"    等待 {BATCH_DELAY}s 避免限流...")
            await asyncio.sleep(BATCH_DELAY)

        try:
            classifications = await classify_batch(batch)
            cls_map = {c["id"]: c for c in classifications if isinstance(c, dict)}

            for i, mem in enumerate(batch, 1):
                cls = cls_map.get(i, {})
                category = cls.get("category", "fact")
                if category not in MEMORY_CATEGORIES:
                    category = "fact"
                importance = max(0.0, min(1.0, float(cls.get("importance", 0.5))))

                mem_id = mem.get("id", "")
                mem_text = mem.get("memory", mem.get("content", ""))[:60]

                if dry_run:
                    print(f"    [DRY] {mem_text}... → {category}|{importance:.1f}")
                    stats["classified"] += 1
                    continue

                if not mem_id:
                    stats["failed"] += 1
                    continue

                # 直接更新 ChromaDB metadata
                try:
                    existing_meta = (mem.get("metadata", {}) or {}).copy()
                    existing_meta["category"] = category
                    existing_meta["importance"] = importance
                    m.vector_store.update(
                        vector_id=mem_id,
                        payload=existing_meta,
                    )
                    stats["classified"] += 1
                except Exception as e:
                    logger.warning(f"更新 metadata 失败 (id={mem_id}): {e}")
                    stats["failed"] += 1

            print(
                f"    批次 {batch_num}/{total_batches}: "
                f"分类 {len(batch)} 条"
            )

        except Exception as e:
            print(f"    批次 {batch_num}/{total_batches}: LLM 分类失败 - {e}")
            stats["failed"] += len(batch)

    return stats


async def main():
    parser = argparse.ArgumentParser(description="为 Mem0 存量记忆批量补充 metadata")
    parser.add_argument("--dry-run", action="store_true", help="只预览，不实际写入")
    parser.add_argument("--user-id", type=str, help="指定用户 ID（默认处理所有用户）")
    args = parser.parse_args()

    m = _get_memory()
    if m is None:
        print("Mem0 初始化失败，请检查配置")
        return

    print("=" * 50)
    print("Mem0 记忆 metadata 迁移工具")
    if args.dry_run:
        print("模式: DRY RUN（只预览，不写入）")
    print("=" * 50)

    # 确定要处理的用户列表
    if args.user_id:
        user_ids = [args.user_id]
    else:
        # 收集所有用户 ID（包括主用户 default_user）
        user_ids = [memory_config.user_id]  # default_user
        for uid in list_user_ids():
            mem0_uid = get_mem0_user_id(uid)
            if mem0_uid not in user_ids:
                user_ids.append(mem0_uid)

    total_stats = {"total": 0, "classified": 0, "skipped": 0, "failed": 0}

    for uid in user_ids:
        print(f"\n处理用户: {uid}")
        stats = await migrate_user(m, uid, dry_run=args.dry_run)
        for k in total_stats:
            total_stats[k] += stats[k]

    print("\n" + "=" * 50)
    print("迁移完成！统计：")
    print(f"  总记忆数: {total_stats['total']}")
    print(f"  已分类:   {total_stats['classified']}")
    print(f"  已跳过:   {total_stats['skipped']}（已有 metadata）")
    print(f"  失败:     {total_stats['failed']}")
    print("=" * 50)


if __name__ == "__main__":
    asyncio.run(main())
