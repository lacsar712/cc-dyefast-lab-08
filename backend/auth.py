# -*- coding: utf-8 -*-
from __future__ import annotations
from typing import Any

USERS = {
    "dispatcher": {"password": "dyefast", "role": "dispatcher", "label": "染厂调度", "can_write": True, "note": "可写八页染程"},
    "light_a": {"password": "dyefast", "role": "light_clerk", "label": "日晒档员甲", "can_write": True, "note": "日晒席档员甲；已判批改测仍被切流锁拒"},
    "light_b": {"password": "dyefast", "role": "light_clerk", "label": "日晒档员乙", "can_write": True, "note": "日晒席档员乙；已判批改测仍被切流锁拒"},
    "observer": {"password": "dyefast", "role": "observer", "label": "观察员", "can_write": False, "note": "只读列表与联读"},
}

WRITE_ROLES = {"dispatcher", "light_clerk"}

def verify(username: str, password: str) -> dict[str, Any] | None:
    u = USERS.get(username or "")
    if not u or u["password"] != password:
        return None
    return {"username": username, "role": u["role"], "label": u["label"], "note": u["note"]}

def can_write(role: str) -> bool:
    return role in WRITE_ROLES
