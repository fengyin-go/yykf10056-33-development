"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import business, resource

# 业务路由是固定前缀，必须先于 /api/{module} 动态路由注册，
# 否则 /api/business/change-hold-plan 这类两段路径会被当成 entry_id 解析。
ROUTERS = [business, resource]
