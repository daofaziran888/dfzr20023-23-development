"""环境评估领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

E5 环境评估申请挂接整改闭环联单；「对照整改要求确认现场证据 / 查看联单」等
整改动作编排到 remediation 领域服务，其余通用状态动作仍走基类状态机。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.remediation import ENV_ASSESS_REMEDIATION_ACTIONS, remediation_svc


class EnvAssessService(BaseModuleService):
    MODULE = "env_assess"
    ENTITY = "评估报告"
    OPERATION_TERM = "提交确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["评估日期", "评估区域", "评估指标", "评估结论", "评估机构", "整改要求", "负责人"]
    REQUIRED_FIELDS = ["评估日期", "评估区域", "评估指标"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交确认": "待确认", "提交评估报告": "已确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str, payload: Any = None):
        if action in ENV_ASSESS_REMEDIATION_ACTIONS:
            return remediation_svc.handle_env_assess_action(entry_id, action, payload)
        return super().run_action(entry_id, action, payload)
