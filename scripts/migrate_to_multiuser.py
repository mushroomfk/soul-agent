"""
数据迁移脚本：将现有单用户数据搬到主用户的多用户目录结构下。

操作：
1. memory/daily/*.md  → memory/users/{PRIMARY_SENDER_ID}/daily/*.md（复制）
2. memory/MEMORY.md   → memory/users/{PRIMARY_SENDER_ID}/MEMORY.md（复制）
3. 在主用户 MEMORY.md 中追加「称呼偏好：（请填写你的称呼）」

注意：
- 仅复制文件，不删除原始数据（旧路径保持兼容）
- 幂等设计：重复运行不会覆盖已存在的目标文件
- Mem0 数据无需迁移：主用户沿用 "default_user"，配置层已处理
"""

import shutil
import sys
from pathlib import Path

# 项目根目录
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.config import PRIMARY_SENDER_ID, MEMORY_DIR


def migrate():
    user_dir = MEMORY_DIR / "users" / PRIMARY_SENDER_ID
    user_daily = user_dir / "daily"
    user_daily.mkdir(parents=True, exist_ok=True)

    # 1. 迁移 daily notes
    legacy_daily = MEMORY_DIR / "daily"
    if legacy_daily.exists():
        count = 0
        for f in sorted(legacy_daily.glob("*.md")):
            if f.name == ".gitkeep":
                continue
            target = user_daily / f.name
            if not target.exists():
                shutil.copy2(f, target)
                count += 1
        print(f"[daily notes] 已复制 {count} 个文件 → {user_daily}")
    else:
        print("[daily notes] 无旧数据，跳过")

    # 2. 迁移 MEMORY.md
    legacy_memory = MEMORY_DIR / "MEMORY.md"
    target_memory = user_dir / "MEMORY.md"
    if legacy_memory.exists():
        if not target_memory.exists():
            shutil.copy2(legacy_memory, target_memory)
            print(f"[MEMORY.md] 已复制 → {target_memory}")
        else:
            print(f"[MEMORY.md] 目标已存在，跳过")
    else:
        print("[MEMORY.md] 无旧数据，跳过")

    # 3. 在主用户 MEMORY.md 中确保有称呼偏好
    if target_memory.exists():
        content = target_memory.read_text(encoding="utf-8")
        if "称呼偏好" not in content:
            # 在「用户画像」section 末尾追加
            marker = "## 用户画像"
            if marker in content:
                idx = content.index(marker)
                # 找到下一个 ## 的位置
                next_section = content.find("\n## ", idx + len(marker))
                if next_section == -1:
                    next_section = len(content)
                # 在 section 末尾插入
                insert_pos = next_section
                insert_text = "\n- 称呼偏好：（请填写你的称呼）\n"
                content = content[:insert_pos] + insert_text + content[insert_pos:]
            else:
                content += "\n\n## 用户画像\n- 称呼偏好：（请填写你的称呼）\n"
            target_memory.write_text(content, encoding="utf-8")
            print("[称呼偏好] 已添加「称呼偏好：（请填写你的称呼）」到主用户 MEMORY.md")
        else:
            print("[称呼偏好] 已存在，跳过")

    print(f"\n迁移完成！主用户目录：{user_dir}")
    print(f"PRIMARY_SENDER_ID = {PRIMARY_SENDER_ID}")


if __name__ == "__main__":
    migrate()
