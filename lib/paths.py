# -*- coding: utf-8 -*-
"""全项目路径常量。改目录名只改这一个文件。

ROOT   项目根
DATA   主数据目录 data/（2026-12-08 由 backup/ 整体改名而来，唯一主库，不是备份）
INDEX  列索引（可重建）  ARCHIVE  原始包归档  MIGRATE  迁移中间产物
"""
from __future__ import annotations

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 2026-12-08 起 **data/ 就是真实的主数据目录**（原来是 backup/ 的目录联接，
# 名字叫 backup 太容易被当成可删的备份）。backup/ 只剩历史兼容：data 不存在时才回退。
DATA = os.path.join(ROOT, "data")
INDEX = os.path.join(DATA, "_index")
ARCHIVE = os.path.join(DATA, "_archive")
MIGRATE = os.path.join(DATA, "_migrate")
STATE_DB = os.path.join(DATA, "state.db")

REC_DIR = os.path.join(ROOT, "recorder")
REC_DB = os.path.join(REC_DIR, "data", "danmakus_local.sqlite3")
REC_CACHE = os.path.join(DATA, "room_uid_cache.json")
