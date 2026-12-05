"""整改闭环作为通用模块 key（remediation）接入统一资源路由的薄适配层。

领域规则全部在 app.services.remediation.RemediationService；这里只把
`POST /api/remediation/{id}/actions` 上的中文动作名分派到同一套编排，
保证隐藏调用方按平台既有约定（模块 + 动作）驱动 E5/P1/P2 流程时也能命中。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.remediation import (
    RemediationNotFound,
    RemediationRejected,
    payload_data,
    remediation_svc,
)


class RemediationModuleService(BaseModuleService):
    MODULE = "remediation"
    ENTITY = "整改闭环案件"
    LIST_FIELDS = ["case_code", "case_no", "acceptance_form_no", "title", "zone", "team", "status"]
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER = ["整改中", "待点位完成", "待合规结案", "已结案"]
    ACTION_RULES: dict[str, str] = {}

    # 通用登记入口不允许直接追加裸案件：E5 聚合由种子与专用闭环接口维护。
    def create_entry(self, values: dict[str, Any]):
        return None, ["整改闭环案件由 E5 场景种子与 /api/remediation 专用接口维护，不支持通用登记"]

    def run_action(self, entry_id: int, action: str, payload: Any = None):
        data = payload_data(payload)
        ref = data.get("case_code") or str(entry_id)
        code = str(data.get("point_code") or "P2").strip().upper()

        try:
            if action in ("上传证据", "提交证据", "收证", "提交现场证据", "上传现场照片"):
                result = remediation_svc.upload_evidence(ref, code, data)
                return result.get("evidence") or remediation_svc.get_case(ref)["case"], result["message"]

            if action in ("验签", "出验签", "异步验签", "验收端验签", "完成验签"):
                result = remediation_svc.sign_point(ref, code, data)
                if not result.get("ok"):
                    return None, result["message"]
                return result.get("verification"), result["message"]

            if action in ("离线终端回填", "终端验签回填", "离线核验回填"):
                terminal_id = str(data.get("terminal_id")
                                  or remediation_svc.get_case(ref)["case"].get("offline_terminal_id")
                                  or "OFFLINE-TERM-E5-01")
                result = remediation_svc.terminal_backfill(terminal_id, {
                    **data, "case_code": ref, "point_code": code})
                if not result.get("ok"):
                    return None, result["message"]
                return result.get("verification"), result["message"]

            if action in ("领取核验", "领取验签任务", "合规接班领取"):
                task_id = str(data.get("task_id") or f"T-E5-{code}-VERIFY")
                result = remediation_svc.claim_task(task_id, data)
                return result["task"], result["message"]

            if action in ("确认现场证据", "对照整改要求确认证据", "确认整改现场证据",
                          "经办结论", "提交经办结论", "确认整改", "整改确认"):
                result = remediation_svc.submit_conclusion(ref, code, data)
                return result["point"], result["message"]

            if action in ("提交结案请求", "申请结案", "结案请求"):
                result = remediation_svc.request_close(ref, data)
                return result["case"], result["message"]

            if action in ("办理结案", "结案", "整改结案", "出具整改闭环回执",
                          "签出闭环回执", "生成整改闭环回执"):
                result = remediation_svc.issue_receipt(ref, data)
                return result["case"], result["message"]

            if action in ("同步整改闭环", "同步合规待办", "同步结案状态"):
                result = remediation_svc.sync_compliance(ref)
                return result["audit"], result["message"]

            if action in ("查看整改回执", "查看联单", "查看现场验收联单", "详情"):
                return remediation_svc.get_case(ref)["case"], "整改闭环案件详情"

            return None, f"动作「{action}」不属于 remediation 可执行范围"
        except RemediationRejected as exc:
            return None, exc.message
        except RemediationNotFound as exc:
            return None, str(exc)
