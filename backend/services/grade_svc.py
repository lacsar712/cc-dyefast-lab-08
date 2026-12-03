# -*- coding: utf-8 -*-
"""色牢度染厂台 · 色差判级（纺织印染主链，非冷链/坞检/矿样同骨）。

f08 定边（工程形态甲）：delta_grade.status=='已判' 是 LOT 级「色差已判
切流锁」的唯一权威态；判级置已判时把锁捺进 flow_lock_ledger 染程切流
账册。日晒写口（light_svc）在同一立即事务内联读本态，命中即拒回刷。
本服务不写日晒测值，也不设旁路影子轨。
"""
from __future__ import annotations

from typing import Any

from db import audit, connect, now_iso

LOCK_KIND_LIGHT_FREEZE = "GRADE_JUDGED_LIGHT_FROZEN"
LOCK_STAGE_GRADE = "色差判级"

FREEZE_REASON = (
    "色差已判，已判切流锁捺入染程账册：该批日晒测值冻结，禁止改测回刷"
)


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM delta_grade ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM delta_grade WHERE id=?", (item_id,)).fetchone()
    return dict(r) if r else None


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", '待判')
    data.setdefault("note", '')
    data.setdefault("actor", 'system')
    data.setdefault("rank", '待定')
    if data.get("grade_no") in (None, ""):
        raise ValueError("grade_no不能为空")
    if data.get("lot_no") in (None, ""):
        raise ValueError("lot_no不能为空")
    if data.get("de_cmc") in (None, ""):
        raise ValueError("de_cmc不能为空")
    if data.get("rank") in (None, ""):
        raise ValueError("rank不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")
    data["de_cmc"] = float(data["de_cmc"])

    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    if 'actor' in ['grade_no', 'lot_no', 'de_cmc', 'rank', 'status', 'note', 'actor', 'created_at', 'updated_at']:
        data["actor"] = actor or data.get("actor") or "system"
    cols = ['grade_no', 'lot_no', 'de_cmc', 'rank', 'status', 'note', 'actor', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    ph = ", ".join("?" for _ in cols)
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO delta_grade (" + ", ".join(cols) + ") VALUES (" + ph + ")",
            values,
        )
        conn.commit()
        item_id = int(cur.lastrowid)
    audit("delta_grade", item_id, "create", "色差判级写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("delta_grade", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    with connect() as conn:
        conn.execute(
            "UPDATE delta_grade SET status=?, updated_at=? WHERE id=?",
            (status, now_iso(), item_id),
        )
        if status == "已判":
            # 已判切流锁捺进染程切流账册（append-only 账册，每次落判留锁痕）
            conn.execute(
                "INSERT INTO flow_lock_ledger"
                "(lot_no, stage, lock_kind, ref_no, state, reason, actor, created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (
                    str(old.get("lot_no") or ""),
                    LOCK_STAGE_GRADE,
                    LOCK_KIND_LIGHT_FREEZE,
                    str(old.get("grade_no") or ""),
                    "LOCKED",
                    f"色差判级 {old.get('grade_no')} 置已判（{old.get('rank') or '待定'}）；"
                    "已判切流锁生效，日晒测值冻结禁改",
                    actor or "system",
                    now_iso(),
                ),
            )
        conn.commit()
    audit("delta_grade", item_id, "status", transition_note("delta_grade", str(old.get("status")), status), actor)
    if status == "已判":
        audit(
            "flow_lock_ledger",
            item_id,
            "grade_lock",
            f"已判切流锁落账：lot={old.get('lot_no')} grade_no={old.get('grade_no')} -> 日晒改测拒回刷",
            actor,
        )
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


# ---------------------------------------------------------------------------
# f08 · 已判切流锁：grade_svc 是已判态权威，供 light_svc 写口与 dye_gate 联读
# ---------------------------------------------------------------------------

def _grade_row(conn: Any, lot_no: str) -> Any:
    return conn.execute(
        "SELECT * FROM delta_grade WHERE lot_no=? ORDER BY id DESC LIMIT 1",
        (lot_no,),
    ).fetchone()


def latest_lock_ledger(lot_no: str, conn: Any | None = None) -> dict[str, Any] | None:
    sql = "SELECT * FROM flow_lock_ledger WHERE lot_no=? ORDER BY id DESC LIMIT 1"
    if conn is not None:
        r = conn.execute(sql, (lot_no,)).fetchone()
        return dict(r) if r else None
    with connect() as c:
        r = c.execute(sql, (lot_no,)).fetchone()
        return dict(r) if r else None


def lock_ledger_entries(lot_no: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        if lot_no:
            rows = conn.execute(
                "SELECT * FROM flow_lock_ledger WHERE lot_no=? ORDER BY id DESC LIMIT ?",
                (lot_no, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM flow_lock_ledger ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
    return [dict(r) for r in rows]


def freeze_info(lot_no: str, conn: Any | None = None) -> dict[str, Any]:
    """该批色差已判切流锁状态（写口事务内可传入同一 conn 保证联读原子）。"""
    if conn is not None:
        g = _grade_row(conn, lot_no)
        ledger = latest_lock_ledger(lot_no, conn=conn)
    else:
        with connect() as c:
            g = _grade_row(c, lot_no)
            ledger = latest_lock_ledger(lot_no, conn=c)
    frozen = bool(g is not None and g["status"] == "已判")
    grade_no = g["grade_no"] if g is not None else None
    rank = g["rank"] if g is not None else None
    return {
        "lot_no": lot_no,
        "frozen": frozen,
        "judged": frozen,
        "lock_kind": LOCK_KIND_LIGHT_FREEZE if frozen else None,
        "grade_id": g["id"] if g is not None else None,
        "grade_no": grade_no,
        "rank": rank,
        "status": g["status"] if g is not None else None,
        "ledger_id": ledger["id"] if ledger else None,
        "reason": (
            f"批次 {lot_no} 色差判级 {grade_no} 已判（{rank or '待定'}），{FREEZE_REASON}"
            if frozen
            else f"批次 {lot_no} 色差尚未已判，日晒测值不在冻结态，可改测"
        ),
    }


def is_judged(lot_no: str, conn: Any | None = None) -> bool:
    return bool(freeze_info(lot_no, conn=conn)["frozen"])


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
    return {"title": "色差判级", "total": len(rows), "by_status": by}


def page_bundle() -> dict[str, Any]:
    return {
        "service": "grade_svc.py",
        "title": "色差判级",
        "table": "delta_grade",
        "summary": summarize(),
        "note": "色差判级写口只服务本工序；已判即落切流锁，日晒改测须被拒；下游可读须走 dye_gate 联读。",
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
    """织机值班核对 1：色差判级与邻工序对照。"""
    s = summarize()
    return '色差判级核对1 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_02() -> str:
    """织机值班核对 2：色差判级与邻工序对照。"""
    s = summarize()
    return '色差判级核对2 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_03() -> str:
    """织机值班核对 3：色差判级与邻工序对照。"""
    s = summarize()
    return '色差判级核对3 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_04() -> str:
    """织机值班核对 4：色差判级与邻工序对照。"""
    s = summarize()
    return '色差判级核对4 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_05() -> str:
    """织机值班核对 5：色差判级与邻工序对照。"""
    s = summarize()
    return '色差判级核对5 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_06() -> str:
    """织机值班核对 6：色差判级与邻工序对照。"""
    s = summarize()
    return '色差判级核对6 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_07() -> str:
    """织机值班核对 7：色差判级与邻工序对照。"""
    s = summarize()
    return '色差判级核对7 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_08() -> str:
    """织机值班核对 8：色差判级与邻工序对照。"""
    s = summarize()
    return '色差判级核对8 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_09() -> str:
    """织机值班核对 9：色差判级与邻工序对照。"""
    s = summarize()
    return '色差判级核对9 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_10() -> str:
    """织机值班核对 10：色差判级与邻工序对照。"""
    s = summarize()
    return '色差判级核对10 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_11() -> str:
    """织机值班核对 11：色差判级与邻工序对照。"""
    s = summarize()
    return '色差判级核对11 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_12() -> str:
    """织机值班核对 12：色差判级与邻工序对照。"""
    s = summarize()
    return '色差判级核对12 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_13() -> str:
    """织机值班核对 13：色差判级与邻工序对照。"""
    s = summarize()
    return '色差判级核对13 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_14() -> str:
    """织机值班核对 14：色差判级与邻工序对照。"""
    s = summarize()
    return '色差判级核对14 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_15() -> str:
    """织机值班核对 15：色差判级与邻工序对照。"""
    s = summarize()
    return '色差判级核对15 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def loom_check_16() -> str:
    """织机值班核对 16：色差判级与邻工序对照。"""
    s = summarize()
    return '色差判级核对16 total=' + str(s['total']) + ' by=' + str(s['by_status'])


def loom_bundle() -> list[str]:
    return [fn() for fn in [loom_check_01, loom_check_02, loom_check_03, loom_check_04, loom_check_05, loom_check_06, loom_check_07, loom_check_08, loom_check_09, loom_check_10, loom_check_11, loom_check_12, loom_check_13, loom_check_14, loom_check_15, loom_check_16]]
