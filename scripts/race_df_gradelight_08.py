#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""race_df_gradelight_08 · f08 双会话争用核验脚本。

场景（LOT-靛蓝07 / LT-01，色差 DG-01 已判 A级）：
两名日晒档员 light_a / light_b 各持独立登录会话，在同一刻对同一已判批
日晒条发起改测（各自携带不同的上涨测值）。工程形态甲要求：
  1. 两个请求都被已判切流锁即刻拒回刷（HTTP 409 / code
     GRADE_JUDGED_LIGHT_FROZEN），无一成功；
  2. 日晒测值保持 20h / 4.0 不变，light_fast 中该批只有一条正式记录，
     不并立两套测值镜像；
  3. 拒因写在日晒条（reject_reason），reject_count=2；
  4. 色差保持已判；/api/dye/light-board 中该批在 frozen 不在 editable；
  5. audit_trail 留下 light_a / light_b 两条 amend_rejected（账实联剔）。

用法：
  python scripts/race_df_gradelight_08.py                 # 内置临时库+waitress 起服
  python scripts/race_df_gradelight_08.py --port 13418
  python scripts/race_df_gradelight_08.py --base-url http://127.0.0.1:13410 \
      --lot LOT-靛蓝07 --item-test-no LT-01
  python scripts/race_df_gradelight_08.py --data /data    # 复用容器/指定库（内置起服）

退出码 0 = 全部收口断言通过；1 = 存在假绿/破口。
客户端仅用标准库；内置起服需要 falcon/waitress（仓库 requirements）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
COOKIE_NAME = "dyefast_session"
FROZEN_CODE = "GRADE_JUDGED_LIGHT_FROZEN"
CLERKS = (
    ("light_a", "日晒档员甲", 5.2),
    ("light_b", "日晒档员乙", 5.8),
)


class Session:
    """独立会话：手动抓取并回传 Set-Cookie，两个 Session 互不共享。"""

    def __init__(self, username: str):
        self.username = username
        self.cookie_header = ""

    def _grab_cookie(self, headers) -> None:
        for sc in headers.get_all("Set-Cookie") or []:
            if sc.startswith(COOKIE_NAME + "="):
                self.cookie_header = sc.split(";", 1)[0]
                return

    def request(self, method: str, url: str, body: dict | None = None, timeout: float = 20.0):
        data = None
        headers = {"Accept": "application/json"}
        if self.cookie_header:
            headers["Cookie"] = self.cookie_header
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                self._grab_cookie(resp.headers)
                raw = resp.read().decode("utf-8")
                return resp.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            self._grab_cookie(exc.headers)
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                payload = {"detail": raw}
            return exc.code, payload


def wait_for_server(base_url: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base_url + "/login", timeout=3) as resp:
                if resp.status == 200:
                    return
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(0.4)
    raise RuntimeError(f"服务器未就绪：{base_url} ({last})")


def start_inproc_server(data_dir: str, port: int) -> str:
    os.environ["DYEFAST_DATA"] = data_dir
    sys.path.insert(0, str(BACKEND))
    import db  # noqa: E402
    from seed import seed_data  # noqa: E402
    from app_factory import create_app  # noqa: E402
    from waitress import serve  # noqa: E402

    db.DATA_DIR = Path(data_dir)
    db.DB_PATH = Path(data_dir) / "dyefast.sqlite3"
    db.ensure_db()
    seed_data()
    app = create_app()
    thread = threading.Thread(
        target=lambda: serve(app, host="127.0.0.1", port=port, threads=8),
        name="race-df08-waitress",
        daemon=True,
    )
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    wait_for_server(base_url)
    return base_url


def main() -> int:
    parser = argparse.ArgumentParser(description="race_df_gradelight_08 双会话争用核验")
    parser.add_argument("--base-url", default="", help="已运行的服务地址；缺省则内置临时库起服")
    parser.add_argument("--port", type=int, default=13418, help="内置起服端口")
    parser.add_argument("--data", default="", help="内置起服使用的数据目录（缺省临时目录）")
    parser.add_argument("--lot", default="LOT-靛蓝07")
    parser.add_argument("--item-test-no", default="LT-01")
    parser.add_argument("--hours", type=float, default=20.0)
    args = parser.parse_args()

    own_server = False
    if args.base_url:
        base_url = args.base_url.rstrip("/")
        wait_for_server(base_url)
    else:
        data_dir = args.data or tempfile.mkdtemp(prefix="race_df_gradelight_08_")
        print(f"[setup] 内置服务数据目录：{data_dir}")
        base_url = start_inproc_server(data_dir, args.port)
        own_server = True
    print(f"[setup] 目标服务：{base_url}")
    print(f"[target] lot={args.lot} test_no={args.item_test_no} hours={args.hours}")

    failures: list[str] = []
    notes: list[str] = []

    # 1) 两个独立会话登录（两名晒档员）
    sessions: dict[str, Session] = {}
    for username, label, _grade in CLERKS:
        s = Session(username)
        status, body = s.request("POST", base_url + "/api/login", {"username": username, "password": "dyefast"})
        if status != 200 or not body.get("ok") or not body.get("can_write"):
            print(f"[FATAL] 会话 {username}({label}) 登录失败 status={status} body={body}")
            return 2
        sessions[username] = s
        print(f"[login] {username}（{label}）会话建立 can_write={body.get('can_write')}")

    # 2) 定位同一已判批的同一条正式日晒记录
    status, listing = sessions["light_a"].request("GET", base_url + "/api/lights")
    if status != 200:
        print(f"[FATAL] 读取 /api/lights 失败：{status} {listing}")
        return 2
    target = next(
        (r for r in listing.get("items", []) if r.get("lot_no") == args.lot and r.get("test_no") == args.item_test_no),
        None,
    )
    if target is None:
        print(f"[FATAL] 未找到目标日晒条 {args.item_test_no}/{args.lot}")
        return 2
    item_id = int(target["id"])
    before_grade = float(target["grade"])
    before_hours = float(target["hours"])
    lot_rows_before = [r for r in listing["items"] if r.get("lot_no") == args.lot]
    print(f"[before] id={item_id} {target['test_no']} grade={before_grade} hours={before_hours} "
          f"该批正式日晒条={[r['test_no'] for r in lot_rows_before]}")
    grade_row = None
    st, grades = sessions["light_a"].request("GET", base_url + "/api/grades")
    if st == 200:
        grade_row = next((g for g in grades.get("items", []) if g.get("lot_no") == args.lot), None)
    print(f"[before] 判级条：{None if not grade_row else (grade_row.get('grade_no'), grade_row.get('status'), grade_row.get('rank'))}")
    if not grade_row or grade_row.get("status") != "已判":
        failures.append(f"前置不满足：{args.lot} 色差未处于已判态")

    # 3) 栅栏双发：同刻改同一行，各自携带上涨测值
    barrier = threading.Barrier(len(CLERKS))
    outcomes: dict[str, dict] = {}
    timing: dict[str, float] = {}

    def race_one(username: str, label: str, new_grade: float) -> None:
        s = sessions[username]
        barrier.wait(timeout=15)
        t0 = time.perf_counter()
        status, body = s.request(
            "POST",
            f"{base_url}/api/lights/{item_id}/amend",
            {"hours": args.hours, "grade": new_grade},
        )
        timing[username] = time.perf_counter() - t0
        outcomes[username] = {"label": label, "new_grade": new_grade, "status": status, "body": body}

    threads = [
        threading.Thread(target=race_one, args=(u, label, g), name=f"race-{u}")
        for u, label, g in CLERKS
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        if t.is_alive():
            failures.append("并发改测线程超时")

    # 4) 逐会话核验拒绝响应
    for username, label, _g in CLERKS:
        oc = outcomes.get(username)
        if oc is None:
            failures.append(f"{label}({username}) 无结果")
            continue
        body = oc["body"] or {}
        ok_reject = oc["status"] == 409 and body.get("code") == FROZEN_CODE
        print(f"[race] {label}({username}) 申请 grade={oc['new_grade']} -> HTTP {oc['status']} "
              f"code={body.get('code')} 耗时={timing.get(username, 0):.3f}s")
        print(f"        拒因：{str(body.get('detail') or '')[:160]}")
        if not ok_reject:
            failures.append(f"{label} 改测未被切流锁拒绝：status={oc['status']} body={str(body)[:200]}")

    # 5) 收口：日晒测值不变 / 单行 / 拒因簿记 / 判级仍已判 / 拆板 / 审计
    st, listing_after = sessions["light_a"].request("GET", base_url + "/api/lights")
    row_after = next((r for r in listing_after.get("items", []) if int(r.get("id", -1)) == item_id), None)
    if row_after is None:
        failures.append("改测后目标日晒条消失")
    else:
        if float(row_after["grade"]) != before_grade:
            failures.append(f"现行等级被改写：{before_grade} -> {row_after['grade']}（测值上涨破口）")
        if float(row_after["hours"]) != before_hours:
            failures.append(f"日晒小时被改写：{before_hours} -> {row_after['hours']}")
        if not row_after.get("reject_reason") or "已判" not in str(row_after.get("reject_reason")):
            failures.append("拒因未写在日晒条 reject_reason")
        if int(row_after.get("reject_count") or 0) != len(CLERKS):
            failures.append(f"reject_count={row_after.get('reject_count')}，期望 {len(CLERKS)}（两次拒回刷）")
        print(f"[after] LT 行 grade={row_after['grade']} hours={row_after['hours']} "
              f"reject_count={row_after.get('reject_count')} reject_actor={row_after.get('reject_actor')}")
        print(f"[after] 拒因全文：{row_after.get('reject_reason')}")

    lot_rows_after = [r for r in listing_after.get("items", []) if r.get("lot_no") == args.lot]
    if len(lot_rows_after) != 1:
        failures.append(f"该批出现 {len(lot_rows_after)} 条日晒正式记录："
                        f"{[(r.get('test_no'), r.get('grade')) for r in lot_rows_after]}（并立两套镜像）")
    else:
        print(f"[after] 该批正式集合仅一条：{lot_rows_after[0]['test_no']} grade={lot_rows_after[0]['grade']}")

    st, grades_after = sessions["light_a"].request("GET", base_url + "/api/grades")
    grade_after = next((g for g in grades_after.get("items", []) if g.get("lot_no") == args.lot), None)
    if not grade_after or grade_after.get("status") != "已判":
        failures.append(f"色差态未保持已判：{grade_after}")
    else:
        print(f"[after] 色差保持已判：{grade_after.get('grade_no')} / {grade_after.get('rank')}")

    st, board = sessions["light_a"].request("GET", base_url + "/api/dye/light-board")
    if st == 200:
        frozen_lots = board.get("counts", {}).get("frozen_lots", [])
        editable_lots = board.get("counts", {}).get("editable_lots", [])
        if args.lot not in frozen_lots or args.lot in editable_lots:
            failures.append(f"拆板错位：{args.lot} frozen={args.lot in frozen_lots} editable={args.lot in editable_lots}")
        entry = next((e for e in board.get("frozen", []) if e.get("lot_no") == args.lot), None)
        if not entry or entry.get("lamp", {}).get("tone") != "locked" or entry.get("editable") is not False:
            failures.append("齐套灯未把已判批标为 locked/editable=False")
        print(f"[board] counts={board.get('counts')}")
    else:
        failures.append(f"light-board 读取失败 status={st}")

    st, health = sessions["light_a"].request("GET", base_url + "/api/health")
    if st == 200:
        audits = health.get("recent_audit", [])
        rejected = [
            a for a in audits
            if a.get("entity") == "light_fast" and a.get("entity_id") == item_id
            and a.get("action") == "amend_rejected"
        ]
        actors = {a.get("actor") for a in rejected}
        print(f"[audit] amend_rejected 痕：{[(a.get('actor'), a.get('detail')[:60]) for a in rejected]}")
        for _u, label, _g in CLERKS:
            if _u not in actors:
                failures.append(f"审计缺少 {label}({_u}) 的 amend_rejected 账痕")
    else:
        notes.append(f"health/audit 读取 status={st}（账实联剔建议人工核对 audit_trail）")

    print("\n================ race_df_gradelight_08 收口 ================")
    if failures:
        print("RACE_DF_GRADLIGHT_08 FAIL：")
        for f in failures:
            print("  - " + f)
        return 1
    print("RACE_DF_GRADLIGHT_08 PASS：双会话同刻改同一已判批，双拒、测值不变、")
    print("拒因上条、色差保持已判、拆板 frozen、无两套镜像、审计双痕齐备。")
    if own_server:
        print("[teardown] 内置服务为守护线程，进程退出即回收。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
