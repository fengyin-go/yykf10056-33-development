"""退仓余料交联领域服务：跟踪施肥剩余封装料从门岗收货到入库或直转的全流程。

业务约束：
- 实做用去的料不能列为余肥：登记交联时校验 余肥公斤 ≤ 用量公斤 − 实做用量公斤。
- 仓储记录凭交联验收实物：移入待验区/重试入库会打开（或重新打开）仓储待办，
  仓管验收时核对实收（重量一致）和实际去向（实物在待验区）。
- 同一袋实物只能发出一次：门岗直转与 待验区→验收→仓库发料 两条路径互斥，
  状态机在事务内检查并流转，并发提交只有一笔能成功。
- 直转须仓管先核验门岗签收、重量和封签；验收完成前只保留领料申请，
  门岗不能自行发给下一田；封签异常须仓管复核。
- 粮食库位不因余肥办理变动：仓储待办使用「待验区·余肥」，不改写既有仓储库位。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store

STORAGE_LINK_MARK = "退仓余料交联"
INSPECTION_LOCATION = "待验区·余肥"


def _to_float(value) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


class FertreturnService(BaseModuleService):
    MODULE = "fertreturn"
    ENTITY = "退仓余料交联"
    OPERATION_TERM = "门岗收货"
    ACTION_HOLD = None
    LIST_FIELDS = ["交联编号", "施肥编号", "肥料种类", "余肥公斤", "封签号", "实交时间", "实物持有人", "领用田块", "仓管核验", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["交联编号", "施肥编号", "余肥公斤", "封签号"]
    STATUS_ORDER = ["草稿", "门岗暂存", "待复核", "待验区", "已入库", "已直转", "已发料", "已作废"]
    ACTION_RULES = {
        "门岗收货": "门岗暂存",
        "仓管核验": "门岗暂存",
        "封签异常": "待复核",
        "仓管复核": "门岗暂存",
        "移入待验区": "待验区",
        "重试入库": "待验区",
        "仓管验收": "已入库",
        "门岗直转": "已直转",
        "仓库发料": "已发料",
        "登记领用": "",
        "作废交联": "已作废",
    }
    NEGATIVE_ACTIONS = ["封签异常", "作废交联"]
    TERMINAL = ("已直转", "已发料", "已作废")

    # ---- 登记 ----

    def _create_entry(self, values):
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        link_no = str(values.get("交联编号")).strip()
        existing = next(
            (row for row in store.rows(self.MODULE) if row.get("交联编号") == link_no),
            None,
        )
        if existing is not None:
            # 断网重试沿用原交联编号，返回已登记的记录，不重复落账。
            return existing, []
        fert = self._find_fertilize(str(values.get("施肥编号")).strip())
        if fert is None:
            raise ValueError(f"施肥记录{values.get('施肥编号')}不存在，不能登记退仓余料交联")
        if fert.get("status") != "已确认":
            raise ValueError("施肥记录未确认实际用量，不能登记退仓余料")
        leftover = _to_float(fert.get("用量公斤"))
        used = _to_float(fert.get("实做用量公斤"))
        amount = _to_float(values.get("余肥公斤"))
        if amount is None or amount <= 0:
            raise ValueError("余肥公斤不是有效数字")
        if leftover is None or used is None:
            raise ValueError("施肥记录的用量或实做用量不是有效数字，无法核对余肥")
        if amount > round(leftover - used, 3):
            raise ValueError("实做用去的料不能列为余肥：余肥公斤超过用量与实做用量的差值")
        entry, missing = super()._create_entry(values)
        if entry is not None:
            if not str(entry.get("实物持有人") or "").strip():
                entry["实物持有人"] = "退回人"
            if not str(entry.get("仓管核验") or "").strip():
                entry["仓管核验"] = "未核验"
            if not str(entry.get("登记编号") or "").strip():
                entry["登记编号"] = link_no
            fert["退仓待办"] = "退仓办理中"
        return entry, missing

    # ---- 动作 ----

    def _run_action(self, entry_id, action, remark=None):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        handlers = {
            "门岗收货": self._receive_gate,
            "仓管核验": self._verify_gate,
            "封签异常": self._seal_abnormal,
            "仓管复核": self._review_seal,
            "移入待验区": self._to_inspection,
            "重试入库": self._to_inspection,
            "仓管验收": self._accept_storage,
            "门岗直转": self._direct_transfer,
            "仓库发料": self._issue_from_stock,
            "登记领用": self._register_claim,
            "作废交联": self._void,
        }
        handler = handlers.get(action)
        if handler is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        return handler(entry, action, (remark or "").strip())

    def _receive_gate(self, entry, action, remark):
        if entry["status"] == "门岗暂存":
            # 门岗收货记录足以说明谁持有实物；回复中断后重复提交直接确认原记录。
            return entry, "门岗收货已登记，实物仍在门岗，可用重试入库续办"
        if entry["status"] != "草稿":
            return None, f"当前状态为{entry['status']}，不能重复门岗收货"
        if remark and not str(entry.get("实交时间") or "").strip():
            entry["实交时间"] = remark
        if not str(entry.get("实交时间") or "").strip():
            return None, "缺少实交时间，门岗收货需登记实交时间"
        if not str(entry.get("封签号") or "").strip():
            return None, "缺少封签号，门岗收货需登记封签"
        return self._finish(entry, action, "门岗暂存", 实物持有人="门岗")

    def _verify_gate(self, entry, action, remark):
        if entry["status"] != "门岗暂存":
            return None, "仅门岗暂存中的交联可仓管核验"
        return self._finish(entry, action, "门岗暂存", 仓管核验="已核验")

    def _seal_abnormal(self, entry, action, remark):
        if entry["status"] not in ("门岗暂存", "待验区"):
            return None, "仅门岗暂存或待验区中的交联可登记封签异常"
        return self._finish(entry, action, "待复核")

    def _review_seal(self, entry, action, remark):
        if entry["status"] != "待复核":
            return None, "仅待复核的交联可仓管复核"
        return self._finish(
            entry, action, "门岗暂存", 仓管核验="已核验", 实物持有人="门岗")

    def _to_inspection(self, entry, action, remark):
        if entry["status"] != "门岗暂存":
            return None, f"当前状态为{entry['status']}，不能{action}"
        if entry.get("abnormal"):
            return None, "封签异常未复核，不能移入待验区"
        error = self._open_storage_task(entry)
        if error:
            return None, error
        return self._finish(entry, action, "待验区", 实物持有人="待验区")

    def _accept_storage(self, entry, action, remark):
        if entry["status"] != "待验区":
            return None, "仅待验区中的交联可仓管验收"
        if entry.get("abnormal"):
            return None, "封签异常未复核，不能仓管验收"
        storage = self._linked_storage(entry)
        if storage is None:
            return None, "缺少仓储待办，请先移入待验区"
        if storage.get("status") != "待确认":
            return None, f"仓储待办状态为{storage.get('status')}，不能重复验收"
        if _to_float(storage.get("入库重量")) != _to_float(entry.get("余肥公斤")):
            return None, "仓储待办重量与交联余肥不一致，实收核对失败"
        if entry.get("实物持有人") != "待验区":
            return None, "实物不在待验区，实际去向核对失败"
        storage["status"] = "已确认"
        storage["pending"] = False
        storage["备注说明"] = f"{STORAGE_LINK_MARK}{entry.get('交联编号')}·已验收入库"
        return self._finish(entry, action, "已入库", 实物持有人="仓库")

    def _direct_transfer(self, entry, action, remark):
        if entry["status"] != "门岗暂存":
            return None, f"当前状态为{entry['status']}，不能门岗直转"
        if entry.get("abnormal"):
            return None, "封签异常未复核，不能门岗直转"
        if entry.get("仓管核验") != "已核验":
            return None, "仓管未核验门岗签收、重量和封签，不能门岗直转"
        if not str(entry.get("领用田块") or "").strip():
            return None, "新田尚未提交领用，不能门岗直转"
        # 仓库不能再列作可领：撤销可能存在的仓储待办。
        self._cancel_storage_task(entry, "直转撤销")
        self._write_back_fertilize(entry, "已办结·门岗直转")
        return self._finish(entry, action, "已直转", 实物持有人=entry.get("领用田块"))

    def _issue_from_stock(self, entry, action, remark):
        if entry["status"] != "已入库":
            return None, f"当前状态为{entry['status']}，不能仓库发料"
        if not str(entry.get("领用田块") or "").strip():
            return None, "新田尚未提交领用，不能仓库发料"
        self._write_back_fertilize(entry, "已办结·仓库发料")
        return self._finish(entry, action, "已发料", 实物持有人=entry.get("领用田块"))

    def _register_claim(self, entry, action, remark):
        if entry["status"] not in ("门岗暂存", "待验区", "已入库"):
            return None, f"当前状态为{entry['status']}，不能登记领用"
        if not remark:
            return None, "登记领用需备注领用田块"
        # 验收完成前只保留领料申请，不改变实物持有人和状态。
        return self._finish(entry, action, entry["status"], 领用田块=remark)

    def _void(self, entry, action, remark):
        if entry["status"] in self.TERMINAL:
            return None, f"当前状态为{entry['status']}，不能作废"
        self._cancel_storage_task(entry, "交联作废")
        self._write_back_fertilize(entry, "待退仓")
        return self._finish(entry, action, "已作废", 实物持有人="")

    # ---- 内部 ----

    def _finish(self, entry, action, target, **updates):
        for key, value in updates.items():
            entry[key] = value
        entry["status"] = target
        entry["pending"] = target not in self.TERMINAL
        entry["abnormal"] = target in ("待复核", "已作废")
        return entry, f"{self.ENTITY}已{action}"

    @staticmethod
    def _find_fertilize(reg_no):
        return next(
            (row for row in store.rows("fertilize") if row.get("登记编号") == reg_no),
            None,
        )

    @staticmethod
    def _linked_storage(entry):
        mark = f"{STORAGE_LINK_MARK}{entry.get('交联编号')}"
        return next(
            (row for row in store.rows("storage") if mark in str(row.get("备注说明", ""))),
            None,
        )

    def _open_storage_task(self, entry) -> str | None:
        """打开（或断网续办时重新打开）仓储待办；不占用粮食库位。"""
        storage = self._linked_storage(entry)
        if storage is not None:
            if storage.get("status") == "已确认":
                return "仓储待办已确认入库，不能重复打开"
            storage["status"] = "待确认"
            storage["pending"] = True
            storage["abnormal"] = False
            return None
        rows = store.rows("storage")
        new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
        rows.append({
            "id": new_id,
            "入库日期": entry.get("实交时间") or "",
            "仓号柜号": INSPECTION_LOCATION,
            "入库重量": entry.get("余肥公斤"),
            "品质等级": "待验",
            "登记编号": f"STOR-{new_id:04d}",
            "负责人": entry.get("负责人") or "",
            "生效版本": entry.get("生效版本") or "",
            "备注说明": f"{STORAGE_LINK_MARK}{entry.get('交联编号')}·待仓管验收",
            "status": "待确认",
            "pending": True,
            "abnormal": False,
        })
        return None

    def _cancel_storage_task(self, entry, reason):
        storage = self._linked_storage(entry)
        if storage is not None and storage.get("status") == "待确认":
            storage["status"] = "已撤回"
            storage["pending"] = False
            storage["abnormal"] = True
            storage["备注说明"] = f"{storage.get('备注说明', '')}·{reason}"

    def _write_back_fertilize(self, entry, pending_todo):
        """发料结果回写施肥退仓待办。"""
        fert = self._find_fertilize(str(entry.get("施肥编号") or ""))
        if fert is not None:
            fert["退仓待办"] = pending_todo
