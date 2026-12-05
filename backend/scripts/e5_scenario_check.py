"""东区 E5 整改闭环剧本的端到端核验脚本（开发自检，不参与 pytest 收集）。

运行：
    cd /workspace/backend && .venv/bin/python scripts/e5_scenario_check.py
会使用独立临时 SQLite 库，通过 FastAPI TestClient 走完提示词中的全部关键不变量。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sys
import tempfile
from pathlib import Path

DB_DIR = tempfile.mkdtemp(prefix="e5-check-")
os.environ["WORKBENCH_DB"] = str(Path(DB_DIR) / "e5-scenario.sqlite3")
os.environ.setdefault("REMEDIATION_SIGNING_KEY", "e5-remediation-shared-key-2026-12")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.remediation_support import (  # noqa: E402
    canonical_json,
    make_demo_png,
    sign_text,
)

client = TestClient(app)
KEY = os.environ["REMEDIATION_SIGNING_KEY"].encode()

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        print(f"  ❌ {name} {detail}")


def post(path: str, body: dict | None = None):
    r = client.post(path, json=body or {})
    return r.status_code, r.json()


def get(path: str):
    r = client.get(path)
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, r.content


def png_b64(scene: str) -> str:
    return base64.b64encode(make_demo_png(scene=scene)).decode()


def hmac_sign_manifest(manifest: str) -> str:
    return hmac.new(KEY, manifest.encode(), hashlib.sha256).hexdigest()


def main() -> int:
    print("== 0. 基础健康与路由挂载 ==")
    sc, h = get("/api/health")
    check("health 200", sc == 200 and h["ok"], str(h))
    for prefix in ("/api/remediation", "/api/rectification", "/api/closed_loop"):
        sc, data = get(f"{prefix}/cases")
        check(f"别名前缀 {prefix}/cases 可用", sc == 200 and data.get("total") == 1, f"{sc} {str(data)[:200]}")

    print("== 1. 重新进入原申请 E5：对照 P1/P2 已验结果与现场证据 ==")
    sc, detail = get("/api/remediation/cases/E5")
    check("E5 详情 200", sc == 200, str(detail)[:300])
    case = detail["case"]
    check("案件号代码 E5", case["case_code"] == "E5")
    check("关联环境评估 id=6", case["application"] and case["application"]["id"] == 6)
    check("原申请含 P1/P2 整改要求",
          "P1" in case["application"]["整改要求"] and "P2" in case["application"]["整改要求"],
          case["application"]["整改要求"])
    check("关联合规检查 id=6 且在待办", case["compliance"]["id"] == 6 and case["compliance"]["status"] == "待确认")
    p1 = next(p for p in case["points"] if p["point_code"] == "P1")
    p2 = next(p for p in case["points"] if p["point_code"] == "P2")
    check("P1 种子已验签", p1["gate"]["sign_verified"] is True and p1["gate"]["verification_id"])
    check("P1 种子已有经办结论", p1["gate"]["conclusion_done"] is True)
    check("P2 初始待收证", p2["gate"]["status"] == "待收证" and p2["gate"]["missing"] == ["现场证据", "验签", "经办结论"])
    p1_ev_no = p1["evidence"][0]["evidence_no"]
    check("P1 证据视图实时签名有效", p1["evidence"][0]["signature_valid"] is True)

    print("== 2. 已完成 P1 仍可单独查看当时实际照片 ==")
    r = client.get(f"/api/remediation/evidence/{p1_ev_no}/photo")
    check("P1 照片端点 200 image/png", r.status_code == 200 and r.headers["content-type"] == "image/png",
          f"{r.status_code} {r.headers.get('content-type')}")
    check("P1 照片是真实 PNG 魔数", r.content[:8] == b"\x89PNG\r\n\x1a\n")
    expected_p1_png = make_demo_png(scene="p1")
    check("P1 照片字节与种子现场照片完全一致", r.content == expected_p1_png,
          f"got {len(r.content)} expected {len(expected_p1_png)}")
    sc, v = get(f"/api/remediation/evidence/{p1_ev_no}/verify")
    check("P1 验签校验端点返回 valid=true（第一处真实验签校验）", sc == 200 and v["valid"] is True, str(v)[:200])

    print("== 3. P2 提交照片：上传完成 ≠ 已验签 ==")
    p2_photo_b64 = png_b64("p2")
    sc, up = post("/api/remediation/cases/E5/points/P2/evidence", {
        "operator": "黄志强", "file_name": "E5-P2-出水渠挡板整改后.png",
        "content_base64": p2_photo_b64, "note": "P2 补报整改现场照片",
        "idempotency_key": "E5-P2-PHOTO-RETRY-01",
    })
    check("P2 首次上传受理 ok", sc == 200 and up["ok"], str(up)[:300])
    check("首次上传非去重", up["duplicated"] is False)
    p2_ev_no = up["evidence_no"]
    check("P2 证据号格式", p2_ev_no.startswith("EV-E5-P2-") and p2_ev_no.endswith("-0001"), p2_ev_no)
    first_accepted = up["first_accepted_at"]
    check("上传后仍待验签（上传完成不代表验签）",
          up["evidence"]["sign_status"] == "待验签" and up["evidence"]["signature_valid"] is False,
          str(up["evidence"])[:200])
    check("P2 闸门缺验签", "验签" in up["point_gate"]["missing"])

    print("== 4. P2 上传中断后重复交同一份证据：同一证据号 + 第一次受理时间 ==")
    # 4a 先建一个中断会话
    sc, sess = post("/api/remediation/uploads", {
        "case_code": "E5", "point_code": "P2", "file_name": "E5-P2-出水渠挡板整改后.png",
        "operator": "黄志强", "interrupted": True,
    })
    check("中断上传会话已登记", sc == 200 and sess["ok"] and sess["upload"]["status"] == "interrupted", str(sess)[:200])
    # 4b 用相同字节重复提交（模拟中断后重交）
    sc, up2 = post("/api/remediation/cases/E5/points/P2/evidence", {
        "operator": "黄志强", "file_name": "E5-P2-出水渠挡板整改后.png",
        "content_base64": p2_photo_b64,
        "idempotency_key": "E5-P2-PHOTO-RETRY-01",
        "interrupted": True,
    })
    check("重交返回 ok 且标记合并", up2["ok"] and up2["duplicated"] is True and up2["dedupe_reason"] in ("same_content_hash", "idempotency_key"), str(up2)[:300])
    check("只形成一个证据号", up2["evidence_no"] == p2_ev_no, f"{up2['evidence_no']} vs {p2_ev_no}")
    check("第一次受理时间保持不变", up2["first_accepted_at"] == first_accepted)
    sc, evdetail = get(f"/api/remediation/evidence/{p2_ev_no}")
    check("证据详情含多次受理记录", len(evdetail["evidence"]["upload_attempts"]) >= 2,
          str(evdetail["evidence"]["upload_attempts"]))
    sc, case2 = get("/api/remediation/cases/E5")
    check("案件内证据列表只有 P1/P2 两个证据号",
          sorted(e["evidence_no"] for e in case2["case"]["evidence"]) == sorted([p1_ev_no, p2_ev_no]),
          str([e["evidence_no"] for e in case2["case"]["evidence"]]))
    # 4c 不带幂等键、只凭同一点位同一份内容（中断后重交）→ 内容哈希去重
    sc, up3 = post("/api/remediation/cases/E5/points/P2/evidence", {
        "operator": "黄志强", "file_name": "E5-P2-出水渠挡板整改后.png",
        "content_base64": p2_photo_b64, "interrupted": True,
    })
    check("无幂等键时按 评估+点位+内容哈希 合并",
          up3["ok"] and up3["duplicated"] is True and up3["dedupe_reason"] == "same_content_hash"
          and up3["evidence_no"] == p2_ev_no
          and up3["first_accepted_at"] == first_accepted, str(up3)[:300])

    print("== 5. 竞态：检查负责人结案请求先到，P2 尚未验签 ==")
    sc, cr = post("/api/remediation/cases/E5/close-request",
                  {"operator": "郑立行", "note": "检查负责人窗口内提交结案"})
    check("结案请求被受理", sc == 200 and cr["ok"] and cr["accepted"] is True, str(cr)[:300])
    check("此时不可结案", cr["closable"] is False)
    up = cr["unfinished_points"]
    check("未完成点位包含 P2", any(g["point_code"] == "P2" for g in up), str(up))
    p2_missing = next(g for g in up if g["point_code"] == "P2")["missing"]
    check("P2 缺验签/经办结论", "验签" in p2_missing and "经办结论" in p2_missing, str(p2_missing))
    check("页面回到原申请的路径给出", cr["return_to"] == "/remediation/cases/E5", cr.get("return_to"))
    handoff_text = json.dumps(cr["handoff"], ensure_ascii=False)
    check("交接指明离线终端或合规接班", "OFFLINE-TERM-E5-01" in handoff_text and "周明" in handoff_text, handoff_text)
    check("交接给现场经办人补证据/结论", "黄志强" in handoff_text)

    print("== 6. 班组列表能查到谁还需操作 ==")
    sc, board = get("/api/remediation/board")
    check("board ok", sc == 200 and board["ok"])
    who = json.dumps(board["who_still_needs_action"], ensure_ascii=False)
    check("看板列出 P2 补证责任人黄志强", "黄志强" in who and "P2" in who)
    check("看板列出 P2 待领取验签任务",
          any(t["task_id"] == "T-E5-P2-VERIFY" and t["status"] == "待领取" and t["assignee"] is None
              for t in board["tasks"]), str([(t["task_id"], t["status"], t.get("assignee")) for t in board["tasks"]]))
    sc, tasks = get("/api/remediation/tasks?case_code=E5")
    check("任务列表 7 条种子+可能新增", tasks["total"] >= 7)

    print("== 7. 离线终端真实验签：伪造签名被拒，正确签名通过 ==")
    sc, mani = get(f"/api/remediation/evidence/{p2_ev_no}/manifest")
    check("取到待签清单", sc == 200 and mani["manifest"] and mani["fields"]["point_code"] == "P2", str(mani)[:200])
    bad_sig = "0" * 64
    sc, bf = post("/api/remediation/terminals/OFFLINE-TERM-E5-01/backfill", {
        "case_code": "E5", "point_code": "P2", "evidence_no": p2_ev_no,
        "operator": "吴复核", "signature": bad_sig, "verdict": "通过",
    })
    check("伪造/错误签名回填被拒（ok=false）", sc == 200 and bf["ok"] is False and "校验失败" in bf["message"], str(bf)[:300])
    sc, vcheck = get(f"/api/remediation/evidence/{p2_ev_no}/verify")
    check("被拒后 P2 仍无有效验签", vcheck["valid"] is False)

    # 合规接班先领取任务（另领核验事项路径也被覆盖）
    sc, claim = post("/api/remediation/tasks/T-E5-P2-VERIFY/claim", {"assignee": "周明"})
    check("合规接班周明领取 P2 验签任务", claim["ok"] and claim["task"]["assignee"] == "周明" and claim["task"]["status"] == "处理中", str(claim)[:200])

    good_sig = hmac_sign_manifest(mani["manifest"])
    sc, bf2 = post("/api/remediation/terminals/OFFLINE-TERM-E5-01/backfill", {
        "case_code": "E5", "point_code": "P2", "evidence_no": p2_ev_no,
        "operator": "吴复核（离线复核终端）", "signature": good_sig, "verdict": "通过",
        "signed_at": "2026-12-05 21:40:00",
    })
    check("正确 HMAC 终端回填验签通过", sc == 200 and bf2["ok"] and bf2["verification"]["valid"] is True, str(bf2)[:300])
    check("验签渠道记录为离线复核终端", bf2["verification"]["channel"] == "离线复核终端"
          and bf2["verification"]["terminal_id"] == "OFFLINE-TERM-E5-01")
    sc, vcheck = get(f"/api/remediation/evidence/{p2_ev_no}/verify")
    check("P2 实时验签校验 valid=true（第二处真实验签）", vcheck["valid"] is True and vcheck["signature"] == good_sig)
    sc, case3 = get("/api/remediation/cases/E5")
    p2_after = next(p for p in case3["case"]["points"] if p["point_code"] == "P2")
    check("P2 闸门验签通过、仍缺经办结论",
          p2_after["gate"]["sign_verified"] is True and "经办结论" in p2_after["gate"]["missing"],
          str(p2_after["gate"]))
    vtask = next(t for t in case3["case"]["tasks"] if t["task_id"] == "T-E5-P2-VERIFY")
    check("P2 验签任务已完成并关联验签记录", vtask["status"] == "已完成" and vtask.get("verification_id"))

    print("== 8. 证据点位归属：P1 证据相似也不能关 P2 ==")
    sc, pv = post("/api/remediation/proofs/validate", {
        "case_code": "E5", "point_code": "P2",
        "proof": {"point_code": "P2", "evidence_no": p1_ev_no},
    })
    check("P1 证据用于 P2 被拒", sc == 200 and pv["ok"] is False and "不能用于" in pv["message"] and "P2" in pv["message"], str(pv)[:300])
    # P1 自己的证明校验通过
    sc, pv1 = post("/api/remediation/proofs/validate", {
        "case_code": "E5", "point_code": "P1",
        "proof": {"point_code": "P1", "evidence_no": p1_ev_no},
    })
    check("P1 本点位证明校验通过", pv1["ok"] is True and pv1["valid"] is True, str(pv1)[:200])

    print("== 9. P2 出具经办结论；两点齐备 ==")
    sc, cc = post("/api/remediation/cases/E5/points/P2/conclusion", {
        "operator": "黄志强", "result": "完成",
        "conclusion": "出水渠沉淀挡板已修复，照片与整改要求一致，申请办结。",
    })
    check("P2 经办结论 ok", cc["ok"] and cc["point_gate"]["ready_for_closure"] is True, str(cc)[:300])
    check("全案闸门两点就绪", cc["case_gate"]["all_points_ready"] is True)

    print("== 10. 未走合规记录、直接签回执也受闸门保护（重复/缺证明场景） ==")
    # 用 P1 证明冒充 P2 的结案请求（此时两点结论都齐，但证明归属错误）
    sc, bad_close = post("/api/remediation/cases/E5/receipt", {
        "operator": "林岚",
        "proofs": [
            {"point_code": "P1", "evidence_no": p1_ev_no},
            {"point_code": "P2", "evidence_no": p1_ev_no},
        ],
    })
    check("回执签发拒绝跨点位证明", bad_close["ok"] is False and "P2" in bad_close["message"], str(bad_close)[:300])

    print("== 11. 合规人员在检查记录上实际选择「办理结案」，用两份验签证明签回执 ==")
    sc, act = post("/api/audit_check/6/actions", {
        "action": "办理结案", "operator": "林岚", "case_code": "E5",
        "proofs": [
            {"point_code": "P1", "evidence_no": p1_ev_no},
            {"point_code": "P2", "evidence_no": p2_ev_no, "signature": good_sig},
        ],
    })
    check("合规办理结案 ok", sc == 200 and act["ok"] is True, str(act)[:400])
    check("返回检查记录已确认", act["entry"]["status"] == "已确认" and act["entry"]["pending"] is False)
    receipt_no = act["entry"].get("整改闭环回执编号")
    check("检查记录写入回执编号", bool(receipt_no) and receipt_no.startswith("ZGHB-E5-"), receipt_no)
    check("消息含整改闭环回执", "整改闭环回执" in act["message"], act["message"])

    print("== 12. 回执内容与真实验签、合规待办同步 ==")
    sc, rd = get(f"/api/remediation/receipts/{receipt_no}")
    check("回执可按号查询", sc == 200 and rd["ok"] and rd["receipt"]["receipt_no"] == receipt_no, str(rd)[:200])
    rcpt = rd["receipt"]
    check("回执含两个点位证明", [p["point_code"] for p in rcpt["point_proofs"]] == ["P1", "P2"])
    check("回执签名实时有效", rcpt["signature_valid"] is True)
    expected_rcpt_manifest = canonical_json({
        "kind": "remediation_closed_receipt",
        "receipt_no": receipt_no, "case_code": "E5", "assessment_code": "E5",
        "audit_check_id": 6, "issued_at": rcpt["issued_at"], "issuer": "林岚",
        "proofs": [{"point_code": p["point_code"], "evidence_no": p["evidence_no"],
                    "verification_id": p["verification_id"], "signature": p["signature"]}
                   for p in rcpt["point_proofs"]],
    })
    check("回执签名可用共享密钥重算（真实验签）",
          hmac.compare_digest(hmac_sign_manifest(expected_rcpt_manifest), rcpt["signature"]))
    check("两份点位证明读取时复核均有效", all(p["signature_valid"] for p in rcpt["point_proofs"]))

    sc, case4 = get("/api/remediation/cases/E5")
    check("案件状态已结案", case4["case"]["status"] == "已结案" and case4["case"]["receipt"]["receipt_no"] == receipt_no)
    check("合规快照同步为已确认/已闭环",
          case4["case"]["compliance"]["status"] == "已确认"
          and case4["case"]["compliance"]["闭环状态"] == "已闭环"
          and case4["case"]["compliance"]["整改闭环回执编号"] == receipt_no)

    sc, todo = get("/api/audit_check?status=待确认&size=200")
    todo_ids = [it["id"] for it in todo["items"]]
    check("E5 检查记录已离开合规待办（待确认列表无 id=6）", 6 not in todo_ids, str(todo_ids))
    sc, ct = get("/api/remediation/compliance-todo")
    item6 = next(i for i in ct["items"] if i["audit_check_id"] == 6)
    check("合规待办视图显示回执已签发", item6["receipt_issued"] is True and item6["整改闭环回执编号"] == receipt_no)

    print("== 13. 结案后 P1 实际照片仍可单独查 ==")
    r = client.get(f"/api/remediation/evidence/{p1_ev_no}/photo")
    check("结案后 P1 照片仍可获取且字节一致", r.status_code == 200 and r.content == expected_p1_png)

    print("== 14. 断线续办入口与看板收尾 ==")
    sc, resume = get("/api/remediation/resume/E5")
    check("resume 可回到原申请且无未完成点", resume["ok"] and resume["unfinished_points"] == [] and resume["next_action"] is None, str(resume.get("next_action")))
    check("resume return_to 指向原申请页", resume["return_to"] == "/remediation/cases/E5")
    sc, board2 = get("/api/remediation/board")
    check("看板回执数=1 且无阻塞演员", board2["board"]["receipts_issued"] == 1, str(board2["board"]))
    check("结案后剩余操作不含结案任务",
          all(a["task_id"] != "T-E5-CLOSE" for a in board2["remaining_actors"]))

    print("== 15. 幂等：重复办理结案返回同一回执 ==")
    sc, act2 = post("/api/audit_check/6/actions", {"action": "办理结案", "operator": "林岚"})
    check("再次办理结案幂等返回成功", act2["ok"] and act2["entry"]["整改闭环回执编号"] == receipt_no, str(act2)[:200])

    print(f"\n结果：{PASS} 通过，{FAIL} 失败")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
