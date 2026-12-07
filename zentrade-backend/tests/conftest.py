"""测试公共夹具：不联网、不碰真实库（每个用例一个临时 sqlite 文件）。"""

from __future__ import annotations

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    """把 app.database.DB_PATH 指向临时文件，get_db() 随之生效。"""
    from app import database

    path = str(tmp_path / "test.db")
    monkeypatch.setattr(database, "DB_PATH", path)
    return path


def run(coro):
    return asyncio.run(coro)
