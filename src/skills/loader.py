"""
技能注册中心（SkillRegistry）
负责扫描、加载、索引和管理 SKILL.md 文件。

技能目录结构：
    soul/skills/
    ├── _index.yaml          # L0 索引缓存（自动生成）
    ├── _usage.jsonl          # 使用记录
    ├── xhs_content_planning/
    │   └── SKILL.md
    └── ...

三级加载策略：
    L0: name + label + description + triggers（~100 tokens，始终在 system_prompt 中）
    L1: 完整 SKILL.md 内容（Agent 调用 activate_skill 时加载）
    L2: 附属脚本/资产（预留，当前不实现）
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from src.config import SKILLS_DIR
from src.utils.logger import logger

# 安全约束
MAX_SKILLS = 30
_VALID_NAME_RE = re.compile(r"^[a-z0-9_]+$")


@dataclass
class SkillMeta:
    """技能元数据（从 SKILL.md 的 YAML frontmatter 解析）"""
    name: str            # 目录名，唯一标识
    label: str           # 中文显示名
    description: str     # 一句话描述（L0 用）
    triggers: list[str]  # 触发词列表（辅助路由）
    tools: list[str] = field(default_factory=list)  # 额外工具（Phase 2 预留）
    author: str = "system"   # system = 内置, self = bot 自己创建
    status: str = "active"   # active / dormant / archived
    version: int = 1
    path: Path = field(default_factory=lambda: Path("."))  # SKILL.md 完整路径


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """
    解析 SKILL.md 的 YAML frontmatter 和正文内容。

    Args:
        text: SKILL.md 文件全文

    Returns:
        (frontmatter_dict, body_content)

    YAML frontmatter 格式：
        ---
        key: value
        list_key:
          - item1
          - item2
        ---
        正文内容...

    采用手写解析（不依赖 PyYAML），支持简单的 key: value 和 list 语法。
    """
    text = text.strip()
    if not text.startswith("---"):
        return {}, text

    # 找到第二个 ---
    end_idx = text.find("---", 3)
    if end_idx == -1:
        return {}, text

    yaml_block = text[3:end_idx].strip()
    body = text[end_idx + 3:].strip()

    # 手写简易 YAML 解析
    meta: dict[str, Any] = {}
    current_key: str | None = None
    current_list: list[str] | None = None

    for line in yaml_block.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        # 列表项：  - value
        if stripped.startswith("- ") and current_key is not None:
            if current_list is None:
                current_list = []
            current_list.append(stripped[2:].strip())
            meta[current_key] = current_list
            continue

        # key: value 对
        if ":" in stripped:
            # 提交上一个列表
            current_list = None

            colon_idx = stripped.index(":")
            key = stripped[:colon_idx].strip()
            value = stripped[colon_idx + 1:].strip()

            current_key = key

            if value == "" or value == "[]":
                # 空值或空列表，等待下一行的列表项
                meta[key] = []
                current_list = meta[key]
            elif value.startswith("[") and value.endswith("]"):
                # 行内列表 [a, b, c]
                items = [v.strip().strip("\"'") for v in value[1:-1].split(",") if v.strip()]
                meta[key] = items
            else:
                # 普通值：去除引号
                meta[key] = value.strip("\"'")

    # 类型转换
    if "version" in meta:
        try:
            meta["version"] = int(meta["version"])
        except (ValueError, TypeError):
            meta["version"] = 1

    return meta, body


def _meta_from_dict(data: dict[str, Any], skill_path: Path) -> SkillMeta:
    """从解析后的 frontmatter dict 构建 SkillMeta 对象"""
    return SkillMeta(
        name=data.get("name", skill_path.parent.name),
        label=data.get("label", data.get("name", "")),
        description=data.get("description", ""),
        triggers=data.get("triggers", []),
        tools=data.get("tools", []),
        author=data.get("author", "system"),
        status=data.get("status", "active"),
        version=data.get("version", 1),
        path=skill_path,
    )


class SkillRegistry:
    """
    技能注册中心（单例）。

    职责：
    1. 启动时扫描 soul/skills/ 目录，解析所有 SKILL.md
    2. 维护内存中的技能索引
    3. 提供 L0 索引生成（注入 system_prompt）
    4. 提供 L1 内容加载（Agent 调用 activate_skill 时）
    5. 提供技能创建（Phase 2: create_skill）
    """

    def __init__(self):
        self._skills: dict[str, SkillMeta] = {}  # name → SkillMeta
        self._usage_file = SKILLS_DIR / "_usage.jsonl"
        self._scan()

    def _scan(self) -> None:
        """扫描 soul/skills/ 目录，加载所有 SKILL.md"""
        self._skills.clear()

        if not SKILLS_DIR.exists():
            SKILLS_DIR.mkdir(parents=True, exist_ok=True)
            logger.info(f"技能目录已创建: {SKILLS_DIR}")
            return

        count = 0
        for skill_dir in sorted(SKILLS_DIR.iterdir()):
            if not skill_dir.is_dir() or skill_dir.name.startswith("_"):
                continue

            skill_file = skill_dir / "SKILL.md"
            if not skill_file.exists():
                continue

            try:
                text = skill_file.read_text(encoding="utf-8")
                meta_dict, _ = _parse_frontmatter(text)
                meta = _meta_from_dict(meta_dict, skill_file)

                # 确保 name 与目录名一致
                if meta.name != skill_dir.name:
                    meta.name = skill_dir.name

                self._skills[meta.name] = meta
                count += 1
            except Exception as e:
                logger.warning(f"解析技能失败 {skill_file}: {e}")

        logger.info(f"Skill Registry 已加载 {count} 个技能")

    def get_l0_index(self) -> str:
        """
        生成 L0 索引文本（注入 system_prompt）。

        格式：
            - **小红书内容策划** (xhs_content_planning): 根据账号定位... | 触发词: 选题, 内容规划
            - **竞品分析** (competitor_analysis): 分析竞品账号... | 触发词: 竞品, 对标
        """
        active_skills = [s for s in self._skills.values() if s.status == "active"]
        if not active_skills:
            return ""

        lines = []
        for skill in active_skills:
            triggers_str = ", ".join(skill.triggers) if skill.triggers else "无"
            lines.append(
                f"- **{skill.label}** (`{skill.name}`): "
                f"{skill.description} | 触发词: {triggers_str}"
            )
        return "\n".join(lines)

    def load_skill_content(self, name: str) -> str | None:
        """
        加载技能的完整内容（L1）。

        Args:
            name: 技能名称

        Returns:
            SKILL.md 的正文部分（去掉 frontmatter），不存在则返回 None
        """
        skill = self._skills.get(name)
        if not skill or skill.status == "archived":
            return None

        try:
            text = skill.path.read_text(encoding="utf-8")
            _, body = _parse_frontmatter(text)
            return body if body else None
        except Exception as e:
            logger.error(f"加载技能内容失败 {name}: {e}")
            return None

    def match_by_triggers(self, message: str) -> list[str]:
        """
        基于触发词匹配用户消息，返回匹配的技能名称列表。

        Args:
            message: 用户消息文本

        Returns:
            匹配到的技能名称列表（按匹配度排序：匹配触发词越多越靠前）
        """
        if not message:
            return []

        matches: list[tuple[str, int]] = []  # (skill_name, match_count)
        for skill in self._skills.values():
            if skill.status != "active":
                continue
            hit_count = sum(1 for t in skill.triggers if t in message)
            if hit_count > 0:
                matches.append((skill.name, hit_count))

        # 按匹配数降序
        matches.sort(key=lambda x: x[1], reverse=True)
        return [m[0] for m in matches]

    def list_skills(self, status: str | None = None) -> list[SkillMeta]:
        """列出技能，可按状态过滤"""
        if status:
            return [s for s in self._skills.values() if s.status == status]
        return list(self._skills.values())

    def log_usage(self, skill_name: str, user_id: str = "") -> None:
        """记录技能使用事件（追加到 _usage.jsonl）"""
        try:
            record = {
                "skill": skill_name,
                "timestamp": datetime.now().isoformat(),
                "user_id": user_id,
            }
            self._usage_file.parent.mkdir(parents=True, exist_ok=True)
            with self._usage_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception as e:
            logger.warning(f"记录技能使用失败: {e}")

    # ── Phase 2: 技能创建 ──────────────────────────

    def create_skill(
        self,
        name: str,
        label: str,
        description: str,
        triggers: list[str],
        content: str,
        author: str = "self",
    ) -> str:
        """
        创建新技能：生成 SKILL.md 文件，更新内存索引。

        Args:
            name: 技能英文标识（小写+下划线）
            label: 技能中文名称
            description: 一句话描述
            triggers: 触发词列表
            content: 技能正文（Markdown）
            author: 创建者（system / self）

        Returns:
            操作结果消息
        """
        # 名称校验
        if not _VALID_NAME_RE.match(name):
            return f"技能名称无效：'{name}'，只允许小写字母、数字和下划线"

        if name in self._skills:
            return f"技能 '{name}' 已存在，请使用其他名称"

        active_count = len([s for s in self._skills.values() if s.status != "archived"])
        if active_count >= MAX_SKILLS:
            return f"技能数量已达上限 ({MAX_SKILLS})，请先归档不用的技能"

        # 生成 SKILL.md 内容
        triggers_yaml = "\n".join(f"  - {t}" for t in triggers) if triggers else "  []"
        skill_md = f"""---
name: {name}
label: {label}
description: {description}
version: 1
triggers:
{triggers_yaml}
tools: []
author: {author}
status: active
---

{content.strip()}
"""

        # 写文件
        skill_dir = SKILLS_DIR / name
        skill_dir.mkdir(parents=True, exist_ok=True)
        skill_file = skill_dir / "SKILL.md"

        from src.utils.safe_io import safe_write_text
        safe_write_text(skill_file, skill_md)

        # 更新内存索引
        meta = SkillMeta(
            name=name,
            label=label,
            description=description,
            triggers=triggers,
            tools=[],
            author=author,
            status="active",
            path=skill_file,
        )
        self._skills[name] = meta

        logger.info(f"新技能已创建: {label} ({name}) by {author}")
        return f"技能 '{label}' ({name}) 创建成功！包含 {len(triggers)} 个触发词。"

    def archive_skill(self, name: str) -> str:
        """
        归档技能（仅 author=self 的技能可归档）。

        Args:
            name: 技能名称

        Returns:
            操作结果消息
        """
        skill = self._skills.get(name)
        if not skill:
            return f"技能 '{name}' 不存在"
        if skill.author == "system":
            return f"内置技能 '{name}' 不可归档"

        skill.status = "archived"
        # 更新文件中的 status
        self._update_skill_status(name, "archived")
        logger.info(f"技能已归档: {name}")
        return f"技能 '{skill.label}' 已归档"

    def _update_skill_status(self, name: str, status: str) -> None:
        """更新 SKILL.md 文件中的 status 字段"""
        skill = self._skills.get(name)
        if not skill:
            return

        try:
            text = skill.path.read_text(encoding="utf-8")
            # 替换 status 行
            updated = re.sub(
                r"^status:\s*\w+",
                f"status: {status}",
                text,
                count=1,
                flags=re.MULTILINE,
            )
            from src.utils.safe_io import safe_write_text
            safe_write_text(skill.path, updated)
        except Exception as e:
            logger.warning(f"更新技能状态失败 {name}: {e}")

    def reload(self) -> None:
        """重新扫描技能目录（创建新技能后或手动编辑文件后调用）"""
        self._scan()


# 全局单例
skill_registry = SkillRegistry()
