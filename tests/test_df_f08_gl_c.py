# -*- coding: utf-8 -*-
"""f08 红测丙（争用失败测）。

场景：同一已判批 LOT-靛蓝07 的 LT-01，两名晒档员（晒档员甲/乙）同刻
并发改测，各自携带不同的上涨测值（5.2 / 5.8）。修复前两条写口都成功，
会在正式集合里留下两套测值镜像。

收口要求：
- 两次改测都被已判切流锁拒绝（LightFrozenError），无一成功；
- LT-01 现行测值保持 20h / 4.0，不得上涨；
- light_fast 中该批只有一条正式记录（无影子行、无并立两套）；
- 日晒条 reject_count=2，audit_trail 留下两条 amend_rejected（账实联剔）。

HTTP 双会话级复现/核验由 scripts/race_df_gradelight_08.py 承担
（两个独立登录会话 + 双请求同刻发出）。
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
from seed import seed_data  # noqa: E402
from services import light_svc  # noqa: E402

LOT = "LOT-靛蓝07"
LIGHT_TEST_NO = "LT-01"


@pytest.fixture()
def df_db(tmp_path, monkeypatch):
    monkeypatch.setenv("DYEFAST_DATA", str(tmp_path))
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "dyefast.sqlite3")
    db.ensure_db()
    seed_data()
    return tmp_path


def test_c1_two_clerks_concurrent_amend_both_refused_no_dual_mirror(df_db):
    light = next(r for r in light_svc.list_items() if r["test_no"] == LIGHT_TEST_NO)
    item_id = light["id"]
    assert light["grade"] == 4.0

    barrier = threading.Barrier(2)
    outcomes: dict[str, tuple[str, object]] = {}

    def worker(name: str, new_grade: float) -> None:
        # 栅栏保证两个线程在同一刻进入写口，最大化争用窗口
        barrier.wait(timeout=10)
        try:
            light_svc.amend_values(item_id, {"hours": 20.0, "grade": new_grade}, f"晒档员{name}")
            outcomes[name] = ("ok", new_grade)
        except light_svc.LightFrozenError as exc:
            outcomes[name] = ("frozen", str(exc))
        except Exception as exc:  # noqa: BLE001 - 争用下任何其他异常都算失败
            outcomes[name] = ("error", f"{type(exc).__name__}: {exc}")

    threads = [
        threading.Thread(target=worker, args=("甲", 5.2), name="light-clerk-a"),
        threading.Thread(target=worker, args=("乙", 5.8), name="light-clerk-b"),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
        assert not t.is_alive(), "并发改测线程超时未结束"

    # 双成（修复前症状）必须消失：两人都被锁拒
    assert outcomes.get("甲", ("missing",))[0] == "frozen", outcomes
    assert outcomes.get("乙", ("missing",))[0] == "frozen", outcomes

    # 现行测值原样不动（5.2/5.8 均不得落库）
    after = light_svc.get_item(item_id)
    assert after["hours"] == 20.0
    assert after["grade"] == 4.0

    # 该批正式集合仍只有 LT-01 一条，禁止并立两套测值镜像
    lot_rows = [r for r in light_svc.list_items() if r["lot_no"] == LOT]
    assert len(lot_rows) == 1, [ (r["test_no"], r["grade"]) for r in lot_rows ]
    assert lot_rows[0]["id"] == item_id
    assert lot_rows[0]["test_no"] == LIGHT_TEST_NO

    # 两次拒回刷都记在日晒条计数上
    assert int(after["reject_count"]) == 2
    assert after["reject_reason"]

    # 审计账两套拒痕与两名晒档员一一对应（账实联剔）
    audits = db.recent_audit(100)
    rejected = [
        a for a in audits
        if a["entity"] == "light_fast"
        and a["entity_id"] == item_id
        and a["action"] == "amend_rejected"
    ]
    actors = {a["actor"] for a in rejected}
    assert {"晒档员甲", "晒档员乙"} <= actors, rejected
    assert len(rejected) >= 2


def test_c2_concurrent_amend_by_lot_resolves_single_canonical_row(df_db):
    """按批号改测的并发入口同样落到唯一正式行，不产生镜像。"""
    barrier = threading.Barrier(2)
    errors: list[str] = []

    def worker(name: str, grade: float) -> None:
        barrier.wait(timeout=10)
        try:
            light_svc.amend_by_lot(LOT, {"grade": grade}, f"晒档员{name}")
            errors.append(f"{name}:unexpected-success")
        except light_svc.LightFrozenError:
            errors.append(f"{name}:frozen")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}:{type(exc).__name__}")

    threads = [threading.Thread(target=worker, args=("甲", 4.9)),
               threading.Thread(target=worker, args=("乙", 4.7))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    assert set(errors) == {"甲:frozen", "乙:frozen"}, errors
    rows = [r for r in light_svc.list_items() if r["lot_no"] == LOT]
    assert len(rows) == 1 and rows[0]["grade"] == 4.0
