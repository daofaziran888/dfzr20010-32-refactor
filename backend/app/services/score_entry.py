"""成绩录入领域服务：录入成绩后自动触发排名重算。

重算的候选收集与排序统一走 ``app.ranking_core``，并由
``RankingCalcService`` 固化每次重算凭据；成绩名次与排名榜按同一份
重算顺序结果写入，赛果归档可按该凭据回放复核。
"""
from __future__ import annotations

from typing import Any

from app import ranking_core as core
from app.services.base import BaseModuleService
from app.services.ranking_calc import calc_service
from app.store import store


class ScoreEntryService(BaseModuleService):
    MODULE = "score_entry"
    ENTITY = "成绩记录"
    OPERATION_TERM = "录入成绩"
    ACTION_HOLD = None
    LIST_FIELDS = ["对应场次", "参赛方", "得分", "排名", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["对应场次", "参赛方", "得分"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"录入成绩": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _cross_create_validate(self, values: dict[str, Any]) -> str | None:
        match_name = (values.get("对应场次") or "").strip()
        if match_name:
            match_slots = store.cross_read("match_slot")
            match = next((m for m in match_slots if str(m.get("id", "")) == match_name
                         or m.get("所属赛项") == match_name), None)
            if match is None:
                return f"对应场次「{match_name}」不存在"

        # 校验参赛方是否有合法运动员
        participant = (values.get("参赛方") or "").strip()
        if participant:
            athletes = store.cross_read("athlete")
            athlete_match = next(
                (a for a in athletes
                 if (a.get("姓名") or "").strip() == participant
                 and a.get("status") == "已确认"),
                None
            )
            if athlete_match is None:
                return f"参赛方「{participant}」不存在或尚未确认"

        # 校验得分是否为有效数字
        score = (values.get("得分") or "").strip()
        if score:
            try:
                float(score)
            except ValueError:
                return f"得分「{score}」不是有效数字"

        return None

    def _cross_action_validate(self, entry_id: int, action: str, entry: dict[str, Any]) -> str | None:
        if action == "录入成绩":
            # Check if entry has been frozen by protest action
            if entry.get("frozen_by_protest"):
                return f"成绩记录已被申诉「{entry.get('frozen_by_protest')}」冻结，无法修改"

            match_name = (entry.get("对应场次") or "").strip()
            if match_name:
                match_slots = store.cross_read("match_slot")
                confirmed_matches = [m for m in match_slots
                                    if m.get("status") == "已确认"
                                    and (m.get("所属赛项") == match_name
                                         or str(m.get("id")) == match_name
                                         or m.get("对阵双方") == match_name)]
                if not confirmed_matches:
                    any_matches = [m for m in match_slots
                                  if m.get("所属赛项") == match_name]
                    if not any_matches:
                        return f"对应场次「{match_name}」不存在"
                    else:
                        return f"对应场次「{match_name}」尚未发布赛程"

            # 校验选手是否属于该赛项
            if match_name:
                participant = (entry.get("参赛方") or "").strip()
                if participant:
                    athletes = store.cross_read("athlete")
                    athlete = next(
                        (a for a in athletes
                         if (a.get("姓名") or "").strip() == participant),
                        None
                    )
                    if athlete:
                        athlete_event = (athlete.get("报名项目") or "").strip()
                        if athlete_event and athlete_event != match_name:
                            return f"运动员「{participant}」报名项目为「{athlete_event}」，与场次「{match_name}」不匹配"

        return None

    def _cross_action_post(self, entry_id: int, action: str, entry: dict[str, Any],
                           old_status: str) -> None:
        """成绩确认后自动触发排名重算。"""
        if action == "录入成绩":
            match_name = (entry.get("对应场次") or "").strip()
            if match_name:
                self._trigger_ranking_recalc(match_name, trigger_entry_id=entry_id)

    def _trigger_ranking_recalc(self, event_name: str,
                                trigger_entry_id: int | None = None) -> None:
        """根据当前已认可成绩执行一次重算，并按同一份顺序更新名次与榜单。

        流程（与外层成绩确认处于同一事务，中断则整体不生效）：
        1. 共用计算口径收集「已确认」候选并稳定排序，固化重算计算记录；
        2. 用记录中的名次结果回写成绩记录的「排名」；
        3. 用同一份顺序结果重写排名榜，榜单行回链计算记录。
        """
        # 无已认可候选时不生成计算记录、不产生写入，沿用既有约定。
        if not core.confirmed_scores(store.rows("score_entry"), event_name):
            return

        record = calc_service.create_recalc(
            event_name,
            source="成绩录入确认",
            trigger_entry_id=trigger_entry_id,
        )
        if record is None:
            return

        ranked_rows = [
            next(row for row in store.rows("score_entry") if row.get("id") == item["成绩记录id"])
            for item in record["名次结果"]
        ]

        # 成绩详情中的名次与确认成绩榜按同一顺序结果回写。
        for idx, se in enumerate(ranked_rows):
            se["排名"] = str(idx + 1)

        # Persist ranking changes in a separate module edit (同一事务连接)
        with store.edit("ranking"):
            rankings = store.rows("ranking")
            # Remove old rankings for this event
            rankings[:] = [r for r in rankings
                           if (r.get("计算依据") or "").strip() != event_name.strip()]

            # 按重算顺序结果写入新榜单
            for idx, item in enumerate(record["名次结果"]):
                participant = str(item.get("参赛方", "")).strip()
                score = str(item.get("得分", "")).strip()
                new_id = max((int(r.get("id", 0)) for r in rankings), default=0) + 1
                rankings.append({
                    "id": new_id,
                    "status": "已确认",
                    "pending": False,
                    "abnormal": False,
                    "计算依据": event_name,
                    "排名规则": participant,
                    "当前排名": str(idx + 1),
                    "计算时间": "自动触发",
                    "登记编号": f"RANK-{new_id:04d}",
                    "负责人": "系统自动",
                    "生效版本": "v1.0",
                    "备注说明": f"成绩录入后自动计算，得分={score}",
                    "计算记录id": record["id"],
                    "计算编号": record["计算编号"],
                })
