"""赛果归档领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

归档动作执行前必须复核重算计算记录：

- 创建归档记录时自动关联该赛项最近一次重算（可在 values 中以
  「计算记录id」指定补正所用的新凭据）；
- 「归档」签字时回放该次重算，核对其排序约定和当前仍有效的确认成绩；
- 签字后回链计算记录，原次重算被标记为已归档，后续读榜与重算只追加
  新凭据，不会覆盖已归档依据；
- 裁决后正式更正由归档员另建归档补正记录，按新计算凭据签入对应改动。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.ranking_calc import MODULE as CALC_MODULE, calc_service
from app.store import store


class LegacyService(BaseModuleService):
    MODULE = "legacy"
    ENTITY = "归档记录"
    OPERATION_TERM = "归档"
    ACTION_HOLD = None
    LIST_FIELDS = ["归档类型", "关联赛项", "归档日期", "保存方式", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["归档类型", "关联赛项", "归档日期"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"归档": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super()._create_entry(values)
        if entry is None:
            return entry, missing

        event_name = (entry.get("关联赛项") or "").strip()
        explicit_calc_id = values.get("计算记录id")
        calc_id = self._resolve_calc_id(explicit_calc_id, event_name)
        if calc_id is not None:
            entry["计算记录id"] = calc_id
        return entry, []

    @staticmethod
    def _resolve_calc_id(explicit_calc_id: Any, event_name: str) -> int | None:
        if explicit_calc_id not in (None, ""):
            try:
                return int(explicit_calc_id)
            except (TypeError, ValueError):
                return None
        latest = calc_service.latest_for_event(event_name)
        return latest.get("id") if latest else None

    def _cross_action_validate(self, entry_id: int, action: str, entry: dict[str, Any]) -> str | None:
        if action != "归档":
            return None

        event_name = (entry.get("关联赛项") or "").strip()
        calc_id = entry.get("计算记录id")
        if calc_id in (None, ""):
            # 草稿创建时可能还没有重算；签字前再尝试关联最近一次重算。
            latest = calc_service.latest_for_event(event_name)
            if latest is None:
                return f"赛项「{event_name}」尚无重算计算记录，无法复核归档依据"
            calc_id = latest["id"]
            entry["计算记录id"] = calc_id

        record = next(
            (row for row in store.cross_read(CALC_MODULE) if row.get("id") == calc_id),
            None,
        )
        if record is None:
            return f"计算记录 {calc_id} 不存在，无法复核归档依据"
        if (record.get("关联赛项") or "").strip() != event_name:
            return (
                f"计算记录 {record.get('计算编号')} 关联赛项为"
                f"「{record.get('关联赛项')}」，与归档赛项「{event_name}」不匹配"
            )

        # 回放该次重算：排序约定 + 当前仍有效的确认成绩必须与留档一致。
        ok, message = calc_service.verify_recalc(record)
        if not ok:
            return (
                f"{message}；原次重算依据已变更，请确认最新成绩后另办归档补正"
                f"（最近一次重算：{self._latest_calc_no(event_name)}）"
            )
        return None

    def _cross_action_post(self, entry_id: int, action: str, entry: dict[str, Any],
                           old_status: str) -> None:
        """归档签字后回链计算记录，固化原次重算的归档用途。"""
        if action != "归档":
            return
        calc_id = entry.get("计算记录id")
        if calc_id not in (None, ""):
            calc_service.mark_archived(int(calc_id), entry_id)

    @staticmethod
    def _latest_calc_no(event_name: str) -> str:
        latest = calc_service.latest_for_event(event_name)
        return latest.get("计算编号", "无") if latest else "无"
