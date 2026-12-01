"""排名重算共用计算口径。

成绩录入触发的重算与只读排名查询都经由本模块收集候选成绩并排序，
保证同一赛项在任何入口面对同一份候选集合时得到同一份名次顺序。

本模块为纯函数库，不读写存储，便于按计算当时的参数回放历史排序。
"""
from __future__ import annotations

from typing import Any, Sequence

# 计时类赛项关键字：命中时成绩为用时，数值越小名次越靠前。
TIMED_EVENT_KEYWORDS: tuple[str, ...] = ("跑", "接力", "游泳", "跳水")

RULE_HIGHER_BETTER = "得分高者列前"
RULE_LOWER_BETTER = "用时短者列前"
DIRECTION_DESC = "降序"
DIRECTION_ASC = "升序"


def score_value(entry: dict[str, Any]) -> float:
    """按既有约定把得分字段解析为数值，非法值按 0 处理。"""
    return float(str(entry.get("得分", "0")).strip() or "0")


def is_timed_event(event_name: str) -> bool:
    """计时类赛项（跑、接力、游泳、跳水）按用时排序，其余按成绩排序。"""
    return any(keyword in (event_name or "") for keyword in TIMED_EVENT_KEYWORDS)


def resolve_direction(
    event_name: str, reverse: bool | None = None
) -> tuple[bool, str]:
    """返回 ``(reverse, 排序口径文案)``。

    显式传入 ``reverse`` 时沿用调用方既有约定（例如旧的批量查询固定降序），
    缺省时按赛项名称判定计时类/计分类方向。
    """
    if reverse is None:
        reverse = not is_timed_event(event_name)
    return reverse, RULE_HIGHER_BETTER if reverse else RULE_LOWER_BETTER


def direction_label(reverse: bool) -> str:
    return DIRECTION_DESC if reverse else DIRECTION_ASC


def confirmed_scores(
    score_rows: Sequence[dict[str, Any]], event_name: str
) -> list[dict[str, Any]]:
    """收集某赛项的候选成绩。

    只接受「已确认」（已认可输入）的成绩记录，保持其在存储中的原始输入顺序，
    同分稳定排序时即以此顺序维持现行名次。
    """
    event_name = (event_name or "").strip()
    return [
        row
        for row in score_rows
        if row.get("status") == "已确认"
        and (row.get("对应场次") or "").strip() == event_name
    ]


def rank_candidates(
    candidates: Sequence[dict[str, Any]], reverse: bool
) -> list[dict[str, Any]]:
    """稳定排序：仅按得分排序，不引入额外决胜键。

    Python 的 ``sorted`` 为稳定排序，相同分数在相同输入顺序下保持现行顺序。
    """
    return sorted(candidates, key=score_value, reverse=reverse)


def candidate_snapshot(entry: dict[str, Any]) -> dict[str, Any]:
    """抽取计算凭据中留档的候选成绩片段（不依赖后续成绩变动）。"""
    return {
        "成绩记录id": entry.get("id"),
        "参赛方": (entry.get("参赛方") or "").strip(),
        "得分": (entry.get("得分") or "").strip(),
    }
