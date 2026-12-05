"""合规检查领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

整改闭环相关动作（办理结案 / 提交结案请求 / 同步整改闭环）不走通用状态机，
而是编排 remediation 领域服务：必须核对 E5 下 P1/P2 两点的真实验签与经办
结论，凭两份点位证明签出整改闭环回执后，才把检查记录同步为已结案。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.remediation import AUDIT_REMEDIATION_ACTIONS, remediation_svc


class AuditCheckService(BaseModuleService):
    MODULE = "audit_check"
    ENTITY = "检查记录"
    OPERATION_TERM = "提交确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["检查日期", "检查部门", "检查内容", "检查结论", "整改通知", "整改期限", "责任人"]
    REQUIRED_FIELDS = ["检查日期", "检查部门", "检查内容"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交确认": "待确认", "提交检查记录": "已确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str, payload: Any = None):
        # 整改闭环编排需要先提交 remediation 事务、再独立更新 audit_check，
        # 不能包在基类的 audit_check 写事务里，否则两个写事务互相等待。
        if action in AUDIT_REMEDIATION_ACTIONS:
            return remediation_svc.handle_audit_action(entry_id, action, payload)
        return super().run_action(entry_id, action, payload)
