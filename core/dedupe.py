"""去重状态管理：sent_dedupe_keys.txt 和 sent_news_ids.txt。

金十快讯监控用，全项目共用。
"""
from __future__ import annotations

from pathlib import Path


def load_sent_dedupe_keys(path: Path) -> set[str]:
    if not path.exists():
        return set()
    return {line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}


def mark_sent_dedupe_key(dedupe_key: str, path: Path) -> None:
    if not dedupe_key:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(dedupe_key + "\n")
        f.flush()


def load_sent_news_ids(path: Path) -> set[str]:
    if not path.exists():
        return set()
    return {line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}


def mark_sent_news_id(news_id: str, path: Path) -> None:
    if not news_id:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(news_id + "\n")
        f.flush()
