# -*- coding: utf-8 -*-
"""色牢度染厂台 · 日晒牢度（纺织印染主链，非冷链/坞检/矿样同骨）。

f08 定边 · 工程形态甲（已判切流锁 + 正式集合单轨）：
- 日晒测值的唯一改测写口是 amend_values / amend_by_lot，落正式集合
  light_fast 本行更新；不设影子表、不做旁路双写；
- 每次写事务先 `BEGIN IMMEDIATE` 并在同一连接内联读 grade_svc 的
  已判态（delta_grade.status=='已判' + flow_lock_ledger 锁账）；
- 命中已判冻结：测值 hours/grade 原样不动，把拒因/拒感人/次数写回
  日晒条 reject_reason 等列，写 audit_trail(amend_rejected)，抛
  LightFrozenError（HTTP 映射 409）；
- 两名晒档员同刻争用由进程内写锁 + SQLite 立即事务 + busy_timeout
  串行化，双拒且只留一条正式记录，绝不并立两套测值镜像。
"""
from __future__ import annotations

import math
import threading
from typing import Any

from db import audit, connect, now_iso
from services import grade_svc

FROZEN_CODE = "GRADE_JUDGED_LIGHT_FROZEN"

# 进程内日晒写串行锁（跨进程争用再由 SQLite BEGIN IMMEDIATE 兜底）。
_WRITE_LOCK = threading.RLock()


class LightFrozenError(ValueError):
    """色差已判后试图回刷/新增日晒测值，被已判切流锁即刻拒回刷。"""

    def __init__(
        self,
        detail: str,
        *,
        lock: dict[str, Any] | None = None,
        item_id: int | None = None,
    ) -> None:
        super().__init__(detail)
        self.code = FROZEN_CODE
        self.lock = lock or {}
        self.item_id = item_id


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM light_fast ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM light_fast WHERE id=?", (item_id,)).fetchone()
    return dict(r) if r else None


def freeze_info(lot_no: str) -> dict[str, Any]:
    """日晒席视角的批次冻结态（委托 grade_svc 已判态权威）。"""
    return grade_svc.freeze_info(lot_no)


def _coerce_measure(key: str, raw: Any) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"日晒{('小时' if key == 'hours' else '等级')}必须是数值")
    if not math.isfinite(value):
        raise ValueError(f"日晒{('小时' if key == 'hours' else '等级')}必须是有限数值")
    if key == "hours" and value < 0:
        raise ValueError("日晒小时不能为负")
    if key == "grade" and not (0.0 <= value <= 9.0):
        raise ValueError("日晒等级应在 0–9 之间")
    return value


def _book_rejection(conn: Any, item_id: int, reason: str, actor: str, ts: str) -> None:
    """拒因写在日晒条：reject_reason/rejected_at/reject_actor/reject_count。"""
    conn.execute(
        "UPDATE light_fast SET reject_reason=?, rejected_at=?, reject_actor=?, "
        "reject_count=COALESCE(reject_count,0)+1, updated_at=? WHERE id=?",
        (reason, ts, actor or "system", ts, item_id),
    )


def _frozen_reason(lock: dict[str, Any], row: Any | None) -> str:
    measure = ""
    if row is not None:
        measure = f"；日晒条 {row['test_no']} 现行测值 hours={row['hours']} grade={row['grade']} 保持不变"
    return f"拒回刷：{lock.get('reason') or '色差已判，日晒测值冻结'}{measure}"


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", '未测')
    data.setdefault("note", '')
    data.setdefault("actor", 'system')
    if data.get("test_no") in (None, ""):
        raise ValueError("test_no不能为空")
    if data.get("lot_no") in (None, ""):
        raise ValueError("lot_no不能为空")
    if data.get("hours") in (None, ""):
        raise ValueError("hours不能为空")
    if data.get("grade") in (None, ""):
        raise ValueError("grade不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")
    data["hours"] = _coerce_measure("hours", data["hours"])
    data["grade"] = _coerce_measure("grade", data["grade"])

    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    if 'actor' in ['test_no', 'lot_no', 'hours', 'grade', 'status', 'note', 'actor', 'created_at', 'updated_at']:
        data["actor"] = actor or data.get("actor") or "system"
    cols = ['test_no', 'lot_no', 'hours', 'grade', 'status', 'note', 'actor', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    ph = ", ".join("?" for _ in cols)

    with _WRITE_LOCK:
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            # 已判批不得经新增行把「现行读数」改读新集合（堵形态乙影子双轨）
            lock = grade_svc.freeze_info(str(data["lot_no"]), conn=conn)
            ts = now_iso()
            if lock["frozen"]:
                latest = conn.execute(
                    "SELECT * FROM light_fast WHERE lot_no=? ORDER BY id DESC LIMIT 1",
                    (data["lot_no"],),
                ).fetchone()
                reason = (
                    f"拒新增：{lock['reason']}；已判批不得新增/回刷日晒正式集合记录"
                    f"（申请检测号 {data.get('test_no')}）"
                )
                reject_target = int(latest["id"]) if latest is not None else None
                if reject_target is not None:
                    _book_rejection(conn, reject_target, reason, actor, ts)
                conn.commit()
            else:
                cur = conn.execute(
                    "INSERT INTO light_fast (" + ", ".join(cols) + ") VALUES (" + ph + ")",
                    values,
                )
                conn.commit()
                item_id = int(cur.lastrowid)
                audit("light_fast", item_id, "create", "日晒牢度写入", actor)
                item = get_item(item_id)
                if not item:
                    raise ValueError("写入后读取失败")
                return item

    if reject_target is not None:
        audit("light_fast", reject_target, "create_rejected", reason, actor)
    else:
        audit("light_fast", None, "create_rejected", reason, actor)
    raise LightFrozenError(reason, lock=lock)


def amend_values(item_id: int, payload: dict[str, Any], actor: str) -> dict[str, Any]:
    """已判冻结感知的日晒测值改测写口（本行更新，正式集合单轨）。"""
    data = dict(payload or {})
    changes: dict[str, float] = {}
    if "hours" in data and data.get("hours") not in (None, ""):
        changes["hours"] = _coerce_measure("hours", data["hours"])
    if "grade" in data and data.get("grade") not in (None, ""):
        changes["grade"] = _coerce_measure("grade", data["grade"])
    if not changes:
        raise ValueError("改测须提供 hours 或 grade 测值")

    actor = actor or "system"
    with _WRITE_LOCK:
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM light_fast WHERE id=?", (item_id,)).fetchone()
            if row is None:
                raise ValueError("日晒记录不存在")
            lock = grade_svc.freeze_info(str(row["lot_no"]), conn=conn)
            ts = now_iso()
            if lock["frozen"]:
                reason = _frozen_reason(lock, row)
                _book_rejection(conn, item_id, reason, actor, ts)
                conn.commit()
            else:
                assignments: list[str] = []
                args: list[Any] = []
                old_desc: list[str] = []
                for key, new_value in changes.items():
                    assignments.append(f"{key}=?")
                    args.append(new_value)
                    old_value = row[key]
                    old_desc.append(f"{key} {old_value}->{new_value}")
                assignments.append("amend_count=COALESCE(amend_count,0)+1")
                assignments.append("updated_at=?")
                args.append(ts)
                args.append(item_id)
                conn.execute(f"UPDATE light_fast SET {', '.join(assignments)} WHERE id=?", args)
                conn.commit()
                audit(
                    "light_fast",
                    item_id,
                    "amend",
                    f"日晒改测 {row['test_no']} / {row['lot_no']}：" + "；".join(old_desc),
                    actor,
                )
                item = get_item(item_id)
                if not item:
                    raise ValueError("改测后读取失败")
                return item

    audit("light_fast", item_id, "amend_rejected", reason, actor)
    raise LightFrozenError(reason, lock=lock, item_id=item_id)


def amend_by_lot(lot_no: str, payload: dict[str, Any], actor: str) -> dict[str, Any]:
    """按批号定位现行正式日晒条后改测（读引用始终指向正式集合最新行）。"""
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM light_fast WHERE lot_no=? ORDER BY id DESC LIMIT 1", (lot_no,)
        ).fetchone()
    if row is None:
        raise ValueError(f"批次 {lot_no} 尚无日晒记录")
    return amend_values(int(row["id"]), payload, actor)


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("light_fast", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    with _WRITE_LOCK:
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            lock = grade_svc.freeze_info(str(old.get("lot_no") or ""), conn=conn)
            ts = now_iso()
            if lock["frozen"]:
                reason = (
                    f"拒改状态：{lock['reason']}；日晒条 {old.get('test_no')} "
                    f"状态 {old.get('status')} 随已判态冻结"
                )
                _book_rejection(conn, item_id, reason, actor, ts)
                conn.commit()
            else:
                conn.execute(
                    "UPDATE light_fast SET status=?, updated_at=? WHERE id=?",
                    (status, ts, item_id),
                )
                conn.commit()
                audit("light_fast", item_id, "status", transition_note("light_fast", str(old.get("status")), status), actor)
                item = get_item(item_id)
                if not item:
                    raise ValueError("记录不存在")
                return item
    audit("light_fast", item_id, "status_rejected", reason, actor)
    raise LightFrozenError(reason, lock=lock, item_id=item_id)


def search_keyword(kw: str) -> list[dict[str, Any]]:
    kw = (kw or "").strip()
    rows = list_items(500)
    if not kw:
        return rows
    return [r for r in rows if kw in "|".join(str(v) for v in r.values())]


def summarize() -> dict[str, Any]:
    rows = list_items(500)
    by: dict[str, int] = {}
    for r in rows:
        st = str(r.get("status") or "未知")
        by[st] = by.get(st, 0) + 1
    return {"title": "日晒牢度", "total": len(rows), "by_status": by}


def page_bundle() -> dict[str, Any]:
    return {
        "service": "light_svc.py",
        "title": "日晒牢度",
        "table": "light_fast",
        "summary": summarize(),
        "note": "日晒测值写口只服务本工序；色差已判即切流冻结，改测即刻拒回刷并把拒因写在日晒条；下游联读走 dye_gate.light_board 拆板。",
    }


def lot_snapshot(lot_no: str) -> dict[str, Any]:
    with connect() as conn:
        cloth = conn.execute("SELECT * FROM cloth_lot WHERE lot_no=? ORDER BY id DESC LIMIT 1", (lot_no,)).fetchone()
        recipe = conn.execute("SELECT * FROM dye_recipe WHERE lot_no=? ORDER BY id DESC LIMIT 1", (lot_no,)).fetchone()
        pad = conn.execute("SELECT * FROM pad_run WHERE lot_no=? ORDER BY id DESC LIMIT 1", (lot_no,)).fetchone()
        wash = conn.execute("SELECT * FROM wash_fast WHERE lot_no=? ORDER BY id DESC LIMIT 1", (lot_no,)).fetchone()
        rub = conn.execute("SELECT * FROM rub_fast WHERE lot_no=? ORDER BY id DESC LIMIT 1", (lot_no,)).fetchone()
        light = conn.execute("SELECT * FROM light_fast WHERE lot_no=? ORDER BY id DESC LIMIT 1", (lot_no,)).fetchone()
        grade = conn.execute("SELECT * FROM delta_grade WHERE lot_no=? ORDER BY id DESC LIMIT 1", (lot_no,)).fetchone()
        card = conn.execute("SELECT * FROM shade_card WHERE lot_no=? ORDER BY id DESC LIMIT 1", (lot_no,)).fetchone()
    return {
        "lot_no": lot_no,
        "cloth": dict(cloth) if cloth else None,
        "recipe": dict(recipe) if recipe else None,
        "pad": dict(pad) if pad else None,
        "wash": dict(wash) if wash else None,
        "rub": dict(rub) if rub else None,
        "light": dict(light) if light else None,
        "grade": dict(grade) if grade else None,
        "card": dict(card) if card else None,
    }


def loom_check_01() -> str:
    """织机值班核对 1：日晒牢度与邻工序对照。"""
    s = summarize()
    return '日晒牢度核对1 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_02() -> str:
    """织机值班核对 2：日晒牢度与邻工序对照。"""
    s = summarize()
    return '日晒牢度核对2 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_03() -> str:
    """织机值班核对 3：日晒牢度与邻工序对照。"""
    s = summarize()
    return '日晒牢度核对3 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_04() -> str:
    """织机值班核对 4：日晒牢度与邻工序对照。"""
    s = summarize()
    return '日晒牢度核对4 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_05() -> str:
    """织机值班核对 5：日晒牢度与邻工序对照。"""
    s = summarize()
    return '日晒牢度核对5 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_06() -> str:
    """织机值班核对 6：日晒牢度与邻工序对照。"""
    s = summarize()
    return '日晒牢度核对6 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_07() -> str:
    """织机值班核对 7：日晒牢度与邻工序对照。"""
    s = summarize()
    return '日晒牢度核对7 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_08() -> str:
    """织机值班核对 8：日晒牢度与邻工序对照。"""
    s = summarize()
    return '日晒牢度核对8 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_09() -> str:
    """织机值班核对 9：日晒牢度与邻工序对照。"""
    s = summarize()
    return '日晒牢度核对9 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_10() -> str:
    """织机值班核对 10：日晒牢度与邻工序对照。"""
    s = summarize()
    return '日晒牢度核对10 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_11() -> str:
    """织机值班核对 11：日晒牢度与邻工序对照。"""
    s = summarize()
    return '日晒牢度核对11 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_12() -> str:
    """织机值班核对 12：日晒牢度与邻工序对照。"""
    s = summarize()
    return '日晒牢度核对12 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_13() -> str:
    """织机值班核对 13：日晒牢度与邻工序对照。"""
    s = summarize()
    return '日晒牢度核对13 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_14() -> str:
    """织机值班核对 14：日晒牢度与邻工序对照。"""
    s = summarize()
    return '日晒牢度核对14 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_15() -> str:
    """织机值班核对 15：日晒牢度与邻工序对照。"""
    s = summarize()
    return '日晒牢度核对15 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_16() -> str:
    """织机值班核对 16：日晒牢度与邻工序对照。"""
    s = summarize()
    return '日晒牢度核对16 total=' + str(s['total']) + ' by=' + str(s['by_status'])


def loom_bundle() -> list[str]:
    return [fn() for fn in [loom_check_01, loom_check_02, loom_check_03, loom_check_04, loom_check_05, loom_check_06, loom_check_07, loom_check_08, loom_check_09, loom_check_10, loom_check_11, loom_check_12, loom_check_13, loom_check_14, loom_check_15, loom_check_16]]
