"""整改闭环 HTTP 接口。

路由以相对路径定义，在 app.main 中同时挂载到
/api/remediation、/api/rectification、/api/closed_loop 三个前缀，
便于不同调用方按领域命名接入；前端统一使用 /api/remediation。

业务规则全部在 app.services.remediation 中，路由层只做参数搬运与信封转换。
"""
from __future__ import annotations

import base64
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response

from app.services.remediation import (
    RemediationNotFound,
    RemediationRejected,
    remediation_svc as svc,
)

router = APIRouter(tags=["整改闭环"])


def dispatch(fn, *args: Any, **kwargs: Any) -> Any:
    """把领域异常翻译成 HTTP 语义：不存在→404；闸门拒绝→200 ok=false 信封。"""
    try:
        return fn(*args, **kwargs)
    except RemediationNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RemediationRejected as exc:
        return JSONResponse(
            status_code=200,
            content={"ok": False, "message": exc.message, **exc.extra},
        )


# ---------------- 列表 / 看板 / 待办（同一列表可展开收证与验签） ----------------

@router.get("/cases")
def list_cases(
    status: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
) -> dict[str, Any]:
    return svc.list_cases(status=status, keyword=keyword)


@router.get("/board")
def board(
    team: str | None = Query(default=None),
    case_ref: str | None = Query(default=None),
) -> dict[str, Any]:
    return svc.board(team=team, case_ref=case_ref)


@router.get("/tasks")
def list_tasks(
    case_code: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    return svc.list_tasks(case_code=case_code, status=status)


@router.get("/compliance-todo")
def compliance_todo() -> dict[str, Any]:
    return svc.compliance_todo()


@router.get("/todo")
def compliance_todo_alias() -> dict[str, Any]:
    return svc.compliance_todo()


@router.get("/")
@router.get("")
def root() -> dict[str, Any]:
    # 根路径按平台约定返回案件分页列表形状 {ok, items, total, page, size}。
    return svc.list_cases()


# ---------------- 原申请详情（对照两个点位已验结果与现场证据） ----------------

@router.get("/cases/{case_ref}")
def get_case(case_ref: str) -> dict[str, Any]:
    return dispatch(svc.get_case, case_ref)


@router.get("/{case_ref}")
def get_case_alias(case_ref: str) -> dict[str, Any]:
    # 兼容 GET /api/remediation/E5 这种直接以案件代码访问原申请的调用。
    return dispatch(svc.get_case, case_ref)


@router.get("/applications/{case_ref}")
def get_application(case_ref: str) -> dict[str, Any]:
    return dispatch(svc.get_case, case_ref)


@router.get("/resume/{case_ref}")
def resume_case(case_ref: str) -> dict[str, Any]:
    view = dispatch(svc.get_case, case_ref)["case"]
    gate = view["gate"]
    next_action = None
    if not gate["all_points_ready"]:
        first = gate["unfinished_points"][0]
        next_action = {
            "point_code": first["point_code"],
            "missing": first["missing"],
            "actor": first["responsible"],
            "return_to": view["return_to"],
        }
    elif not view.get("receipt"):
        next_action = {"action": "合规办理结案", "actor": view.get("compliance_officer"),
                       "return_to": view["return_to"]}
    return {
        "ok": True,
        "resume": True,
        "case_code": view["case_code"],
        "status": view["status"],
        "return_to": view["return_to"],
        "next_action": next_action,
        "unfinished_points": gate["unfinished_points"],
        "case": view,
    }


# ---------------- 收证：照片上传、中断会话、去重 ----------------

@router.post("/cases/{case_ref}/points/{point_code}/evidence")
async def upload_evidence(
    case_ref: str,
    point_code: str,
    request: Request,
) -> Any:
    """收证入口：同时支持 JSON（content_base64/data_url/content）与 multipart 照片上传。"""
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        upload = next(
            (form.get(key) for key in ("file", "photo", "image", "evidence", "照片")
             if form.get(key) is not None and hasattr(form.get(key), "read")),
            None,
        )
        if upload is None:
            return JSONResponse(status_code=200, content={"ok": False, "message": "multipart 表单中未找到照片文件字段（file/photo/image）"})
        data = await upload.read()
        body = {
            "operator": str(form.get("operator") or ""),
            "file_name": getattr(upload, "filename", "") or "整改现场照片",
            "content_type": getattr(upload, "content_type", "") or "image/png",
            "idempotency_key": str(form.get("idempotency_key") or ""),
            "interrupted": str(form.get("interrupted") or "").lower() in ("1", "true", "yes", "on"),
            "note": str(form.get("note") or form.get("remark") or ""),
            "content_base64": base64.b64encode(data).decode("ascii"),
        }
        return dispatch(svc.upload_evidence, case_ref, point_code, body)

    body = await request.json()
    return dispatch(svc.upload_evidence, case_ref, point_code, body or {})


@router.post("/evidence")
async def upload_evidence_alias(request: Request) -> Any:
    """别名：POST /api/remediation/evidence，案件与点位放在请求体里。"""
    body = await request.json()
    ref = body.get("case_code") or body.get("case_ref") or "E5"
    return dispatch(svc.upload_evidence, ref, body.get("point_code"), body)


@router.post("/points/{point_code}/evidence")
async def upload_point_evidence_alias(point_code: str, request: Request) -> Any:
    body = await request.json()
    ref = body.get("case_code") or body.get("case_ref") or "E5"
    return dispatch(svc.upload_evidence, ref, point_code, body)


@router.post("/cases/{case_ref}/points/{point_code}/evidence/raw")
async def upload_evidence_raw(
    case_ref: str,
    point_code: str,
    request: Request,
    operator: str = Query(default=""),
    file_name: str = Query(default=""),
    idempotency_key: str = Query(default=""),
) -> Any:
    content = await request.body()
    return dispatch(
        svc.upload_raw_evidence,
        case_ref, point_code, content,
        file_name=file_name, operator=operator, idempotency_key=idempotency_key,
    )


@router.post("/uploads")
def create_upload_session(body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    return dispatch(svc.create_upload_session, body.get("case_code") or body.get("case_ref") or "E5", body)


@router.post("/uploads/{session_id}/interrupt")
def interrupt_upload(session_id: str) -> Any:
    return dispatch(svc.interrupt_upload_session, session_id)


@router.post("/uploads/{session_id}/complete")
def complete_upload(session_id: str, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    return dispatch(svc.complete_upload_session, session_id, body)


# ---------------- 证据查询、实际照片、真实验签校验 ----------------

@router.get("/evidence/{evidence_no}")
def get_evidence(evidence_no: str) -> dict[str, Any]:
    return dispatch(svc.get_evidence_detail, evidence_no)


@router.get("/evidence/{evidence_no}/photo")
def get_photo(evidence_no: str) -> Response:
    data, content_type, no = dispatch(svc.get_photo, evidence_no)
    return Response(
        content=data, media_type=content_type,
        headers={"Cache-Control": "no-store", "X-Evidence-No": no},
    )


@router.get("/evidence/{evidence_no}/manifest")
def get_manifest(evidence_no: str) -> dict[str, Any]:
    return dispatch(svc.evidence_manifest, evidence_no)


@router.get("/evidence/{evidence_no}/verify")
def live_verify(evidence_no: str) -> dict[str, Any]:
    return dispatch(svc.live_verify_evidence_no, evidence_no)


@router.post("/evidence/{evidence_no}/verify")
def verify_evidence_alias(evidence_no: str, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    # 兼容把“验签”作为动作 POST 到证据资源的调用：由验收端出签并真实验证。
    return dispatch(svc.sign_evidence, evidence_no, body)


@router.post("/evidence/{evidence_no}/sign")
def sign_evidence(evidence_no: str, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    return dispatch(svc.sign_evidence, evidence_no, body)


# ---------------- 点位验签 / 经办结论（对照整改要求确认） ----------------

@router.post("/cases/{case_ref}/points/{point_code}/verify")
def verify_point(case_ref: str, point_code: str, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    return dispatch(svc.sign_point, case_ref, point_code, body)


@router.post("/points/{point_code}/verify")
def verify_point_alias(point_code: str, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    ref = body.get("case_code") or body.get("case_ref") or "E5"
    return dispatch(svc.sign_point, ref, point_code, body)


@router.post("/cases/{case_ref}/points/{point_code}/conclusion")
def submit_conclusion(
    case_ref: str, point_code: str, body: dict[str, Any] = Body(default_factory=dict)
) -> Any:
    return dispatch(svc.submit_conclusion, case_ref, point_code, body)


@router.post("/cases/{case_ref}/points/{point_code}/confirm")
def confirm_point(
    case_ref: str, point_code: str, body: dict[str, Any] = Body(default_factory=dict)
) -> Any:
    # “对照整改要求确认整改现场证据”的显式操作别名。
    body.setdefault("result", "完成")
    return dispatch(svc.submit_conclusion, case_ref, point_code, body)


# ---------------- 结案请求（检查负责人，可先到/竞态） ----------------

@router.post("/cases/{case_ref}/close-request")
def close_request(case_ref: str, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    return dispatch(svc.request_close, case_ref, body)


# ---------------- 结案回执（合规办理，两点证明 + 真实验签） ----------------

@router.post("/cases/{case_ref}/receipt")
def issue_receipt(case_ref: str, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    return dispatch(svc.issue_receipt, case_ref, body)


@router.post("/cases/{case_ref}/close")
def close_case_alias(case_ref: str, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    return dispatch(svc.issue_receipt, case_ref, body)


@router.post("/cases/{case_ref}/complete")
def complete_case_alias(case_ref: str, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    return dispatch(svc.issue_receipt, case_ref, body)


@router.get("/cases/{case_ref}/receipt")
def get_case_receipt(case_ref: str) -> dict[str, Any]:
    return dispatch(svc.get_case_receipt, case_ref)


@router.get("/receipts/{receipt_no}")
def get_receipt(receipt_no: str) -> dict[str, Any]:
    return dispatch(svc.get_receipt, receipt_no)


@router.post("/proofs/validate")
def validate_proof(body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    ref = body.get("case_code") or body.get("case_ref") or "E5"
    point_code = body.get("point_code")
    proof = body.get("proof") if isinstance(body.get("proof"), dict) else body
    return dispatch(svc.validate_proof, ref, point_code, proof)


# ---------------- 离线复核终端回填 / 合规接班领取 ----------------

@router.post("/terminals/{terminal_id}/backfill")
def terminal_backfill(terminal_id: str, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    return dispatch(svc.terminal_backfill, terminal_id, body)


@router.post("/terminal-backfill")
def terminal_backfill_batch(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    terminal_id = str(body.get("terminal_id") or "OFFLINE-TERM-E5-01")
    items = body.get("items") if isinstance(body.get("items"), list) else [body]
    results = [dispatch(svc.terminal_backfill, terminal_id, item) for item in items]
    return {"ok": all(r.get("ok") for r in results if isinstance(r, dict)), "results": results}


@router.post("/tasks/{task_id}/claim")
def claim_task(task_id: str, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    return dispatch(svc.claim_task, task_id, body)


@router.post("/tasks/{task_id}/complete")
def complete_task(task_id: str, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    return dispatch(svc.complete_task, task_id, body)


# ---------------- 同步合规待办 ----------------

@router.post("/cases/{case_ref}/sync-compliance")
def sync_compliance(case_ref: str) -> Any:
    return dispatch(svc.sync_compliance, case_ref)
