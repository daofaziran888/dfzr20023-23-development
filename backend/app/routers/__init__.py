"""业务路由汇总：所有模块共用一套资源路由，外加跨模块API路由与整改闭环路由。"""
from __future__ import annotations

from app.routers import resource
from app.routers import cross_module
from app.routers import remediation as remediation_router

# 整改闭环领域路由同时挂载的路径前缀：
# /api/remediation 为前端与测试主用契约，rectification / closed_loop 为领域别名。
REMEDIATION_PREFIXES = ("/api/remediation", "/api/rectification", "/api/closed_loop")

ROUTERS = [resource, cross_module]

# Export resource router for backward compatibility
router = resource.router
