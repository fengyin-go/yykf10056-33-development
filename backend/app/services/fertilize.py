"""施肥记录领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.store import store


def _to_float(value) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


class FertilizeService(BaseModuleService):
    MODULE = "fertilize"
    ENTITY = "施肥记录"
    OPERATION_TERM = "确认施肥"
    ACTION_HOLD = None
    LIST_FIELDS = ["施肥日期", "肥料种类", "用量公斤", "实做用量公斤", "施用方式", "退仓待办", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["施肥日期", "肥料种类", "用量公斤"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认施肥": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values):
        entry, missing = super()._create_entry(values)
        if entry is not None and not str(entry.get("退仓待办") or "").strip():
            entry["退仓待办"] = "无待办"
        return entry, missing

    def _run_action(self, entry_id, action, remark=None):
        if action == "确认施肥":
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            error = self._check_actual_amount(entry)
            if error:
                return None, error
            entry, message = super()._run_action(entry_id, action, remark=remark)
            if entry is not None:
                leftover = self._leftover(entry)
                entry["退仓待办"] = "待退仓" if leftover and leftover > 0 else "无待办"
            return entry, message
        return super()._run_action(entry_id, action, remark=remark)

    @staticmethod
    def _check_actual_amount(entry) -> str | None:
        """确认施肥即确认实际用量：实做用量必须登记且不超过领用量。"""
        used = _to_float(entry.get("实做用量公斤"))
        if used is None:
            return "确认施肥前需登记实做用量公斤，以确认实际用量"
        total = _to_float(entry.get("用量公斤"))
        if total is None:
            return "用量公斤不是有效数字，无法核对实做用量"
        if used < 0:
            return "实做用量公斤不能为负数"
        if used > total:
            return "实做用量公斤不能大于用量公斤"
        return None

    @staticmethod
    def _leftover(entry) -> float | None:
        total = _to_float(entry.get("用量公斤"))
        used = _to_float(entry.get("实做用量公斤"))
        if total is None or used is None:
            return None
        return round(total - used, 3)

    def suggest_quality_check(self, fertilize_id: int) -> dict:
        """施肥执行 → 质检生成：施肥后建议生成土壤肥力检测项。"""
        fert = store.find(self.MODULE, fertilize_id)
        if not fert:
            return {"ok": False, "error": f"施肥记录 {fertilize_id} 不存在"}
        qualities = store.rows("quality")
        existing = [q for q in qualities if fert.get("施肥日期", "") in (q.get("登记编号", ""))]
        return {
            "ok": True,
            "fertilize_date": fert.get("施肥日期"),
            "fertilizer_type": fert.get("肥料种类"),
            "amount": fert.get("用量公斤"),
            "check_items": ["氮磷钾含量检测", "土壤酸碱度检测", "有机质含量检测"],
            "existing_quality_count": len(existing),
        }

    def return_overview(self, fertilize_id: int) -> dict:
        """施肥记录 → 退仓余料交联：实际用量、可退余量与交联办理进度。"""
        fert = store.find(self.MODULE, fertilize_id)
        if not fert:
            return {"ok": False, "error": f"施肥记录 {fertilize_id} 不存在"}
        links = [
            row for row in store.rows("fertreturn")
            if row.get("施肥编号") == fert.get("登记编号")
        ]
        return {
            "ok": True,
            "fertilize_id": fertilize_id,
            "登记编号": fert.get("登记编号"),
            "用量公斤": fert.get("用量公斤"),
            "实做用量公斤": fert.get("实做用量公斤"),
            "可退余量公斤": self._leftover(fert),
            "退仓待办": fert.get("退仓待办"),
            "交联记录": [
                {
                    "交联编号": row.get("交联编号"),
                    "status": row.get("status"),
                    "余肥公斤": row.get("余肥公斤"),
                    "实物持有人": row.get("实物持有人"),
                    "领用田块": row.get("领用田块"),
                }
                for row in links
            ],
        }
