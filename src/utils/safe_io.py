"""
安全文件写入工具。

使用「写临时文件 + 原子重命名」模式，防止进程崩溃或断电导致文件损坏。
JSONL 的 append / take 共用一把旁路锁，避免并发下出现“读到半条记录”或
“刚写入就被清空却没被消费”的竞态。
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Callable


def _lock_path(path: Path) -> Path:
    return path.with_suffix(path.suffix + ".lock")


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
    使用旁路锁防止并发写入与消费交错。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with open(_lock_path(path), "a", encoding=encoding) as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            with open(path, "a", encoding=encoding) as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


def safe_take_jsonl(path: Path | str, encoding: str = "utf-8") -> list[dict[str, Any]]:
    """
    原子读取并清空 JSONL 文件。

    返回读取到的 dict 列表；无法解析的坏行会被忽略。
    append 与 take 使用同一把锁，保证“消费到的就是被清空的那一批”。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    with open(_lock_path(path), "a", encoding=encoding) as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            if path.exists():
                for line in path.read_text(encoding=encoding).splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        parsed = json.loads(line)
                    except Exception:
                        continue
                    if isinstance(parsed, dict):
                        rows.append(parsed)
            safe_write_text(path, "", encoding=encoding)
            return rows
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


def safe_read_modify_write_json(
    path: Path | str,
    modifier: Callable[[dict[str, Any]], dict[str, Any]],
    encoding: str = "utf-8",
    indent: int = 2,
) -> dict[str, Any]:
    """
    带文件锁的原子 read-modify-write JSON 操作。

    modifier 接收当前 dict（文件不存在则为空 dict），返回新 dict。
    使用 .lock 旁文件 + fcntl.flock 防止并发竞态。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    with open(_lock_path(path), "a", encoding=encoding) as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            current: dict[str, Any] = {}
            if path.exists():
                try:
                    current = json.loads(path.read_text(encoding=encoding))
                except Exception:
                    current = {}
            updated = modifier(current)
            content = json.dumps(updated, ensure_ascii=False, indent=indent)
            fd, tmp_path = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding=encoding) as f:
                    f.write(content)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, str(path))
            except BaseException:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
            return updated
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)
