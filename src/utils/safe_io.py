"""
安全文件写入工具
使用「写临时文件 + 原子重命名」模式，防止进程崩溃或断电导致文件损坏。
safe_append_jsonl 使用文件锁 + append 模式，保证并发安全的追加写入。
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from pathlib import Path
from typing import Any


def safe_write_text(path: Path | str, content: str, encoding: str = "utf-8") -> None:
    """
    原子写入文本文件。
    先写入同目录下的临时文件，再用 os.replace() 原子替换目标文件。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # 在同目录创建临时文件，确保同一文件系统（os.replace 要求）
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding=encoding) as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, str(path))
    except BaseException:
        # 写入失败时清理临时文件
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def safe_write_json(path: Path | str, data: Any, encoding: str = "utf-8", indent: int = 2) -> None:
    """
    原子写入 JSON 文件。
    """
    content = json.dumps(data, ensure_ascii=False, indent=indent)
    safe_write_text(path, content, encoding)


def safe_append_jsonl(path: Path | str, record: dict[str, Any], encoding: str = "utf-8") -> None:
    """
    线程安全地追加一条 JSON 记录到 JSONL 文件。
    使用 fcntl.flock 排他锁防止并发写入交错。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with open(path, "a", encoding=encoding) as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
