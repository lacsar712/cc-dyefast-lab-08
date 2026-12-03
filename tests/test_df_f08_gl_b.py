# -*- coding: utf-8 -*-
"""f08 红测乙（失败测乙）。

场景：日晒齐套灯 / 联读拆板不得把「色差已判」批的日晒条涂成可改测。
dye_gate 联读总览必须把日晒读引用拆成两份：
  - board["frozen"]：色差已判 -> 灯态 locked，editable=False；
  - board["editable"]：色差未判/无判级 -> 齐套灯按实测状态给 green/amber/red，
    editable=True。
已判冻结与可改测不得并成同一行引用。grade_svc 是已判态与切流账册的权威。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
from seed import seed_data  # noqa: E402
from services import dye_gate, grade_svc, light_svc  # noqa: E402

LOT_INDIGO = "LOT-靛蓝07"
LOT_AUTUMN = "LOT-秋香03"
LOT_LAMP = "LOT-灯测09"


@pytest.fixture()
def df_db(tmp_path, monkeypatch):
    monkeypatch.setenv("DYEFAST_DATA", str(tmp_path))
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "dyefast.sqlite3")
    db.ensure_db()
    seed_data()
    return tmp_path


def _cookie() -> str:
    from session_util import _ser

    token = _ser.dumps({"user": {"username": "dispatcher", "role": "dispatcher", "label": "调度"}})
    return f"dyefast_session={token}"


def test_b1_board_puts_both_judged_lots_in_frozen_not_editable(df_db):
    board = dye_gate.light_board()

    frozen = {e["lot_no"]: e for e in board["frozen"]}
    editable = {e["lot_no"]: e for e in board["editable"]}

    # LOT-靛蓝07：DG-01 已判 A级 + LT-01 20h/4.0 达标
    assert LOT_INDIGO in frozen
    assert LOT_INDIGO not in editable
    entry = frozen[LOT_INDIGO]
    assert entry["frozen"] is True
    assert entry["editable"] is False
    assert entry["lamp"]["lamp"] == "frozen"
    assert entry["lamp"]["tone"] == "locked"
    assert entry["lamp"]["editable"] is False
    assert entry["light"]["test_no"] == "LT-01"
    assert entry["light"]["grade"] == 4.0
    assert entry["lock"]["frozen"] is True
    assert entry["lock"]["grade_no"] == "DG-01"
    assert "已判" in entry["lamp"]["label"]

    # LOT-秋香03：DG-02 已判（退染）同样冻结，不能因退染而漏锁
    assert LOT_AUTUMN in frozen
    assert LOT_AUTUMN not in editable

    # 拆板计数自洽，且两份引用互不重叠（不得并成一行）
    assert board["counts"]["frozen"] == len(board["frozen"])
    assert board["counts"]["editable"] == len(board["editable"])
    assert set(frozen).isdisjoint(editable)
    assert board["counts"]["total"] == len(board["frozen"]) + len(board["editable"])


def test_b2_pending_grade_lamp_is_editable_then_judgement_flips_to_locked(df_db):
    light = light_svc.create_item(
        {
            "test_no": "LT-LAMP-1",
            "lot_no": LOT_LAMP,
            "hours": 20.0,
            "grade": 3.0,
            "status": "未测",
            "note": "",
        },
        "晒档员乙",
    )

    board = dye_gate.light_board()
    entry = next(e for e in board["editable"] if e["lot_no"] == LOT_LAMP)
    assert entry["editable"] is True
    assert entry["lamp"]["tone"] == "amber"
    assert entry["lamp"]["editable"] is True
    assert entry["light"]["id"] == light["id"]

    grade = grade_svc.create_item(
        {
            "grade_no": "DG-LAMP-1",
            "lot_no": LOT_LAMP,
            "de_cmc": 1.6,
            "rank": "B级",
            "status": "待判",
        },
        "判级员",
    )
    board = dye_gate.light_board()
    entry = next(e for e in board["editable"] if e["lot_no"] == LOT_LAMP)
    assert entry["lamp"]["editable"] is True  # 待判仍是可改测

    # 判级条置已判 -> 齐套灯必须翻成冻结，账册留锁
    grade_svc.update_status(grade["id"], "已判", "判级员")
    board = dye_gate.light_board()
    assert not [e for e in board["editable"] if e["lot_no"] == LOT_LAMP]
    frozen_entry = next(e for e in board["frozen"] if e["lot_no"] == LOT_LAMP)
    assert frozen_entry["editable"] is False
    assert frozen_entry["lamp"]["tone"] == "locked"

    ledger = grade_svc.lock_ledger_entries(LOT_LAMP)
    assert ledger, "已判切流锁必须捺入染程切流账册"
    assert ledger[0]["state"] == "LOCKED"
    assert ledger[0]["lock_kind"] == grade_svc.LOCK_KIND_LIGHT_FREEZE
    assert ledger[0]["ref_no"] == "DG-LAMP-1"
    assert ledger[0]["actor"] == "判级员"


def test_b3_snapshot_light_lock_agrees_with_grade_bar_and_light_reading(df_db):
    snap = dye_gate.snapshot(LOT_INDIGO)
    assert snap["grade"]["status"] == "已判"
    assert snap["light"]["test_no"] == "LT-01"
    assert snap["light"]["grade"] == 4.0

    lock_ref = snap["light_lock"]
    assert lock_ref["frozen"] is True
    assert lock_ref["editable"] is False
    assert lock_ref["lamp"]["tone"] == "locked"
    # 只读联读的达标语义不得被冻结改造破坏（判级条与日晒条对得上）
    assert dye_gate.light_ok(LOT_INDIGO) is True
    assert dye_gate.grade_pass(LOT_INDIGO) is True
    seal = dye_gate.can_seal_card(LOT_INDIGO)
    assert seal["ok"] is True


def test_b4_http_light_board_route_serves_split_references(df_db):
    pytest.importorskip("falcon.testing")
    from falcon.testing import TestClient
    from app_factory import create_app

    client = TestClient(create_app())
    resp = client.simulate_get("/api/dye/light-board", headers={"Cookie": _cookie()})
    assert resp.status_code == 200, resp.text
    body = resp.json
    indigo = next(e for e in body["frozen"] if e["lot_no"] == LOT_INDIGO)
    assert indigo["editable"] is False
    assert indigo["lamp"]["tone"] == "locked"
    assert not [e for e in body["editable"] if e["lot_no"] == LOT_INDIGO]
