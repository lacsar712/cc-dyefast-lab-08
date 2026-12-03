# -*- coding: utf-8 -*-
"""f08 红测甲（失败测甲）。

场景：LOT-靛蓝07 色差 DG-01 已是「已判 / A级」，日晒 LT-01 测值
20h / grade 4.0 必须冻结。日晒席经改测写口抬高等值（4.0 -> 5.5）必须
即刻被切流锁拒回刷：现行测值不变、拒因写在日晒条、色差保持已判、
审计留痕。

形态约定（工程形态甲，禁旁路影子双写）：
- 唯一正式日晒集合为 light_fast；改测走 light_svc.amend_values；
- 已判态权威在 grade_svc（delta_grade.status=='已判'），锁事件入
  flow_lock_ledger 染程切流账册；
- 拒绝类型 light_svc.LightFrozenError（code=GRADE_JUDGED_LIGHT_FROZEN），
  HTTP 映射 409。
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

LOT = "LOT-靛蓝07"
LIGHT_TEST_NO = "LT-01"


@pytest.fixture()
def df_db(tmp_path, monkeypatch):
    """每个用例独立 SQLite 库（补丁 db 模块全局，connect 调用时生效）。"""
    monkeypatch.setenv("DYEFAST_DATA", str(tmp_path))
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "dyefast.sqlite3")
    db.ensure_db()
    seed_data()
    return tmp_path


def _indigo_light() -> dict:
    return next(r for r in light_svc.list_items() if r["test_no"] == LIGHT_TEST_NO)


def _session_cookie(username: str = "dispatcher", role: str = "dispatcher") -> str:
    from session_util import _ser

    token = _ser.dumps({"user": {"username": username, "role": role, "label": username}})
    return f"dyefast_session={token}"


def test_a1_judged_amend_is_rejected_and_value_never_rises(df_db):
    light = _indigo_light()
    assert light["hours"] == 20.0
    assert light["grade"] == 4.0
    grade = dye_gate.latest_grade(LOT)
    assert grade["status"] == "已判" and grade["rank"] == "A级"

    # 晒档员甲先标色差已判（种子已判），再尝试把日晒等级 4.0 改成 5.5
    with pytest.raises(light_svc.LightFrozenError) as excinfo:
        light_svc.amend_values(light["id"], {"hours": 20.0, "grade": 5.5}, "晒档员甲")

    err = excinfo.value
    assert err.code == "GRADE_JUDGED_LIGHT_FROZEN"
    assert err.lock["frozen"] is True
    assert err.lock["judged"] is True
    assert err.lock["grade_no"] == "DG-01"
    assert "已判" in str(err)
    assert "日晒" in str(err)

    # 收口核 1：日晒测值不变更（不得上涨）
    after = light_svc.get_item(light["id"])
    assert after["hours"] == 20.0
    assert after["grade"] == 4.0

    # 收口核 2：拒因写在日晒条
    assert after["reject_reason"]
    assert "已判" in after["reject_reason"]
    assert after["reject_actor"] == "晒档员甲"
    assert int(after["reject_count"]) == 1
    assert after["rejected_at"]

    # 收口核 3：色差保持已判
    assert grade_svc.get_item(grade["id"])["status"] == "已判"

    # 账实联剔：拒回刷须有审计账
    audits = db.recent_audit(50)
    rej = [
        a for a in audits
        if a["entity"] == "light_fast"
        and a["action"] == "amend_rejected"
        and a["entity_id"] == light["id"]
        and a["actor"] == "晒档员甲"
    ]
    assert rej, "已判改测被拒必须写入 audit_trail"


def test_a2_creating_shadow_light_row_for_judged_lot_is_blocked(df_db):
    """防形态乙：已判后不得借新增行把'现行读数'改读新集合（影子双轨）。"""
    with pytest.raises(light_svc.LightFrozenError):
        light_svc.create_item(
            {
                "test_no": "LT-STEAL-A",
                "lot_no": LOT,
                "hours": 20.0,
                "grade": 5.9,
                "status": "达标",
                "note": "偷改",
            },
            "晒档员甲",
        )

    lot_rows = [r for r in light_svc.list_items() if r["lot_no"] == LOT]
    assert len(lot_rows) == 1
    assert lot_rows[0]["test_no"] == LIGHT_TEST_NO
    assert lot_rows[0]["grade"] == 4.0
    # 拒因落到原日晒条而非新影子行
    assert light_svc.get_item(lot_rows[0]["id"])["reject_reason"]


def test_a3_amend_still_allowed_when_grade_not_judged(df_db):
    """边界：日晒席只挡已判改测；待判批的测值改测口保持可写。"""
    item = light_svc.create_item(
        {
            "test_no": "LT-FREE-1",
            "lot_no": "LOT-待判灯测09",
            "hours": 12.0,
            "grade": 3.0,
            "status": "未测",
            "note": "",
        },
        "晒档员丙",
    )
    out = light_svc.amend_values(item["id"], {"grade": 3.5}, "晒档员丙")
    assert out["grade"] == 3.5
    assert int(out["amend_count"]) == 1

    # 待判批经判级口置已判后，同一写口随即冻结
    g = grade_svc.create_item(
        {
            "grade_no": "DG-FREE-1",
            "lot_no": "LOT-待判灯测09",
            "de_cmc": 1.1,
            "rank": "B级",
            "status": "待判",
        },
        "判级员",
    )
    grade_svc.update_status(g["id"], "已判", "判级员")
    with pytest.raises(light_svc.LightFrozenError):
        light_svc.amend_values(item["id"], {"grade": 4.0}, "晒档员丙")
    assert light_svc.get_item(item["id"])["grade"] == 3.5


def test_a4_http_amend_route_maps_freeze_to_409(df_db):
    pytest.importorskip("falcon.testing")
    from falcon.testing import TestClient
    from app_factory import create_app

    client = TestClient(create_app())
    light = _indigo_light()
    resp = client.simulate_post(
        f"/api/lights/{light['id']}/amend",
        json={"hours": 20.0, "grade": 5.5},
        headers={"Cookie": _session_cookie()},
    )
    assert resp.status_code == 409, resp.text
    body = resp.json
    assert body["code"] == "GRADE_JUDGED_LIGHT_FROZEN"
    assert "已判" in body["detail"]
    after = light_svc.get_item(light["id"])
    assert after["grade"] == 4.0
    assert after["reject_reason"]
