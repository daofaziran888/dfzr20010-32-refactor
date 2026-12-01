"""重算计算记录领域服务：每次成绩确认触发的重算都留下不可变凭据。

计算记录（ranking_calc）采用只追加（append-only）方式保存：

- 成绩录入确认时，由共享计算口径生成一条记录，固化候选成绩快照、
  排序口径和名次结果，随后成绩榜按同一份顺序结果写入；
- 赛果归档动作回放对应记录并核对当前仍有效的成绩，签字后回链该记录；
- 之后的读榜、重算只会再追加新记录，不覆盖已归档的原次凭据，
  正式更正后的归档补正以新记录签入。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app import ranking_core as core
from app.services.base import BaseModuleService
from app.store import store

MODULE = "ranking_calc"


class RankingCalcService(BaseModuleService):
    MODULE = MODULE
    ENTITY = "重算计算记录"
    OPERATION_TERM = "重算"
    ACTION_HOLD = None
    # 只读模块：查询接口照常返回，不开放登记与动作写入。
    LIST_FIELDS = [
        "计算编号", "关联赛项", "排序口径", "排序方向", "计算时间",
        "触发来源", "归档状态", "登记编号",
    ]
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER = ["已生成", "已归档"]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 计算记录只能由成绩确认重算内部追加，外部登记一律拒绝。
        return None, ["重算计算记录由成绩确认自动生成，不支持手工登记"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        return None, "重算计算记录为不可变凭据，不支持动作变更"

    # ------------------------------------------------------------------
    # 内部写入：由成绩录入确认流程调用
    # ------------------------------------------------------------------
    def create_recalc(
        self,
        event_name: str,
        *,
        reverse: bool | None = None,
        source: str = "成绩录入确认",
        trigger_entry_id: int | None = None,
    ) -> dict[str, Any] | None:
        """按当前已认可（已确认）成绩执行一次重算并固化凭据。

        候选成绩为空时返回 ``None``，不生成记录（与既有「无确认成绩则不重算」一致）。
        必须在写入事务内调用，以读取同事务中刚确认的成绩。
        """
        event_name = (event_name or "").strip()
        candidates = core.confirmed_scores(store.rows("score_entry"), event_name)
        if not candidates:
            return None

        reverse, rule = core.resolve_direction(event_name, reverse)
        ranked = core.rank_candidates(candidates, reverse)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        with store.edit(MODULE):
            rows = store.rows(MODULE)
            record_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
            record = {
                "id": record_id,
                "status": "已生成",
                "pending": True,
                "abnormal": False,
                "计算编号": f"CALC-{record_id:04d}",
                "关联赛项": event_name,
                "排序口径": rule,
                "排序方向": core.direction_label(reverse),
                "降序排列": reverse,
                "计算时间": now,
                "触发来源": source,
                "触发成绩记录id": trigger_entry_id,
                "候选成绩": [core.candidate_snapshot(row) for row in candidates],
                "名次结果": [
                    {
                        "名次": idx + 1,
                        "参赛方": (row.get("参赛方") or "").strip(),
                        "得分": (row.get("得分") or "").strip(),
                        "成绩记录id": row.get("id"),
                    }
                    for idx, row in enumerate(ranked)
                ],
                "归档状态": "未归档",
                "归档记录id": None,
                "登记编号": f"CALC-{record_id:04d}",
                "负责人": "系统自动",
                "生效版本": "v1.0",
                "备注说明": f"{source}触发，候选{len(candidates)}条，{rule}",
            }
            rows.append(record)
        return record

    def latest_for_event(self, event_name: str) -> dict[str, Any] | None:
        """返回该赛项最新一条计算记录（按记录号，即最近一次重算）。"""
        event_name = (event_name or "").strip()
        matches = [
            row for row in store.cross_read(MODULE)
            if (row.get("关联赛项") or "").strip() == event_name
        ]
        return max(matches, key=lambda row: int(row.get("id", 0)), default=None)

    def verify_recalc(
        self, record: dict[str, Any], score_rows: Sequence[dict[str, Any]] | None = None
    ) -> tuple[bool, str]:
        """回放一条计算记录，复核其排序约定与当前仍有效的确认成绩。

        校验三项：
        1. 记录中的候选全部来自「已确认」的已认可输入；
        2. 记录固化的候选集合与该赛项当前确认成绩集合一致（同次重算依据未漂移）；
        3. 用记录中的排序口径重排，名次结果与记录一致（相同分数保持现行顺序）。
        """
        if score_rows is None:
            score_rows = store.cross_read("score_entry")
        event_name = (record.get("关联赛项") or "").strip()

        current = core.confirmed_scores(score_rows, event_name)
        current_by_id = {row.get("id"): row for row in current}

        archived_candidates = record.get("候选成绩") or []
        for candidate in archived_candidates:
            entry_id = candidate.get("成绩记录id")
            current_row = current_by_id.get(entry_id)
            if current_row is None:
                return False, (
                    f"计算记录{record.get('计算编号')}的候选成绩 {entry_id} "
                    "已不是当前有效的确认成绩"
                )
            if (current_row.get("得分") or "").strip() != str(candidate.get("得分", "")).strip():
                return False, (
                    f"计算记录{record.get('计算编号')}候选「{candidate.get('参赛方')}」"
                    f"的得分已由{candidate.get('得分')}更正为{current_row.get('得分')}"
                )

        if len(current) != len(archived_candidates):
            return False, (
                f"计算记录{record.get('计算编号')}的候选集合与赛项「{event_name}」"
                "当前确认成绩集合不一致"
            )

        reverse = bool(record.get("降序排列"))
        replayed = core.rank_candidates(current, reverse)
        # 以成绩记录 id 作为唯一标识比对名次顺序，避免同名同分记录被误判为一致。
        replayed_ids = [row.get("id") for row in replayed]
        archived_ids = [
            item.get("成绩记录id") for item in (record.get("名次结果") or [])
        ]
        if replayed_ids != archived_ids:
            return False, (
                f"计算记录{record.get('计算编号')}按其排序口径回放的名次与留档结果不一致"
            )

        return True, "计算记录复核通过"

    def mark_archived(self, calc_id: int, legacy_id: int) -> None:
        """归档签字后回链：标记原次重算已用于赛果归档。

        已归档凭据的原签入记录不可被后续重办覆盖，只追加复核备注。
        """
        with store.edit(MODULE):
            for row in store.rows(MODULE):
                if row.get("id") != calc_id:
                    continue
                if row.get("归档状态") == "已归档":
                    row["备注说明"] = (
                        f"{row.get('备注说明', '')}；归档记录 {legacy_id} 复核同一凭据"
                        f"（原签入 {row.get('归档记录id')}，依据保留）"
                    )
                    continue
                row["归档状态"] = "已归档"
                row["归档记录id"] = legacy_id
                row["status"] = "已归档"
                row["pending"] = False
                row["备注说明"] = (
                    f"{row.get('备注说明', '')}；已由归档记录 {legacy_id} 签入"
                )


calc_service = RankingCalcService()
