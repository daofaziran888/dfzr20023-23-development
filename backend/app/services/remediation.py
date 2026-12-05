"""整改闭环领域服务。

围绕东区 E5 评估申请下的 P1/P2 两个取样点，实现：
- 对照整改要求收证（照片证据号、首次受理时间、中断重交合并）；
- 验收端异步出签 / 离线复核终端回填 / 合规接班领取，全部以 HMAC 真实验签校验；
- 点位经办结论与全案结案闸门（两点都验签且都有经办结论）；
- 检查负责人结案请求先到的排队与交接（回到原申请、指明补验经办人）；
- 合规检查记录「办理结案」凭两份点位证明签出整改闭环回执，并同步合规待办。

所有状态保存在 store 的 remediation 聚合文档中；跨模块更新 audit_check
在独立事务里顺序提交，避免嵌套写事务锁。
"""
from __future__ import annotations

import base64
from typing import Any

from app.remediation_support import (
    SIGN_ALGORITHM,
    canonical_json,
    decode_photo,
    encode_photo,
    evidence_manifest,
    now_text,
    receipt_manifest,
    sha256_bytes,
    sign_text,
    today_compact,
    verify_signature,
)
from app.store import store

MODULE = "remediation"

# 合规检查记录上触发整改闭环编排的动作名（与提示词术语保持一致，并兼容常见近义动作）。
AUDIT_REMEDIATION_ACTIONS = {
    "办理结案", "结案", "整改结案", "确认结案",
    "出具整改闭环回执", "签出闭环回执", "生成整改闭环回执", "办理整改闭环",
    "提交结案请求", "申请结案", "提交结案",
    "同步整改闭环", "同步合规待办", "同步结案状态",
    "查看整改回执", "查看闭环回执", "查看现场验收联单",
}

# 环境评估原申请上的整改闭环动作（确认证据 / 查看联单 / 发起闭环）。
ENV_ASSESS_REMEDIATION_ACTIONS = {
    "确认现场证据", "对照整改要求确认证据", "确认整改现场证据",
    "提交点位经办结论", "出具经办结论",
    "查看现场验收联单", "查看整改闭环", "整改闭环详情",
    "发起整改闭环", "生成现场验收联单", "建立验收联单",
}

POINT_DONE = "已办结"
POINT_WAIT_EVIDENCE = "待收证"
POINT_WAIT_SIGN = "待验签"
POINT_WAIT_CONCLUSION = "待经办结论"
POINT_REJECTED = "整改未通过"


def payload_data(payload: Any) -> dict[str, Any]:
    """把 ActionPayload（含 extra=allow 与 values 嵌套）归一为扁平业务字典。"""
    data = payload.model_dump() if hasattr(payload, "model_dump") else dict(payload or {})
    values = data.pop("values", None)
    if isinstance(values, dict):
        data = {**values, **data}
    return data


class RemediationNotFound(LookupError):
    """案件/证据/任务不存在，路由层转 404。"""


class RemediationRejected(Exception):
    """业务闸门拒绝（HTTP 200 + ok=false 信封），可携带结构化 extra。"""

    def __init__(self, message: str, extra: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.extra = extra or {}


class RemediationService:
    # ============================ 基础读取 ============================

    def _cases(self) -> list[dict[str, Any]]:
        return store.rows(MODULE)

    def _resolve_case(self, rows: list[dict[str, Any]], ref: Any) -> dict[str, Any]:
        key = str(ref if ref is not None else "").strip()
        if not key:
            raise RemediationNotFound("缺少整改案件编号（E5）")
        upper = key.upper()
        for case in rows:
            candidates = [
                str(case.get("case_code", "")),
                str(case.get("case_no", "")),
                str(case.get("acceptance_form_no", "")),
                str(case.get("id", "")),
                str(case.get("assessment_code", "")),
            ]
            if key in candidates or upper in {c.upper() for c in candidates if c}:
                return case
        raise RemediationNotFound(f"未找到整改案件/原申请：{key}")

    def get_case(self, ref: Any) -> dict[str, Any]:
        return self.case_view(self._resolve_case(self._cases(), ref))

    def _point(self, case: dict[str, Any], point_code: Any) -> dict[str, Any]:
        code = str(point_code or "").strip().upper()
        for point in case.get("points", []):
            if str(point.get("point_code", "")).upper() == code:
                return point
        raise RemediationNotFound(f"案件 {case.get('case_code')} 下没有取样点 {point_code}")

    def _evidence(self, case: dict[str, Any], evidence_no: Any) -> dict[str, Any]:
        no = str(evidence_no or "")
        for ev in case.get("evidence", []):
            if ev.get("evidence_no") == no:
                return ev
        raise RemediationNotFound(f"证据号不存在：{no}")

    def _verification(self, case: dict[str, Any], verification_id: Any) -> dict[str, Any]:
        vid = str(verification_id or "")
        for vf in case.get("verifications", []):
            if vf.get("verification_id") == vid:
                return vf
        raise RemediationNotFound(f"验签记录不存在：{vid}")

    def _task(self, case: dict[str, Any], task_id: Any) -> dict[str, Any]:
        tid = str(task_id or "")
        for task in case.get("tasks", []):
            if task.get("task_id") == tid:
                return task
        raise RemediationNotFound(f"班组任务不存在：{tid}")

    # ============================ 编号 / 事件 ============================

    def _next_no(self, case: dict[str, Any], counter_key: str, prefix: str) -> str:
        counters = case.setdefault("counters", {})
        n = int(counters.get(counter_key, 0)) + 1
        counters[counter_key] = n
        return f"{prefix}-{today_compact()}-{n:04d}"

    def _add_event(self, case: dict[str, Any], actor: str, kind: str, message: str) -> None:
        events = case.setdefault("events", [])
        seq = max((int(e.get("seq", 0)) for e in events), default=0) + 1
        events.append({
            "seq": seq, "at": now_text(), "actor": actor or "系统",
            "type": kind, "message": message,
        })
        case["updated_at"] = now_text()

    # ============================ 真实验签 ============================

    def _manifest_text(self, case: dict[str, Any], ev: dict[str, Any]) -> str:
        return canonical_json(evidence_manifest(
            case["case_code"], case.get("assessment_code", case["case_code"]), ev))

    def live_check_evidence(self, case: dict[str, Any], ev: dict[str, Any]
                            ) -> tuple[bool, dict[str, Any] | None, str]:
        """对证据最新验签结果做实时重算校验，返回 (是否通过, 验签记录, 清单原文)。

        绝不只看 status 字段：用存储的证据要素重建签名原文并恒定时间比对。
        """
        manifest = self._manifest_text(case, ev)
        vfs = [v for v in case.get("verifications", []) if v.get("evidence_no") == ev["evidence_no"]]
        latest = vfs[-1] if vfs else None
        for vf in reversed(vfs):
            if verify_signature(manifest, vf.get("signature")):
                return True, vf, manifest
        return False, latest, manifest

    def evidence_view(self, case: dict[str, Any], ev: dict[str, Any]) -> dict[str, Any]:
        valid, latest, _ = self.live_check_evidence(case, ev)
        view = {k: v for k, v in ev.items() if k != "content_b64"}
        view["has_photo"] = bool(ev.get("content_b64"))
        view["photo_url"] = f"/api/remediation/evidence/{ev['evidence_no']}/photo"
        view["signature_valid"] = valid
        if valid:
            view["sign_status"] = "已验签"
        elif latest and latest.get("status") == "验签失败":
            view["sign_status"] = "验签失败"
        else:
            view["sign_status"] = "待验签"
        view["latest_verification"] = self._verification_view(latest) if latest else None
        view["verifications"] = [
            self._verification_view(v)
            for v in case.get("verifications", [])
            if v.get("evidence_no") == ev["evidence_no"]
        ]
        return view

    @staticmethod
    def _verification_view(vf: dict[str, Any]) -> dict[str, Any]:
        return dict(vf)

    def point_gate(self, case: dict[str, Any], point: dict[str, Any]) -> dict[str, Any]:
        """逐点核对：证据 → 真实验签 → 经办结论 三道闸门。"""
        nos = list(point.get("evidence_nos", []))
        evs = [ev for ev in case.get("evidence", []) if ev.get("evidence_no") in nos]
        ev = evs[-1] if evs else None
        sign_valid = False
        verification = None
        if ev is not None:
            sign_valid, verification, _ = self.live_check_evidence(case, ev)
        conclusion_done = point.get("conclusion_result") == "完成"
        rejected = point.get("conclusion_result") == "不通过"

        missing: list[str] = []
        if ev is None:
            missing.append("现场证据")
        if not sign_valid:
            missing.append("验签")
        if not conclusion_done:
            missing.append("经办结论")

        if rejected:
            status = POINT_REJECTED
        elif ev is None:
            status = POINT_WAIT_EVIDENCE
        elif not sign_valid:
            status = POINT_WAIT_SIGN
        elif not conclusion_done:
            status = POINT_WAIT_CONCLUSION
        else:
            status = POINT_DONE

        task_id = None
        for task in case.get("tasks", []):
            if task.get("point_code") == point["point_code"] and task.get("kind") in ("收证", "验签", "经办结论"):
                if not missing or {
                    "现场证据": "收证", "验签": "验签", "经办结论": "经办结论"
                }[missing[0]] == task.get("kind"):
                    if task.get("status") not in ("已完成",):
                        task_id = task["task_id"]
                        break

        return {
            "point_code": point["point_code"],
            "point_name": point.get("point_name", point["point_code"]),
            "status": status,
            "has_evidence": ev is not None,
            "evidence_no": ev["evidence_no"] if ev else None,
            "content_hash": ev.get("content_hash") if ev else None,
            "first_accepted_at": ev.get("first_accepted_at") if ev else None,
            "sign_verified": sign_valid,
            "verification_id": verification["verification_id"] if verification else None,
            "signature_valid": sign_valid,
            "conclusion_done": conclusion_done,
            "conclusion_result": point.get("conclusion_result"),
            "concluded_by": point.get("concluded_by"),
            "concluded_at": point.get("concluded_at"),
            "missing": missing,
            "ready_for_closure": not missing,
            "responsible": point.get("responsible"),
            "next_task_id": task_id,
            "return_to": f"/remediation/cases/{case['case_code']}",
        }

    def case_gate(self, case: dict[str, Any]) -> dict[str, Any]:
        points = [self.point_gate(case, p) for p in case.get("points", [])]
        unfinished = [g for g in points if not g["ready_for_closure"]]
        return {
            "all_points_ready": not unfinished,
            "points_total": len(points),
            "points_ready": len(points) - len(unfinished),
            "points": points,
            "unfinished_points": unfinished,
            "ready_for_receipt": not unfinished and case.get("receipt") is None,
            "receipt_issued": bool(case.get("receipt")),
        }

    def _application_snapshot(self, case: dict[str, Any]) -> dict[str, Any] | None:
        row = store.find("env_assess", int(case.get("env_assess_id") or 0))
        if row is None:
            for r in store.rows("env_assess"):
                if str(r.get("评估编号") or r.get("整改闭环案件") or "") == case["case_code"]:
                    row = r
                    break
        return dict(row) if row else None

    def _compliance_snapshot(self, case: dict[str, Any]) -> dict[str, Any] | None:
        row = store.find("audit_check", int(case.get("audit_check_id") or 0))
        if row is None:
            for r in store.rows("audit_check"):
                if str(r.get("闭环案件") or r.get("关联评估") or "") == case["case_code"]:
                    row = r
                    break
        return dict(row) if row else None

    def case_view(self, case: dict[str, Any], *, with_photo_bytes: bool = False) -> dict[str, Any]:
        gate = self.case_gate(case)
        points_view = []
        for point in case.get("points", []):
            pg = self.point_gate(case, point)
            evs = [
                self.evidence_view(case, ev)
                for ev in case.get("evidence", [])
                if ev["evidence_no"] in point.get("evidence_nos", [])
            ]
            if not with_photo_bytes:
                for ev in evs:
                    ev.pop("content_b64", None)
            tasks = [t for t in case.get("tasks", []) if t.get("point_code") == point["point_code"]]
            points_view.append({
                **{k: v for k, v in point.items()},
                "gate": pg,
                "evidence": evs,
                "tasks": tasks,
            })

        evidence_view = [self.evidence_view(case, ev) for ev in case.get("evidence", [])]
        if not with_photo_bytes:
            for ev in evidence_view:
                ev.pop("content_b64", None)

        receipt = case.get("receipt")
        receipt_view = self.receipt_view(receipt) if receipt else None
        application = self._application_snapshot(case)
        compliance = self._compliance_snapshot(case)

        remaining_actors = self._remaining_actors(case, gate)
        return {
            "ok": True,
            "case": {
                **{k: v for k, v in case.items()
                   if k not in ("points", "evidence", "verifications", "tasks", "receipt")},
                "status": self._derived_case_status(case, gate),
                "points": points_view,
                "evidence": evidence_view,
                "verifications": [self._verification_view(v) for v in case.get("verifications", [])],
                "tasks": list(case.get("tasks", [])),
                "close_requests": list(case.get("close_requests", [])),
                "events": list(case.get("events", [])),
                "receipt": receipt_view,
                "gate": gate,
                "remaining_actors": remaining_actors,
                "return_to": f"/remediation/cases/{case['case_code']}",
                "original_application_path": "/env_assess",
                "compliance_check_path": "/audit_check",
                "application": application,
                "compliance": compliance,
            },
        }

    def _derived_case_status(self, case: dict[str, Any], gate: dict[str, Any]) -> str:
        if case.get("receipt"):
            return "已结案"
        if gate["all_points_ready"]:
            return "待合规结案"
        if case.get("close_requests"):
            return "待点位完成"
        return case.get("status", "整改中")

    def _remaining_actors(self, case: dict[str, Any], gate: dict[str, Any]) -> list[dict[str, Any]]:
        actors: list[dict[str, Any]] = []
        for pg in gate["unfinished_points"]:
            code = pg["point_code"]
            if "现场证据" in pg["missing"]:
                actors.append({
                    "point_code": code, "action": "补报/提交整改现场证据（收证）",
                    "actor": pg["responsible"], "role": "现场经办人",
                    "task_id": pg["next_task_id"] or f"T-E5-{code}-EVIDENCE",
                    "channel": "现场上传 / 断线续传",
                })
            if "验签" in pg["missing"]:
                verify_task = next(
                    (t for t in case.get("tasks", [])
                     if t.get("point_code") == code and t.get("kind") == "验签"),
                    None,
                )
                actors.append({
                    "point_code": code, "action": "对现场证据完成真实验签",
                    "actor": (verify_task or {}).get("assignee")
                              or f"{case.get('offline_terminal_id', '离线复核终端')} 或 合规接班 {case.get('compliance_successor', '周明')}",
                    "role": "核验经办人（离线终端回填 / 合规接班领取）",
                    "task_id": (verify_task or {}).get("task_id", f"T-E5-{code}-VERIFY"),
                    "channel": "离线复核终端回填 或 合规在线验签",
                    "candidates": (verify_task or {}).get("candidates", []),
                    "unclaimed": bool(verify_task and not verify_task.get("assignee")),
                })
            if "经办结论" in pg["missing"]:
                actors.append({
                    "point_code": code, "action": "对照整改要求确认证据并出具经办结论",
                    "actor": pg["responsible"], "role": "现场经办人",
                    "task_id": f"T-E5-{code}-CONCLUSION",
                    "channel": "原申请点位页办理",
                })
        if not case.get("receipt"):
            actors.append({
                "point_code": None, "action": "在合规检查记录上办理结案并签出整改闭环回执",
                "actor": case.get("compliance_officer", "合规人员"), "role": "合规人员",
                "task_id": "T-E5-CLOSE", "channel": "合规检查 → 办理结案（凭 P1/P2 验签证明）",
                "blocked_by": [a["task_id"] for a in actors],
            })
        return actors

    # ============================ 列表 / 看板 ============================

    def list_cases(self, *, status: str | None = None, keyword: str | None = None) -> dict[str, Any]:
        rows = self._cases()
        items = []
        for case in rows:
            view = self.case_view(case)["case"]
            summary = {
                "id": case.get("id"),
                "case_code": case["case_code"],
                "case_no": case.get("case_no"),
                "acceptance_form_no": case.get("acceptance_form_no"),
                "title": case.get("title"),
                "zone": case.get("zone"),
                "team": case.get("team"),
                "status": view["status"],
                "updated_at": case.get("updated_at"),
                "gate": view["gate"],
                "points": [
                    {
                        "point_code": p["point_code"],
                        "point_name": p.get("point_name"),
                        "status": p["gate"]["status"],
                        "evidence_no": p["gate"]["evidence_no"],
                        "signature_valid": p["gate"]["signature_valid"],
                        "conclusion_done": p["gate"]["conclusion_done"],
                        "missing": p["gate"]["missing"],
                        "responsible": p["gate"]["responsible"],
                    }
                    for p in view["points"]
                ],
                "open_tasks": sum(1 for t in case.get("tasks", []) if t.get("status") not in ("已完成",)),
                "receipt_no": (case.get("receipt") or {}).get("receipt_no"),
            }
            items.append(summary)
        if status:
            items = [it for it in items if it["status"] == status or it["status"] == status.strip()]
        if keyword:
            kw = keyword.strip().casefold()
            items = [
                it for it in items
                if kw in str(it.get("case_code", "")).casefold()
                or kw in str(it.get("title", "")).casefold()
                or any(kw in str(p.get("point_code", "")).casefold() for p in it["points"])
            ]
        return {"ok": True, "items": items, "total": len(items), "page": 1, "size": 200}

    def board(self, *, team: str | None = None, case_ref: str | None = None) -> dict[str, Any]:
        cases = self._cases()
        if case_ref:
            cases = [self._resolve_case(cases, case_ref)]
        if team:
            cases = [c for c in cases if team.strip() in str(c.get("team", "")) or team.strip() in str(c.get("zone", ""))]

        tasks: list[dict[str, Any]] = []
        actors: list[dict[str, Any]] = []
        case_summaries = []
        for case in cases:
            view = self.case_view(case)["case"]
            tasks.extend(dict(t) for t in case.get("tasks", []))
            actors.extend(view["remaining_actors"])
            case_summaries.append({
                "case_code": case["case_code"], "title": case.get("title"),
                "team": case.get("team"), "status": view["status"],
                "gate": view["gate"], "receipt_no": (case.get("receipt") or {}).get("receipt_no"),
            })

        open_tasks = [t for t in tasks if t.get("status") not in ("已完成",)]
        return {
            "ok": True,
            "board": {
                "cases": len(cases),
                "points_total": sum(cs["gate"]["points_total"] for cs in case_summaries),
                "points_ready": sum(cs["gate"]["points_ready"] for cs in case_summaries),
                "open_tasks": len(open_tasks),
                "unclaimed_verify_tasks": sum(
                    1 for t in open_tasks if t.get("kind") == "验签" and not t.get("assignee")),
                "receipts_issued": sum(1 for cs in case_summaries if cs["receipt_no"]),
            },
            "cases": case_summaries,
            "tasks": tasks,
            "open_tasks": open_tasks,
            "remaining_actors": actors,
            "who_still_needs_action": [
                {
                    "who": a["actor"], "point_code": a["point_code"], "action": a["action"],
                    "task_id": a["task_id"], "channel": a.get("channel"),
                    "unclaimed": a.get("unclaimed", False),
                }
                for a in actors
            ],
        }

    def list_tasks(self, *, case_code: str | None = None, status: str | None = None) -> dict[str, Any]:
        tasks = []
        for case in self._cases():
            for task in case.get("tasks", []):
                if case_code and case["case_code"].upper() != str(case_code).upper():
                    continue
                if status and task.get("status") != status:
                    continue
                tasks.append(dict(task))
        return {"ok": True, "items": tasks, "total": len(tasks)}

    def compliance_todo(self) -> dict[str, Any]:
        items = []
        for row in store.rows("audit_check"):
            link = row.get("闭环案件") or row.get("关联评估")
            if not link:
                continue
            case = next((c for c in self._cases() if c["case_code"] == str(link)), None)
            gate = self.case_gate(case) if case else None
            receipt = (case or {}).get("receipt")
            items.append({
                "audit_check_id": row["id"],
                "检查编号": row.get("检查编号"),
                "检查日期": row.get("检查日期"),
                "检查部门": row.get("检查部门"),
                "检查内容": row.get("检查内容"),
                "status": row.get("status"),
                "pending": bool(row.get("pending")),
                "责任人": row.get("责任人"),
                "case_code": link,
                "闭环状态": row.get("闭环状态"),
                "整改闭环回执编号": row.get("整改闭环回执编号") or (receipt or {}).get("receipt_no"),
                "case_status": self._derived_case_status(case, gate) if case and gate else None,
                "ready_to_close": bool(gate and gate["all_points_ready"] and not receipt),
                "receipt_issued": bool(receipt),
                "unfinished_points": (gate or {}).get("unfinished_points", []),
            })
        return {"ok": True, "items": items, "total": len(items)}

    # ============================ 收证（上传 / 去重 / 中断续传） ============================

    def upload_evidence(self, ref: Any, point_code: Any, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(MODULE) as rows:
            case = self._resolve_case(rows, ref)
            point = self._point(case, point_code)
            content, content_type = self._extract_content(body)
            return self._accept_evidence(
                case, point, content=content, content_type=content_type, body=body,
                channel=str(body.get("channel") or "现场上传"),
            )

    def upload_raw_evidence(self, ref: Any, point_code: Any, content: bytes,
                             *, file_name: str = "", operator: str = "",
                             idempotency_key: str = "") -> dict[str, Any]:
        body = {"file_name": file_name, "operator": operator,
                "idempotency_key": idempotency_key, "content_type": "image/png"}
        with store.edit(MODULE) as rows:
            case = self._resolve_case(rows, ref)
            point = self._point(case, point_code)
            return self._accept_evidence(
                case, point, content=content, content_type="image/png", body=body,
                channel="现场直传",
            )

    @staticmethod
    def _extract_content(body: dict[str, Any]) -> tuple[bytes, str]:
        for key in ("content_base64", "photo_base64", "image_base64", "file_base64", "evidence_base64"):
            if body.get(key):
                return decode_photo(content_base64=str(body[key]))
        if body.get("data_url"):
            return decode_photo(data_url=str(body["data_url"]))
        for key in ("content", "content_text", "text", "photo_text"):
            if body.get(key) is not None:
                return decode_photo(content_text=str(body[key]))
        if body.get("content_hash"):
            # 只有哈希时无法留存原件；交由 _accept_evidence 处理占位证据。
            return b"", str(body.get("content_type") or "application/octet-stream")
        raise RemediationRejected(
            "未收到照片内容：请提供 content_base64 / data_url / content 之一（浏览器上传完成不等于受理成功）")

    def _accept_evidence(self, case: dict[str, Any], point: dict[str, Any], *,
                          content: bytes, content_type: str, body: dict[str, Any],
                          channel: str) -> dict[str, Any]:
        code = point["point_code"]
        actor = str(body.get("operator") or point.get("responsible") or "现场人员")
        file_name = str(body.get("file_name") or f"E5-{code}-整改现场照片")
        idem_key = str(body.get("idempotency_key") or "").strip()
        interrupted = bool(body.get("interrupted"))

        if content:
            content_hash = sha256_bytes(content)
            size = len(content)
            b64 = encode_photo(content)
            if body.get("content_type"):
                content_type = str(body["content_type"])
        else:
            content_hash = str(body.get("content_hash") or "")
            if not content_hash.startswith("sha256:"):
                content_hash = "sha256:" + content_hash
            size = int(body.get("size") or 0)
            b64 = None

        # 1) 幂等键去重（同一上传凭证重试）
        if idem_key:
            for ev in case.get("evidence", []):
                if ev.get("idempotency_key") == idem_key and ev.get("point_code") == code:
                    self._record_repeat_attempt(case, ev, actor, channel, "幂等键命中，重复提交合并", body)
                    return self._upload_result(case, point, ev, duplicated=True,
                                               reason="idempotency_key")

        # 2) 同一评估 + 同一点位 + 同一内容哈希：中断后重交同一份证据，只保留一个证据号。
        for ev in case.get("evidence", []):
            if (ev.get("case_code") == case["case_code"]
                    and ev.get("point_code") == code
                    and ev.get("content_hash") == content_hash
                    and content_hash):
                self._record_repeat_attempt(case, ev, actor, channel,
                                            "上传中断后重复提交同一份证据，合并到原证据号", body)
                return self._upload_result(case, point, ev, duplicated=True,
                                           reason="same_content_hash")

        # 3) 首次受理：生成唯一证据号，第一次受理时间不可变。
        date_key = today_compact()
        evidence_no = self._next_no(case, f"EV:{case['case_code']}:{code}:{date_key}",
                                    f"EV-{case['case_code']}-{code}")
        accepted_at = now_text()
        ev = {
            "evidence_no": evidence_no,
            "case_code": case["case_code"],
            "assessment_code": case.get("assessment_code", case["case_code"]),
            "point_code": code,
            "file_name": file_name,
            "content_type": content_type or "image/png",
            "content_b64": b64,
            "content_hash": content_hash,
            "size": size,
            "operator": actor,
            "source": channel,
            "note": str(body.get("note") or body.get("remark") or ""),
            "idempotency_key": idem_key or None,
            "first_accepted_at": accepted_at,
            "accepted_at": accepted_at,
            "upload_attempts": [
                {"seq": 1, "at": accepted_at, "actor": actor, "channel": channel,
                 "status": "已受理",
                 "detail": "证据首次受理并生成证据号；等待验收端异步验签",
                 "interrupted": interrupted}
            ],
        }
        case.setdefault("evidence", []).append(ev)
        point.setdefault("evidence_nos", []).append(evidence_no)

        # 收证任务完成
        for task in case.get("tasks", []):
            if task.get("point_code") == code and task.get("kind") == "收证" and task.get("status") != "已完成":
                task["status"] = "已完成"
                task["completed_at"] = accepted_at
                task["assignee"] = task.get("assignee") or actor

        self._add_event(
            case, actor, "收证",
            f"{code} 现场证据首次受理，证据号 {evidence_no}（{file_name}）；"
            f"浏览器收到上传完成不代表已验签，需验收端出验签",
        )
        point["status"] = self.point_gate(case, point)["status"]
        return self._upload_result(case, point, ev, duplicated=False, reason="first_accepted")

    def _record_repeat_attempt(self, case: dict[str, Any], ev: dict[str, Any],
                               actor: str, channel: str, detail: str, body: dict[str, Any]) -> None:
        attempts = ev.setdefault("upload_attempts", [])
        attempts.append({
            "seq": len(attempts) + 1, "at": now_text(), "actor": actor, "channel": channel,
            "status": "重复提交已合并", "detail": detail,
            "interrupted": bool(body.get("interrupted")),
        })
        self._add_event(
            case, actor, "收证去重",
            f"{ev['point_code']} 重复提交命中同一证据号 {ev['evidence_no']}，"
            f"仅保留一个证据号；第一次受理时间 {ev['first_accepted_at']} 不变",
        )

    def _upload_result(self, case: dict[str, Any], point: dict[str, Any],
                       ev: dict[str, Any], *, duplicated: bool, reason: str) -> dict[str, Any]:
        gate = self.point_gate(case, point)
        message = (
            f"证据号 {ev['evidence_no']} 已受理（第一次受理时间 {ev['first_accepted_at']}）。"
            if not duplicated else
            f"重复提交已合并到同一证据号 {ev['evidence_no']}，"
            f"第一次受理时间为 {ev['first_accepted_at']}，未生成新证据号。"
        )
        message += " 当前仅完成收证，须经真实验签且点位出具经办结论后才能用于结案。"
        return {
            "ok": True,
            "message": message,
            "duplicated": duplicated,
            "dedupe_reason": reason,
            "evidence_no": ev["evidence_no"],
            "first_accepted_at": ev["first_accepted_at"],
            "evidence": self.evidence_view(case, ev),
            "point_gate": gate,
            "return_to": f"/remediation/cases/{case['case_code']}",
        }

    # ---------------- 上传会话（模拟中断 / 断线续办） ----------------

    def create_upload_session(self, ref: Any, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(MODULE) as rows:
            case = self._resolve_case(rows, ref)
            code = str(body.get("point_code") or "").strip().upper()
            point = self._point(case, code)
            session_id = self._next_no(case, f"UP:{case['case_code']}", f"UP-{case['case_code']}")
            interrupted = bool(body.get("interrupted"))
            session = {
                "upload_id": session_id,
                "case_code": case["case_code"],
                "point_code": code,
                "file_name": str(body.get("file_name") or f"E5-{code}-照片"),
                "size": body.get("size"),
                "content_hash": body.get("content_hash"),
                "operator": str(body.get("operator") or point.get("responsible") or "现场人员"),
                "idempotency_key": body.get("idempotency_key"),
                "status": "interrupted" if interrupted else "uploading",
                "created_at": now_text(),
                "interrupted_at": now_text() if interrupted else None,
                "completed_at": None,
                "evidence_no": None,
                "attempts": [{"at": now_text(), "status": "上传中断" if interrupted else "开始上传"}],
            }
            case.setdefault("upload_sessions", []).append(session)
            return {"ok": True, "message": f"上传会话 {session_id} 已创建", "upload": dict(session)}

    def interrupt_upload_session(self, session_id: str) -> dict[str, Any]:
        with store.edit(MODULE) as rows:
            case = self._find_case_by_session(rows, session_id)
            session = self._session(case, session_id)
            session["status"] = "interrupted"
            session["interrupted_at"] = now_text()
            session.setdefault("attempts", []).append({"at": now_text(), "status": "已中断"})
            self._add_event(case, session.get("operator", "现场人员"), "上传中断",
                            f"上传会话 {session_id} 中断，可断线续办或重交同一份证据")
            return {"ok": True, "message": f"上传会话 {session_id} 已标记中断", "upload": dict(session)}

    def complete_upload_session(self, session_id: str, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(MODULE) as rows:
            case = self._find_case_by_session(rows, session_id)
            session = self._session(case, session_id)
            point = self._point(case, session["point_code"])
            content, content_type = self._extract_content(body)
            result = self._accept_evidence(
                case, point, content=content, content_type=content_type,
                body={**body,
                      "file_name": body.get("file_name") or session.get("file_name"),
                      "operator": body.get("operator") or session.get("operator"),
                      "idempotency_key": body.get("idempotency_key") or session.get("idempotency_key")},
                channel=f"上传会话 {session_id} 续传完成",
            )
            session["status"] = "completed"
            session["completed_at"] = now_text()
            session["evidence_no"] = result["evidence_no"]
            session.setdefault("attempts", []).append({"at": now_text(), "status": "续传完成"})
            return result

    def _find_case_by_session(self, rows: list[dict[str, Any]], session_id: str) -> dict[str, Any]:
        for case in rows:
            if any(s.get("upload_id") == session_id for s in case.get("upload_sessions", [])):
                return case
        raise RemediationNotFound(f"上传会话不存在：{session_id}")

    @staticmethod
    def _session(case: dict[str, Any], session_id: str) -> dict[str, Any]:
        for s in case.get("upload_sessions", []):
            if s.get("upload_id") == session_id:
                return s
        raise RemediationNotFound(f"上传会话不存在：{session_id}")

    # ============================ 验签（验收端 / 离线终端 / 接班） ============================

    def sign_point(self, ref: Any, point_code: Any, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(MODULE) as rows:
            case = self._resolve_case(rows, ref)
            point = self._point(case, point_code)
            ev = self._latest_evidence(case, point)
            if ev is None:
                raise RemediationRejected(
                    f"{point_code} 尚无现场证据，不能验签；请先收证（上传照片）")
            return self._apply_verification(case, point, ev, body)

    def sign_evidence(self, evidence_no: str, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(MODULE) as rows:
            case, ev = self._find_evidence_any_case(rows, evidence_no)
            point = self._point(case, ev["point_code"])
            return self._apply_verification(case, point, ev, body)

    def terminal_backfill(self, terminal_id: str, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(MODULE) as rows:
            ref = body.get("case_code") or body.get("case_ref") or "E5"
            case = self._resolve_case(rows, ref)
            code = str(body.get("point_code") or "").strip().upper()
            point = self._point(case, code)
            ev = self._evidence(case, body["evidence_no"]) if body.get("evidence_no") \
                else self._latest_evidence(case, point)
            if ev is None:
                raise RemediationRejected(f"离线终端 {terminal_id} 回填失败：{code} 没有可核验证据")
            fill_body = {**body, "terminal_id": terminal_id,
                         "channel": "离线复核终端",
                         "operator": body.get("operator") or f"离线复核终端 {terminal_id}"}
            return self._apply_verification(case, point, ev, fill_body)

    def _apply_verification(self, case: dict[str, Any], point: dict[str, Any],
                            ev: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
        code = point["point_code"]
        supplied = body.get("signature") or body.get("sign")
        terminal_id = body.get("terminal_id")
        channel = str(body.get("channel") or ("离线复核终端" if terminal_id else "异步验收端"))
        operator = str(body.get("operator") or (
            f"离线复核终端 {terminal_id}" if terminal_id else "验收端自动验签服务"))
        manifest = self._manifest_text(case, ev)
        at = now_text()

        if supplied:
            # 离线终端回填：对终端提交的签名做真实重算校验。
            valid = verify_signature(manifest, str(supplied))
            signature = str(supplied).strip().lower()
            mode = "终端签名回填校验"
        else:
            # 验收端异步出签：服务端以共享密钥签发并立即真实验证。
            signature = sign_text(manifest)
            valid = verify_signature(manifest, signature)
            mode = "验收端出签并自验"
            if not valid:  # 理论不可达，防御性闸门
                raise RemediationRejected("验签服务自校验失败，本次验签无效")

        vf_no = self._next_no(case, f"VF:{case['case_code']}:{code}:{today_compact()}",
                              f"VF-{case['case_code']}-{code}")
        vf = {
            "verification_id": vf_no,
            "case_code": case["case_code"],
            "point_code": code,
            "evidence_no": ev["evidence_no"],
            "channel": channel,
            "verifier": operator,
            "terminal_id": terminal_id,
            "operator": operator,
            "algorithm": SIGN_ALGORITHM,
            "manifest": manifest,
            "signature": signature,
            "status": "已验签" if valid else "验签失败",
            "valid": valid,
            "mode": mode,
            "signed_at": body.get("signed_at") or at,
            "verified_at": at,
            "result": (
                f"验签通过：{mode}，{SIGN_ALGORITHM} 重算比对成功，"
                f"证据与 {case['case_code']}/{code} 绑定一致"
                if valid else
                "验签失败：提交签名与证据绑定清单重算结果不一致，该点位仍视为未验签"
            ),
        }
        case.setdefault("verifications", []).append(vf)
        if vf_no not in point.setdefault("verification_ids", []):
            point["verification_ids"].append(vf_no)
        ev["sign_status"] = "已验签" if valid else "验签失败"

        if valid:
            for task in case.get("tasks", []):
                if task.get("point_code") == code and task.get("kind") == "验签" \
                        and task.get("status") != "已完成":
                    task["status"] = "已完成"
                    task["completed_at"] = at
                    task["verification_id"] = vf_no
                    task["completed_by"] = operator
                    if not task.get("assignee") or task.get("assignee") == "验收端自动验签服务":
                        task["assignee"] = operator
            self._add_event(case, operator, "验签",
                            f"{code} 证据 {ev['evidence_no']} 完成真实验签：{vf_no}（{channel}）")
            gate = self.point_gate(case, point)
            point["status"] = gate["status"]
            return {
                "ok": True,
                "message": f"{code} 证据 {ev['evidence_no']} 验签通过（{SIGN_ALGORITHM}，签名已重算校验）。",
                "verification": self._verification_view(vf),
                "evidence": self.evidence_view(case, ev),
                "point_gate": gate,
                "return_to": f"/remediation/cases/{case['case_code']}",
            }

        self._add_event(case, operator, "验签失败",
                        f"{code} 证据 {ev['evidence_no']} 回填签名校验失败：{vf_no}")
        point["status"] = POINT_WAIT_SIGN
        return {
            "ok": False,
            "message": f"{code} 验签结果校验失败：签名与 {case['case_code']}/{code} 证据清单不匹配，"
                       f"不能作为结案点位证明；请在原申请重新补验。",
            "verification": self._verification_view(vf),
            "evidence": self.evidence_view(case, ev),
            "point_gate": self.point_gate(case, point),
        }

    def live_verify_evidence_no(self, evidence_no: str) -> dict[str, Any]:
        for case in self._cases():
            try:
                ev = self._evidence(case, evidence_no)
            except RemediationNotFound:
                continue
            valid, latest, manifest = self.live_check_evidence(case, ev)
            return {
                "ok": True,
                "evidence_no": evidence_no,
                "case_code": case["case_code"],
                "point_code": ev["point_code"],
                "valid": valid,
                "algorithm": SIGN_ALGORITHM,
                "manifest": manifest,
                "signature": (latest or {}).get("signature"),
                "verification_id": (latest or {}).get("verification_id"),
                "checked_at": now_text(),
                "message": "真实验签结果：签名重算比对通过" if valid else "真实验签结果：无有效签名或校验失败",
            }
        raise RemediationNotFound(f"证据号不存在：{evidence_no}")

    def get_evidence_detail(self, evidence_no: str) -> dict[str, Any]:
        for case in self._cases():
            try:
                ev = self._evidence(case, evidence_no)
            except RemediationNotFound:
                continue
            return {
                "ok": True,
                "case_code": case["case_code"],
                "point_code": ev["point_code"],
                "evidence": self.evidence_view(case, ev),
            }
        raise RemediationNotFound(f"证据号不存在：{evidence_no}")

    def validate_proof(self, ref: Any, point_code: Any, proof: dict[str, Any] | None) -> dict[str, Any]:
        """供结案前单独校验一份点位证明：评估/点位归属 + 真实验签。"""
        case = self._resolve_case(self._cases(), ref)
        point = self._point(case, point_code)
        pg = self.point_gate(case, point)
        checked = self._build_point_proof(case, point, pg, proof or None)
        return {
            "ok": True,
            "valid": True,
            "message": f"点位 {point['point_code']} 证明校验通过：证据与 {case['case_code']}/{point['point_code']} 绑定且签名有效",
            "proof": checked,
            "point_gate": pg,
        }

    def evidence_manifest(self, evidence_no: str) -> dict[str, Any]:
        for case in self._cases():
            try:
                ev = self._evidence(case, evidence_no)
            except RemediationNotFound:
                continue
            manifest = self._manifest_text(case, ev)
            return {"ok": True, "evidence_no": evidence_no, "manifest": manifest,
                    "algorithm": SIGN_ALGORITHM,
                    "fields": evidence_manifest(case["case_code"],
                                               case.get("assessment_code", case["case_code"]), ev)}
        raise RemediationNotFound(f"证据号不存在：{evidence_no}")

    def get_photo(self, evidence_no: str) -> tuple[bytes, str, str]:
        for case in self._cases():
            try:
                ev = self._evidence(case, evidence_no)
            except RemediationNotFound:
                continue
            b64 = ev.get("content_b64")
            if not b64:
                raise RemediationNotFound(f"证据 {evidence_no} 未留存照片原件")
            return base64.b64decode(b64), str(ev.get("content_type") or "image/png"), evidence_no
        raise RemediationNotFound(f"证据号不存在：{evidence_no}")

    def _find_evidence_any_case(self, rows: list[dict[str, Any]], evidence_no: str
                                 ) -> tuple[dict[str, Any], dict[str, Any]]:
        for case in rows:
            for ev in case.get("evidence", []):
                if ev.get("evidence_no") == evidence_no:
                    return case, ev
        raise RemediationNotFound(f"证据号不存在：{evidence_no}")

    @staticmethod
    def _latest_evidence(case: dict[str, Any], point: dict[str, Any]) -> dict[str, Any] | None:
        nos = set(point.get("evidence_nos", []))
        evs = [ev for ev in case.get("evidence", []) if ev.get("evidence_no") in nos]
        return evs[-1] if evs else None

    # ============================ 经办结论（对照整改要求确认） ============================

    def submit_conclusion(self, ref: Any, point_code: Any, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(MODULE) as rows:
            case = self._resolve_case(rows, ref)
            point = self._point(case, point_code)
            result = str(body.get("result") or body.get("conclusion_result") or "完成").strip()
            if result not in ("完成", "不通过", "合格", "通过"):
                raise RemediationRejected("经办结论结果只能是「完成」或「不通过」")
            normalized = "完成" if result in ("完成", "合格", "通过") else "不通过"
            text = str(body.get("conclusion") or body.get("remark") or "").strip()
            actor = str(body.get("operator") or point.get("responsible") or "经办人")
            ev = self._latest_evidence(case, point)
            if ev is None:
                raise RemediationRejected(
                    f"{point_code} 还没有现场证据，无法对照整改要求确认；请先收证")
            if normalized == "完成" and not text:
                text = f"已对照整改要求「{point.get('requirement','')}」核验现场证据，整改到位，同意办结。"
            at = now_text()
            point["conclusion_result"] = normalized
            point["conclusion"] = text
            point["concluded_by"] = actor
            point["concluded_at"] = at

            for task in case.get("tasks", []):
                if task.get("point_code") == point_code and task.get("kind") == "经办结论" \
                        and task.get("status") != "已完成":
                    task["status"] = "已完成" if normalized == "完成" else "处理中"
                    task["completed_at"] = at if normalized == "完成" else None
                    task["assignee"] = actor

            gate = self.point_gate(case, point)
            point["status"] = gate["status"]
            self._add_event(
                case, actor, "经办结论",
                f"{point_code} 对照整改要求确认现场证据，经办结论：{normalized}"
                + (f"（{text}）" if text else ""),
            )
            if normalized == "不通过":
                # 重新打开收证/验签任务，交给实际补验经办人
                for task in case.get("tasks", []):
                    if task.get("point_code") == point_code and task.get("kind") in ("收证", "验签"):
                        task["status"] = "待处理" if task["kind"] == "收证" else "待领取"
                        task["assignee"] = None if task["kind"] == "验签" else task.get("assignee")
            return {
                "ok": True,
                "message": f"{point_code} 经办结论已记录：{normalized}。"
                           + ("该点位已具备结案条件之一。" if gate["ready_for_closure"]
                              else f"当前闸门：{'、'.join(gate['missing']) or '已完成'}。"),
                "point": {k: v for k, v in point.items()},
                "point_gate": gate,
                "case_gate": self.case_gate(case),
                "return_to": f"/remediation/cases/{case['case_code']}",
            }

    # ============================ 班组任务领取 / 完成 ============================

    def claim_task(self, task_id: str, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(MODULE) as rows:
            case = self._find_case_by_task(rows, task_id)
            task = self._task(case, task_id)
            if task.get("status") == "已完成":
                return {"ok": False, "message": f"任务 {task_id} 已完成，无需领取", "task": dict(task)}
            assignee = str(body.get("assignee") or body.get("operator")
                           or case.get("compliance_successor") or "合规接班")
            task["assignee"] = assignee
            task["status"] = "处理中"
            task["claimed_at"] = now_text()
            task["claim_channel"] = body.get("channel") or "合规接班领取"
            self._add_event(case, assignee, "领取核验事项",
                            f"任务 {task_id}（{task.get('title','')}）由 {assignee} 领取办理")
            return {"ok": True, "message": f"{assignee} 已领取任务 {task_id}", "task": dict(task)}

    def complete_task(self, task_id: str, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(MODULE) as rows:
            case = self._find_case_by_task(rows, task_id)
            task = self._task(case, task_id)
            if task.get("kind") == "验签":
                vid = body.get("verification_id")
                vf = self._verification(case, vid) if vid else None
                if vf is None or not vf.get("valid"):
                    raise RemediationRejected(
                        "验签任务必须关联一份真实验签通过的记录；请先调用验签/终端回填")
                task["verification_id"] = vf["verification_id"]
            task["status"] = "已完成"
            task["completed_at"] = now_text()
            task["completed_by"] = str(body.get("operator") or task.get("assignee") or "经办人")
            if body.get("note"):
                task["note"] = str(body["note"])
            self._add_event(case, task["completed_by"], "任务完成",
                            f"任务 {task_id} 已完成：{task.get('title','')}")
            return {"ok": True, "message": f"任务 {task_id} 已完成", "task": dict(task)}

    def _find_case_by_task(self, rows: list[dict[str, Any]], task_id: str) -> dict[str, Any]:
        for case in rows:
            if any(t.get("task_id") == task_id for t in case.get("tasks", [])):
                return case
        raise RemediationNotFound(f"班组任务不存在：{task_id}")

    # ============================ 结案请求（检查负责人，可先到） ============================

    def request_close(self, ref: Any, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(MODULE) as rows:
            case = self._resolve_case(rows, ref)
            gate = self.case_gate(case)
            actor = str(body.get("operator") or case.get("inspection_lead") or "检查负责人")
            req_no = self._next_no(case, f"CR:{case['case_code']}:{today_compact()}",
                                   f"CR-{case['case_code']}")
            at = now_text()
            request = {
                "request_id": req_no,
                "case_code": case["case_code"],
                "audit_check_id": body.get("audit_check_id") or case.get("audit_check_id"),
                "requested_by": actor,
                "role": "检查负责人",
                "requested_at": at,
                "note": str(body.get("note") or body.get("remark") or "检查负责人申请提交结案"),
                "state": "可办理结案" if gate["all_points_ready"] else "等待点位完成",
                "closable": gate["all_points_ready"],
                "unfinished_points": [
                    {k: g[k] for k in ("point_code", "point_name", "missing", "responsible",
                                       "next_task_id", "status")}
                    for g in gate["unfinished_points"]
                ],
            }
            case.setdefault("close_requests", []).append(request)

            # 结案请求先到：为未完成的验签点位确保存在可领取/可回填任务，并给出交接对象。
            handoff = []
            for pg in gate["unfinished_points"]:
                code = pg["point_code"]
                if "验签" in pg["missing"]:
                    vtask = next((t for t in case["tasks"]
                                  if t.get("point_code") == code and t.get("kind") == "验签"), None)
                    if vtask is None:
                        vtask = {
                            "task_id": f"T-{case['case_code']}-{code}-VERIFY-{len(case['tasks']) + 1}",
                            "case_code": case["case_code"], "point_code": code, "kind": "验签",
                            "title": f"{code} 证据真实验签（离线终端回填或合规接班领取）",
                            "assignee": None, "role": "核验经办人",
                            "terminal_id": case.get("offline_terminal_id"),
                            "candidates": [
                                f"{case.get('offline_terminal_id')} 离线复核终端（{case.get('offline_terminal_operator')}）",
                                f"合规接班 {case.get('compliance_successor')}",
                            ],
                            "status": "待领取", "created_at": at,
                        }
                        case["tasks"].append(vtask)
                    handoff.append({
                        "point_code": code, "hand_to": vtask.get("assignee")
                        or f"{case.get('offline_terminal_id')} 离线复核终端回填，或合规接班 {case.get('compliance_successor')} 另领核验事项",
                        "task_id": vtask["task_id"], "action": "补验签",
                    })
                if "现场证据" in pg["missing"]:
                    handoff.append({
                        "point_code": code, "hand_to": pg["responsible"],
                        "task_id": pg["next_task_id"], "action": "补报证据",
                    })
                if "经办结论" in pg["missing"]:
                    handoff.append({
                        "point_code": code, "hand_to": pg["responsible"],
                        "task_id": f"T-{case['case_code']}-{code}-CONCLUSION", "action": "补经办结论",
                    })

            close_task = next((t for t in case["tasks"] if t.get("kind") == "结案办理"), None)
            if close_task and not gate["all_points_ready"]:
                close_task["status"] = "等待前置点位"
                close_task["last_request_id"] = req_no

            self._add_event(
                case, actor, "结案请求",
                f"检查负责人提交结案请求 {req_no}："
                + ("P1/P2 均已验签且有经办结论，可由合规人员办理结案。"
                   if gate["all_points_ready"]
                   else "P2 等点位尚未完成（" + "、".join(
                       f"{g['point_code']}缺{'/'.join(g['missing'])}" for g in gate["unfinished_points"])
                   + "）；请求先登记，回到原申请把未完成点位交给实际补验经办人。"),
            )
            case["status"] = self._derived_case_status(case, gate)
            return {
                "ok": True,
                "accepted": True,
                "request_id": req_no,
                "message": (
                    f"结案请求 {req_no} 已受理：两个点位均满足闸门，可在合规检查记录上「办理结案」签出回执。"
                    if gate["all_points_ready"] else
                    f"结案请求 {req_no} 先到并已登记，但 {len(gate['unfinished_points'])} 个点位尚未真正完成；"
                    f"已回到原申请 E5，未完成点位已交给实际需要补验的经办人，全部完成后才可签出闭环回执。"
                ),
                "closable": gate["all_points_ready"],
                "close_request": request,
                "unfinished_points": request["unfinished_points"],
                "handoff": handoff,
                "remaining_actors": self._remaining_actors(case, gate),
                "return_to": f"/remediation/cases/{case['case_code']}",
                "original_application": {"module": "env_assess",
                                         "env_assess_id": case.get("env_assess_id"),
                                         "path": "/env_assess"},
                "compliance_action": "合规人员在检查记录上执行动作「办理结案」，并附 P1/P2 验签点位证明",
                "case": self.case_view(case)["case"],
            }

    # ============================ 结案回执（合规办理，严格闸门） ============================

    def issue_receipt(self, ref: Any, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(MODULE) as rows:
            case = self._resolve_case(rows, ref)
            gate = self.case_gate(case)
            if case.get("receipt"):
                receipt = case["receipt"]
                return {
                    "ok": True, "already_issued": True,
                    "message": f"案件 {case['case_code']} 已签出整改闭环回执 {receipt['receipt_no']}，无需重复结案",
                    "receipt": self.receipt_view(receipt),
                    "case": self.case_view(case)["case"],
                }

            proofs_in = {str(p.get("point_code", "")).upper(): p
                         for p in (body.get("proofs") or []) if isinstance(p, dict)}
            operator = str(body.get("operator") or case.get("compliance_officer") or "合规人员")
            audit_check_id = body.get("audit_check_id") or case.get("audit_check_id")

            point_proofs = []
            for point in case.get("points", []):
                code = point["point_code"]
                pg = self.point_gate(case, point)
                if point.get("conclusion_result") != "完成":
                    raise RemediationRejected(
                        f"点位 {code} 还没有经办结论，不能给全案出具已结回执；"
                        f"请回到原申请 {case['case_code']} 由 {point.get('responsible')} 补经办结论。",
                        extra={"unfinished_points": [g for g in gate["unfinished_points"]]})
                proof_in = proofs_in.get(code)
                proof = self._build_point_proof(case, point, pg, proof_in)
                point_proofs.append({
                    "point_code": code,
                    "point_name": point.get("point_name"),
                    "evidence_no": proof["evidence_no"],
                    "verification_id": proof["verification_id"],
                    "signature": proof["signature"],
                    "algorithm": SIGN_ALGORITHM,
                    "signature_valid": True,
                    "conclusion_by": point.get("concluded_by"),
                    "concluded_at": point.get("concluded_at"),
                    "conclusion": point.get("conclusion"),
                    "requirement": point.get("requirement"),
                })

            receipt_no = self._next_no(case, f"HZ:{case['case_code']}:{today_compact()}",
                                       f"ZGHB-{case['case_code']}")
            issued_at = now_text()
            receipt = {
                "receipt_no": receipt_no,
                "title": "整改闭环回执",
                "case_code": case["case_code"],
                "case_no": case.get("case_no"),
                "acceptance_form_no": case.get("acceptance_form_no"),
                "assessment_code": case.get("assessment_code", case["case_code"]),
                "env_assess_id": case.get("env_assess_id"),
                "audit_check_id": int(audit_check_id) if str(audit_check_id).isdigit() else audit_check_id,
                "issued_at": issued_at,
                "issuer": operator,
                "issuer_role": "合规人员",
                "point_proofs": point_proofs,
                "status": "已签出",
                "note": str(body.get("remark") or body.get("note") or
                            "合规检查凭 P1、P2 两份真实验签后的点位证明办理结案"),
            }
            manifest = canonical_json(receipt_manifest(receipt))
            receipt["manifest"] = manifest
            receipt["signature"] = sign_text(manifest)
            receipt["algorithm"] = SIGN_ALGORITHM
            receipt["signature_valid"] = verify_signature(manifest, receipt["signature"])

            case["receipt"] = receipt
            case["status"] = "已结案"
            for task in case.get("tasks", []):
                if task.get("kind") == "结案办理":
                    task["status"] = "已完成"
                    task["completed_at"] = issued_at
                    task["completed_by"] = operator
                    task["receipt_no"] = receipt_no
            self._add_event(
                case, operator, "结案回执",
                f"合规人员 {operator} 在检查记录 {audit_check_id} 上办理结案，"
                f"使用 P1/P2 两个验签后的点位证明签出整改闭环回执 {receipt_no}",
            )
            result = {
                "ok": True,
                "message": f"整改闭环回执 {receipt_no} 已签出：P1、P2 均经真实验签且有经办结论，"
                           f"合规检查记录 {audit_check_id} 可凭此回执办理结案并同步合规待办。",
                "receipt": self.receipt_view(receipt),
                "case": self.case_view(case)["case"],
                "audit_check_id": audit_check_id,
            }
            sync_needed = bool(body.get("sync_compliance", True))

        # remediation 事务提交后，再用独立事务同步 audit_check，避免嵌套写锁。
        if sync_needed:
            result["audit"] = self.sync_audit_check(audit_check_id, receipt)
        return result

    def _build_point_proof(self, case: dict[str, Any], point: dict[str, Any],
                            pg: dict[str, Any], proof_in: dict[str, Any] | None) -> dict[str, Any]:
        code = point["point_code"]
        # 选定证据：客户端指定或该点位最新证据
        if proof_in and proof_in.get("evidence_no"):
            ev = self._evidence(case, proof_in["evidence_no"])
            if ev.get("case_code") != case["case_code"] or ev.get("point_code") != code:
                raise RemediationRejected(
                    f"证据 {ev.get('evidence_no')} 属于评估 {ev.get('case_code')} / 点位 {ev.get('point_code')}，"
                    f"不能用于关闭评估 {case['case_code']} 的点位 {code}；"
                    f"P1 的证据即使内容相似也不能关闭 P2。",
                    extra={"scope_mismatch": {"provided": ev.get("evidence_no"),
                                              "provided_point": ev.get("point_code"),
                                              "required_point": code}})
        else:
            ev = self._latest_evidence(case, point)
            if ev is None:
                raise RemediationRejected(f"点位 {code} 缺少证据，无法生成点位证明")

        valid, vf, manifest = self.live_check_evidence(case, ev)
        if not valid or vf is None:
            raise RemediationRejected(
                f"点位 {code} 的证据 {ev['evidence_no']} 没有通过真实验签，"
                f"不能作为结案点位证明；请先完成验签。")

        # 客户端若同时出示签名，必须与服务端重算结果一致（第二处真实验签校验）。
        if proof_in and proof_in.get("signature"):
            if not verify_signature(manifest, str(proof_in["signature"])):
                raise RemediationRejected(
                    f"点位 {code} 提交的点位证明签名校验失败，结案被拒绝。")
        if proof_in and proof_in.get("verification_id"):
            vid = str(proof_in["verification_id"])
            if vid != vf["verification_id"]:
                try:
                    supplied_vf = self._verification(case, vid)
                except RemediationNotFound:
                    raise RemediationRejected(f"点位 {code} 证明引用的验签记录 {vid} 不存在")
                if supplied_vf.get("evidence_no") != ev["evidence_no"]:
                    raise RemediationRejected(
                        f"验签记录 {vid} 不属于点位 {code} 的证据 {ev['evidence_no']}，结案被拒绝。")
                if not verify_signature(manifest, supplied_vf.get("signature")):
                    raise RemediationRejected(f"点位 {code} 验签记录 {vid} 的签名校验失败，结案被拒绝。")
                vf = supplied_vf

        return {
            "point_code": code,
            "evidence_no": ev["evidence_no"],
            "verification_id": vf["verification_id"],
            "signature": vf["signature"],
        }

    def receipt_view(self, receipt: dict[str, Any]) -> dict[str, Any]:
        view = dict(receipt)
        manifest = receipt.get("manifest") or canonical_json(receipt_manifest(receipt))
        view["signature_valid"] = verify_signature(manifest, receipt.get("signature"))
        for proof in view.get("point_proofs", []):
            # 点位证明签名的真实性在签发时已校验；读取时再按其证据清单复核一次。
            case = next((c for c in self._cases() if c["case_code"] == receipt["case_code"]), None)
            if case:
                try:
                    ev = self._evidence(case, proof["evidence_no"])
                    ok, _, _ = self.live_check_evidence(case, ev)
                    proof["signature_valid"] = ok
                except RemediationNotFound:
                    proof["signature_valid"] = False
        return view

    def get_receipt(self, receipt_no: str) -> dict[str, Any]:
        for case in self._cases():
            if case.get("receipt") and case["receipt"]["receipt_no"] == receipt_no:
                return {"ok": True, "receipt": self.receipt_view(case["receipt"]),
                        "case_code": case["case_code"]}
        raise RemediationNotFound(f"整改闭环回执不存在：{receipt_no}")

    def get_case_receipt(self, ref: Any) -> dict[str, Any]:
        case = self.get_case(ref)["case"]
        if not case.get("receipt"):
            return {"ok": False, "message": f"案件 {case['case_code']} 尚未签出整改闭环回执",
                    "receipt": None, "return_to": f"/remediation/cases/{case['case_code']}"}
        return {"ok": True, "receipt": case["receipt"], "case_code": case["case_code"]}

    # ============================ 合规待办同步 ============================

    def sync_audit_check(self, audit_check_id: Any, receipt: dict[str, Any] | None = None) -> dict[str, Any]:
        """回执签发后，把结案状态同步到合规检查记录（合规待办）。独立事务顺序提交。"""
        with store.edit("audit_check") as rows:
            row = next((r for r in rows if int(r.get("id", -1)) == int(audit_check_id)), None)
            if row is None:
                raise RemediationNotFound(f"合规检查记录 {audit_check_id} 不存在")
            if receipt is None:
                case = self._resolve_case(self._cases(), row.get("闭环案件") or row.get("关联评估") or "E5")
                if not case.get("receipt"):
                    raise RemediationRejected("案件尚未签出整改闭环回执，不能同步结案状态到合规待办")
                receipt = case["receipt"]
            row["status"] = "已确认"
            row["pending"] = False
            row["abnormal"] = False
            row["闭环状态"] = "已闭环"
            row["整改闭环回执编号"] = receipt["receipt_no"]
            row["结案时间"] = receipt["issued_at"]
            row["结案办理人"] = receipt.get("issuer")
            row["检查结论"] = (
                f"已凭整改闭环回执 {receipt['receipt_no']} 办理结案："
                f"E5 的 P1/P2 两个取样点均完成现场证据验签与经办结论"
            )
            history = row.setdefault("流转记录", [])
            history.append({"at": now_text(), "action": "同步整改闭环回执",
                            "receipt_no": receipt["receipt_no"],
                            "operator": receipt.get("issuer", "合规系统")})
            return dict(row)

    def sync_compliance(self, ref: Any) -> dict[str, Any]:
        with store.edit(MODULE) as rows:
            case = self._resolve_case(rows, ref)
            if not case.get("receipt"):
                gate = self.case_gate(case)
                raise RemediationRejected(
                    "各点位整改尚未全部真实完成，不能把结案状态同步到合规待办",
                    extra={"gate": gate})
            receipt = case["receipt"]
            audit_id = case.get("audit_check_id")
        audit = self.sync_audit_check(audit_id, receipt)
        return {"ok": True, "message": f"合规检查记录 {audit_id} 已同步为已结案，回执 {receipt['receipt_no']}",
                "audit": audit, "receipt": self.receipt_view(receipt)}

    # ============================ 合规检查动作编排（供 AuditCheckService 调用） ============================

    def handle_audit_action(self, audit_id: int, action: str, payload: Any) -> tuple[dict[str, Any] | None, str]:
        data = payload_data(payload)
        audit = store.find("audit_check", int(audit_id))
        if audit is None:
            return None, f"检查记录 {audit_id} 不存在"
        case_ref = data.get("case_code") or audit.get("闭环案件") or audit.get("关联评估") or "E5"

        closure_actions = {
            "办理结案", "结案", "整改结案", "确认结案",
            "出具整改闭环回执", "签出闭环回执", "生成整改闭环回执", "办理整改闭环",
        }
        request_actions = {"提交结案请求", "申请结案", "提交结案"}
        sync_actions = {"同步整改闭环", "同步合规待办", "同步结案状态"}
        view_actions = {"查看整改回执", "查看闭环回执", "查看现场验收联单"}

        if action in closure_actions:
            try:
                result = self.issue_receipt(case_ref, {**data, "audit_check_id": audit_id})
            except RemediationRejected as exc:
                return None, exc.message
            return store.find("audit_check", int(audit_id)), result["message"]

        if action in request_actions:
            result = self.request_close(case_ref, {**data, "audit_check_id": audit_id})
            return result["case"], result["message"]

        if action in sync_actions:
            try:
                result = self.sync_compliance(case_ref)
            except RemediationRejected as exc:
                return None, exc.message
            return result["audit"], result["message"]

        if action in view_actions:
            result = self.get_case_receipt(case_ref)
            if result.get("receipt"):
                return audit, f"整改闭环回执 {result['receipt']['receipt_no']} 已签出"
            case_view = self.get_case(case_ref)["case"]
            return audit, f"案件 {case_ref} 当前状态：{case_view['status']}；" + (
                "P1/P2 闸门未全部就绪" if not case_view["gate"]["all_points_ready"] else "可办理结案")

        return None, f"动作「{action}」不受整改闭环编排支持"

    def handle_env_assess_action(self, assess_id: int, action: str, payload: Any
                                 ) -> tuple[dict[str, Any] | None, str]:
        """环境评估原申请上的整改闭环动作：对照要求确认证据/经办结论、查看联单。"""
        data = payload_data(payload)
        assess = store.find("env_assess", int(assess_id))
        if assess is None:
            return None, f"评估报告 {assess_id} 不存在"
        case_ref = data.get("case_code") or assess.get("整改闭环案件") or assess.get("评估编号") or "E5"
        point_code = str(data.get("point_code") or "P2").strip().upper()

        conclusion_actions = {
            "确认现场证据", "对照整改要求确认证据", "确认整改现场证据",
            "提交点位经办结论", "出具经办结论", "确认整改", "整改确认", "提交整改结论",
        }
        if action in conclusion_actions:
            body = {**data, "result": data.get("result") or "完成"}
            try:
                result = self.submit_conclusion(case_ref, point_code, body)
            except RemediationRejected as exc:
                return None, exc.message
            return result["point"], result["message"]

        # 查看 / 发起联单：种子已建 E5 联单，这里幂等返回原申请对照视图。
        view = self.get_case(case_ref)["case"]
        message = (
            f"环境评估 {assess.get('评估编号') or assess_id} 的现场验收联单 {view['acceptance_form_no']}："
            f"P1/P2 状态 " + "、".join(f"{p['point_code']}={p['gate']['status']}" for p in view["points"])
        )
        return assess, message


remediation_svc = RemediationService()
