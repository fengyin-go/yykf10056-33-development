"""仓储记录领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.store import store


class StorageService(BaseModuleService):
    MODULE = "storage"
    ENTITY = "仓储记录"
    OPERATION_TERM = "确认入库"
    ACTION_HOLD = None
    LIST_FIELDS = ["入库日期", "仓号柜号", "入库重量", "品质等级", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["入库日期", "仓号柜号", "入库重量"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认入库": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _run_action(self, entry_id, action, remark=None):
        if action == "确认入库":
            entry = store.find(self.MODULE, entry_id)
            if entry is not None and "退仓余料交联" in str(entry.get("备注说明", "")):
                return None, "退仓余料须凭退仓余料交联验收，请在交联上执行仓管验收"
        return super()._run_action(entry_id, action, remark=remark)
