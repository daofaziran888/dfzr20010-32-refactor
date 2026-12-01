"""业务逻辑测试：赛项→场次→成绩→排名链、场地/裁判冲突检测、申诉→成绩变更、运动员校验。"""
from __future__ import annotations

import importlib
import os
import sys
from unittest.mock import patch

import pytest


@pytest.fixture
def fresh_store(tmp_path):
    """为每个测试创建独立的临时数据库。"""
    db_path = str(tmp_path / "test.sqlite3")

    for key in list(sys.modules):
        if key.startswith("app.") or key == "app":
            del sys.modules[key]

    with patch.dict(os.environ, {"WORKBENCH_DB": db_path}):
        import app.store as mod_store
        mod_store.store = mod_store.Store()

        import app.services.base
        import app.services

        names = [
            "athlete", "award", "certificate", "contingency", "equipment",
            "ranking_calc", "legacy", "match_slot", "media_broadcast",
            "protest", "ranking", "referee", "score_entry", "sport_event",
            "summary", "team_roster", "timeline", "venue_plan", "volunteer",
        ]
        for n in names:
            importlib.reload(importlib.import_module(f"app.services.{n}"))
        importlib.reload(importlib.import_module("app.services"))

        yield mod_store.store


class TestSportEventChain:

    def test_01_create_event_with_venue_check(self, fresh_store):
        from app.services.sport_event import SportEventService
        svc = SportEventService()

        entry, missing = svc.create_entry({
            "项目名称": "女子100米",
            "组别分类": "成年组",
            "场地需求": "不存在的场地",
        })
        assert entry is None
        assert "不存在的场地" in missing[0]

        entry, missing = svc.create_entry({
            "项目名称": "女子100米",
            "组别分类": "成年组",
            "场地需求": "主体育场",
        })
        assert entry is not None
        assert missing == []
        assert entry["项目名称"] == "女子100米"

    def test_02_register_event_invalid_referee_count(self, fresh_store):
        """测试 2：登记赛项时裁判人数格式无效。"""
        from app.services.sport_event import SportEventService
        svc = SportEventService()

        entry, missing = svc.create_entry({
            "项目名称": "男子200米",
            "组别分类": "成年组",
            "场地需求": "主体育场",
            "裁判人数": "零",
        })
        assert entry is None
        assert "不是有效数字" in missing[0]

        entry2, missing2 = svc.create_entry({
            "项目名称": "男子200米",
            "组别分类": "成年组",
            "场地需求": "主体育场",
            "裁判人数": "3",
        })
        assert entry2 is not None
        assert missing2 == []

    def test_03_match_slot_venue_conflict(self, fresh_store):
        """测试 3：场次编排 - 同场地同时段冲突检测。"""
        from app.services.match_slot import MatchSlotService
        from app.store import store

        # 先确认裁判：创建新裁判确保可执裁时段匹配
        with store.edit("referee"):
            referees = store.rows("referee")
            new_id = max((int(r.get("id", 0)) for r in referees), default=0) + 1
            referees.append({
                "id": new_id, "status": "已确认", "pending": False, "abnormal": False,
                "裁判姓名": "何裁判", "执裁项目": "男子100米",
                "资格等级": "国家级", "可执裁时段": "2026-09-05",
                "登记编号": f"REFE-{new_id:04d}", "负责人": "测试",
                "生效版本": "v1.0", "备注说明": "测试裁判",
            })

        svc = MatchSlotService()
        entry, _ = svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-05",
            "对阵双方": "E组 vs F组",
            "场地名称": "主体育场",
            "裁判安排": "何裁判",
        })
        assert entry is not None
        result, msg = svc.run_action(entry["id"], "发布赛程")
        assert result is not None, msg
        assert result["status"] == "已确认"

        # 同一时段同一场地重复编排 - 应失败
        entry2, missing = svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-05",
            "对阵双方": "G组 vs H组",
            "场地名称": "主体育场",
        })
        assert entry2 is None
        assert "已被场次" in missing[0]

    def test_04_match_slot_referee_conflict(self, fresh_store):
        """测试 4：场次编排 - 裁判同时段冲突检测。"""
        from app.services.match_slot import MatchSlotService
        svc = MatchSlotService()

        # 孙裁判可执裁时段 2026-09-02
        entry, _ = svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-02",
            "对阵双方": "A组 vs B组",
            "场地名称": "主体育场",
            "裁判安排": "孙裁判",
        })
        assert entry is not None
        result, msg = svc.run_action(entry["id"], "发布赛程")
        assert result is not None, msg
        assert result["status"] == "已确认"

        entry2, _ = svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-02",
            "对阵双方": "C组 vs D组",
            "场地名称": "田径场沙坑",
            "裁判安排": "孙裁判",
        })
        assert entry2 is not None
        result2, msg2 = svc.run_action(entry2["id"], "发布赛程")
        assert result2 is None
        assert "裁判冲突" in msg2

    def test_05_score_entry_triggers_ranking(self, fresh_store):
        """测试 5：成绩录入后自动触发排名重算。"""
        from app.services.match_slot import MatchSlotService
        from app.services.score_entry import ScoreEntryService
        from app.store import store

        match_svc = MatchSlotService()
        match, _ = match_svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-02",
            "对阵双方": "排名测试",
            "场地名称": "田径场沙坑",
            "裁判安排": "孙裁判",
        })
        assert match is not None
        mr, msg = match_svc.run_action(match["id"], "发布赛程")
        assert mr is not None, msg

        # 检查种子成绩
        rankings_before = store.cross_read("ranking")
        before_count = len([r for r in rankings_before
                            if (r.get("计算依据") or "").strip() == "男子100米"
                            and r.get("status") == "已确认"])

        score_svc = ScoreEntryService()
        s1, _ = score_svc.create_entry({
            "对应场次": "男子100米",
            "参赛方": "王飞人",
            "得分": "9.85",
        })
        assert s1 is not None
        r1, m1 = score_svc.run_action(s1["id"], "录入成绩")
        assert r1 is not None, m1

        s2, _ = score_svc.create_entry({
            "对应场次": "男子100米",
            "参赛方": "李快跑",
            "得分": "10.05",
        })
        assert s2 is not None
        r2, m2 = score_svc.run_action(s2["id"], "录入成绩")
        assert r2 is not None, m2

        # 验证排名已生成（新录入的两条有排名值）
        rankings = store.cross_read("ranking")
        rfe = [r for r in rankings
               if (r.get("计算依据") or "").strip() == "男子100米"
               and r.get("status") == "已确认"]
        assert len(rfe) >= 2, f"期望至少 2 条排名，实际 {len(rfe)} 条"
        # 验证每个排名记录有当前排名值
        for r in rfe:
            assert (r.get("当前排名") or "").strip() != ""
        # 验证 seed 排名和 new 排名存在
        assert any((rr.get("排名规则") or "").strip() == "王飞人" for rr in rfe)
        assert any((rr.get("排名规则") or "").strip() == "李快跑" for rr in rfe)
        # 新录入的两条应该有连续排名

    def test_06_athlete_team_roster_check(self, fresh_store):
        from app.services.athlete import AthleteService
        svc = AthleteService()

        entry, missing = svc.create_entry({
            "姓名": "张三",
            "所属队伍": "广州队",
            "参赛号码": "ATH-301",
            "报名项目": "男子100米",
        })
        assert entry is None
        assert "名册尚未审核" in missing[0]

        entry, missing = svc.create_entry({
            "姓名": "张三",
            "所属队伍": "北京队",
            "参赛号码": "ATH-301",
            "报名项目": "男子100米",
        })
        assert entry is not None
        assert missing == []

    def test_07_athlete_duplicate_bib(self, fresh_store):
        from app.services.athlete import AthleteService
        svc = AthleteService()

        entry, missing = svc.create_entry({
            "姓名": "李四",
            "所属队伍": "北京队",
            "参赛号码": "ATH-101",
            "报名项目": "男子100米",
        })
        assert entry is None
        assert "已被运动员" in missing[0]

    def test_08_athlete_event_not_confirmed(self, fresh_store):
        from app.services.athlete import AthleteService
        svc = AthleteService()

        entry, missing = svc.create_entry({
            "姓名": "王五",
            "所属队伍": "北京队",
            "参赛号码": "ATH-500",
            "报名项目": "男子铅球",
        })
        assert entry is None
        assert "尚未确认" in missing[0]

    def test_09_protest_freeze_scores(self, fresh_store):
        """测试 9：申诉成立后冻结成绩。创建时传入仲裁结果。"""
        from app.services.match_slot import MatchSlotService
        from app.services.protest import ProtestService
        from app.store import store

        ms = MatchSlotService()
        m, _ = ms.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-01",
            "对阵双方": "申诉测试组",
            "场地名称": "主体育场",
            "裁判安排": "周裁判",
        })
        assert m is not None
        mr, _ = ms.run_action(m["id"], "发布赛程")
        assert mr is not None

        svc = ProtestService()
        # 创建时直接传入仲裁结果，因为 LIST_FIELDS 包含"仲裁结果"
        entry, _ = svc.create_entry({
            "申诉方": "北京队",
            "争议场次": "男子100米",
            "申诉理由": "对手违例",
            "仲裁结果": "申诉成立，成绩无效",
        })
        assert entry is not None
        result, msg = svc.run_action(entry["id"], "仲裁申诉")
        assert result is not None, msg

        scores = store.cross_read("score_entry")
        frozen = [s for s in scores if s.get("frozen_by_protest") == str(entry["id"])]
        assert len(frozen) > 0
        for s in frozen:
            assert s["status"] == "已撤回"
            assert s["abnormal"] is True

    def test_10_protest_dismiss_unfreeze(self, fresh_store):
        """测试 10：申诉驳回后解冻成绩。创建时设置仲裁结果。"""
        from app.services.match_slot import MatchSlotService
        from app.services.protest import ProtestService
        from app.store import store

        ms = MatchSlotService()
        m, _ = ms.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-01",
            "对阵双方": "解冻测试组",
            "场地名称": "主体育场",
            "裁判安排": "周裁判",
        })
        assert m is not None
        mr, _ = ms.run_action(m["id"], "发布赛程")
        assert mr is not None

        svc = ProtestService()

        e1, _ = svc.create_entry({
            "申诉方": "上海队",
            "争议场次": "男子100米",
            "申诉理由": "计时器误差",
            "仲裁结果": "申诉成立，成绩无效",
        })
        assert e1 is not None
        svc.run_action(e1["id"], "仲裁申诉")

        e2, _ = svc.create_entry({
            "申诉方": "北京队",
            "争议场次": "男子100米",
            "申诉理由": "申诉复核",
            "仲裁结果": "申诉驳回，维持原判",
        })
        assert e2 is not None
        result, msg = svc.run_action(e2["id"], "仲裁申诉")
        assert result is not None, msg

        scores = store.cross_read("score_entry")
        frozen_by_2 = [s for s in scores if s.get("frozen_by_protest") == str(e2["id"])]
        assert len(frozen_by_2) == 0

    def test_11_referee_event_qualification_check(self, fresh_store):
        from app.services.referee import RefereeService
        svc = RefereeService()

        entry, missing = svc.create_entry({
            "裁判姓名": "刘裁判",
            "执裁项目": "男子100米",
            "资格等级": "国家级",
            "可执裁时段": "2026-09-01",
        })
        assert entry is not None
        assert missing == []

        entry2, missing2 = svc.create_entry({
            "裁判姓名": "马裁判",
            "执裁项目": "不存在的赛项",
            "资格等级": "一级",
        })
        assert entry2 is None
        assert "不存在" in missing2[0]

    def test_12_ranking_calculation_integration(self, fresh_store):
        from app.store import store
        result = store.recalculate_ranking(1)
        assert result["ok"] is True
        stats = result["data"]
        assert stats["event_name"] == "男子100米"
        rankings = stats["rankings"]
        if len(rankings) >= 2:
            assert rankings[0]["rank"] == 1
            assert rankings[1]["rank"] == 2

    def test_13_store_count_athletes_by_team(self, fresh_store):
        from app.store import store
        assert store.count_athletes_by_team(1) >= 2
        assert store.count_athletes_by_team(999) == 0

    def test_14_store_find_slots_by_time(self, fresh_store):
        from app.store import store
        assert len(store.find_slots_by_time(None, "2026-09-01")) >= 1
        assert store.find_slots_by_time(None, "") == []

    def test_15_store_get_scores_for_match(self, fresh_store):
        from app.store import store
        scores = store.get_scores_for_match(1)
        assert len(scores) >= 2
        for s in scores:
            assert s["status"] == "已确认"
            assert (s.get("对应场次") or "").strip() == "男子100米"

    def test_16_protest_affects_match_slot_status(self, fresh_store):
        """测试 16：申诉成立后对应场次状态废档。"""
        from app.services.match_slot import MatchSlotService
        from app.services.protest import ProtestService
        from app.store import store

        ms = MatchSlotService()
        match, _ = ms.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-01",
            "对阵双方": "决赛组",
            "场地名称": "主体育场",
            "裁判安排": "周裁判",
        })
        assert match is not None
        mr, msg = ms.run_action(match["id"], "发布赛程")
        assert mr is not None, msg
        assert mr["status"] == "已确认"

        ps = ProtestService()
        protest, _ = ps.create_entry({
            "申诉方": "北京队",
            "争议场次": "男子100米",
            "申诉理由": "裁判判罚争议",
            "仲裁结果": "申诉成立，改判重赛",
        })
        assert protest is not None
        ps.run_action(protest["id"], "仲裁申诉")

        # 从数据库重新读取场次状态
        slot = store.find("match_slot", match["id"])
        assert slot is not None
        assert slot.get("status") == "已撤回"
        assert slot.get("abnormal") is True


def _publish_match(ms: object, event_name: str, time_str: str, side: str) -> dict:
    """发布一个指定赛项的已确认场次。"""
    match, _ = ms.create_entry({
        "所属赛项": event_name,
        "比赛时间": time_str,
        "对阵双方": side,
        "场地名称": "田径场沙坑",
        "裁判安排": "孙裁判",
    })
    assert match is not None
    result, msg = ms.run_action(match["id"], "发布赛程")
    assert result is not None, msg
    return match


def _confirm_score(se: object, event_name: str, participant: str, score: str) -> dict:
    entry, _ = se.create_entry({
        "对应场次": event_name,
        "参赛方": participant,
        "得分": score,
    })
    assert entry is not None
    result, msg = se.run_action(entry["id"], "录入成绩")
    assert result is not None, msg
    return entry


class TestRankingRecalcAndArchive:
    """重构后的重算共用口径、计算凭据与赛果归档复核。"""

    def test_17_recalc_leaves_calc_record_and_board_matches_detail(self, fresh_store):
        """成绩确认按重算顺序更新名次与榜单，并留下可查计算记录。"""
        from app.services.match_slot import MatchSlotService
        from app.services.score_entry import ScoreEntryService
        from app.services.ranking_calc import MODULE as CALC_MODULE
        from app.store import store

        _publish_match(MatchSlotService(), "男子100米", "2026-09-02", "凭据测试组")
        se = ScoreEntryService()
        s1 = _confirm_score(se, "男子100米", "王飞人", "9.80")
        _confirm_score(se, "男子100米", "李快跑", "9.79")

        records = store.cross_read(CALC_MODULE)
        assert len(records) >= 2
        latest = records[-1]
        assert latest["关联赛项"] == "男子100米"
        # 候选必须来自已认可（已确认）输入，且固化了计算当时的排序约定。
        assert len(latest["候选成绩"]) == len(latest["名次结果"])
        assert {c["得分"] for c in latest["候选成绩"]} == {"9.80", "9.79", "9.83", "10.02"}
        assert latest["排序方向"] in ("升序", "降序")

        # 成绩详情名次与确认成绩榜按同一重算顺序对应。
        board = [
            r for r in store.cross_read("ranking")
            if (r.get("计算依据") or "").strip() == "男子100米"
        ]
        # 榜单每行回链同一次重算凭据，且名次与计算记录逐条一致。
        result_by_participant_score = {
            (i["参赛方"], i["得分"]): i["名次"] for i in latest["名次结果"]
        }
        for row in board:
            participant = (row.get("排名规则") or "").strip()
            score = str(row.get("备注说明", "")).split("得分=")[-1]
            assert row.get("计算记录id") == latest["id"]
            assert str(result_by_participant_score[(participant, score)]) == row["当前排名"]

        # 新确认的 A（9.80）在成绩详情中的名次与榜单对应行一致。
        detail_a = store.find("score_entry", s1["id"])
        board_a = next(
            r for r in board
            if r["排名规则"] == "王飞人" and "得分=9.80" in r["备注说明"]
        )
        assert detail_a["排名"] == board_a["当前排名"]

    def test_18_same_score_same_input_order_keeps_current_order(self, fresh_store):
        """相同分数在相同输入顺序下得到现行（稳定）顺序。"""
        from app import ranking_core as core

        candidates = [
            {"id": 1, "status": "已确认", "对应场次": "女子跳远", "参赛方": "甲", "得分": "6.50"},
            {"id": 2, "status": "已确认", "对应场次": "女子跳远", "参赛方": "乙", "得分": "6.50"},
            {"id": 3, "status": "已确认", "对应场次": "女子跳远", "参赛方": "丙", "得分": "7.00"},
        ]
        reverse, rule = core.resolve_direction("女子跳远")
        assert reverse is True  # 田赛：高者列前
        ranked = core.rank_candidates(candidates, reverse)
        assert [r["参赛方"] for r in ranked] == ["丙", "甲", "乙"]

        reverse2, _ = core.resolve_direction("女子100米跑")
        assert reverse2 is False  # 计时类：短者列前
        ranked2 = core.rank_candidates(candidates, reverse2)
        assert [r["参赛方"] for r in ranked2] == ["甲", "乙", "丙"]

    def test_19_only_confirmed_scores_are_candidates(self, fresh_store):
        """一次重算的候选成绩必须来自已认可（已确认）的输入。"""
        from app import ranking_core as core
        from app.store import store

        rows = store.cross_read("score_entry")
        candidates = core.confirmed_scores(rows, "男子100米")
        assert candidates
        assert all(r.get("status") == "已确认" for r in candidates)
        # 种子中的待确认/草稿成绩不会进入候选。
        pending = [r for r in rows if r.get("status") != "已确认"]
        assert pending
        assert not any(r in candidates for r in pending)

    def test_20_archive_replays_original_calc_after_correction(self, fresh_store):
        """A 由 9.80 更正为 9.79：原次归档按原记录复核失败，补正按新凭据签入。"""
        from app.services.legacy import LegacyService
        from app.services.match_slot import MatchSlotService
        from app.services.ranking_calc import MODULE as CALC_MODULE, calc_service
        from app.services.score_entry import ScoreEntryService
        from app.store import store

        _publish_match(MatchSlotService(), "男子100米", "2026-09-02", "归档复核组")
        se = ScoreEntryService()
        score_a = _confirm_score(se, "男子100米", "王飞人", "9.80")

        original_calc = calc_service.latest_for_event("男子100米")
        assert original_calc is not None

        # 归档员开始赛果复核，归档草稿绑定原次重算。
        legacy = LegacyService()
        leg, missing = legacy.create_entry({
            "归档类型": "成绩数据",
            "关联赛项": "男子100米",
            "归档日期": "2026-09-03",
        })
        assert missing == []
        assert leg["计算记录id"] == original_calc["id"]

        # 签字前录入员把 A 从 9.80 更正为 9.79，并重新确认触发另一次重算。
        with store.edit("score_entry"):
            row = next(r for r in store.rows("score_entry") if r["id"] == score_a["id"])
            row["得分"] = "9.79"
        re_confirmed, msg = se.run_action(score_a["id"], "录入成绩")
        assert re_confirmed is not None, msg

        new_calc = calc_service.latest_for_event("男子100米")
        assert new_calc["id"] != original_calc["id"]

        # 旧的赛果核对仍可回读计算当时的排序约定与确认为有效的成绩。
        stored_original = next(
            r for r in store.cross_read(CALC_MODULE) if r["id"] == original_calc["id"]
        )
        snapshot_a = next(
            c for c in stored_original["候选成绩"]
            if c["成绩记录id"] == score_a["id"]
        )
        assert snapshot_a["得分"] == "9.80"
        assert stored_original["排序方向"] == original_calc["排序方向"]

        # 接续归档：原次重算依据已漂移，签字被拒绝且不产生归档回链。
        blocked, block_msg = legacy.run_action(leg["id"], "归档")
        assert blocked is None
        assert "9.79" in block_msg and "归档补正" in block_msg
        stored_original = next(
            r for r in store.cross_read(CALC_MODULE) if r["id"] == original_calc["id"]
        )
        assert stored_original["归档状态"] == "未归档"

        # 归档员另办一次归档补正，按新计算凭据签入对应改动。
        supplement, missing2 = legacy.create_entry({
            "归档类型": "成绩数据",
            "关联赛项": "男子100米",
            "归档日期": "2026-09-03",
            "计算记录id": new_calc["id"],
        })
        assert missing2 == []
        signed, sign_msg = legacy.run_action(supplement["id"], "归档")
        assert signed is not None, sign_msg
        assert signed["status"] == "已确认"

        new_stored = next(
            r for r in store.cross_read(CALC_MODULE) if r["id"] == new_calc["id"]
        )
        assert new_stored["归档状态"] == "已归档"
        assert new_stored["归档记录id"] == supplement["id"]
        # 实际采用的成绩与名次可在新凭据中核对。
        adopted = next(
            i for i in new_stored["名次结果"] if i["成绩记录id"] == score_a["id"]
        )
        assert adopted["得分"] == "9.79"

    def test_21_signed_original_evidence_is_never_overwritten(self, fresh_store):
        """已签原版后，稍后的读榜和重算不能覆盖原次档案证据。"""
        from app.services.legacy import LegacyService
        from app.services.match_slot import MatchSlotService
        from app.services.ranking_calc import MODULE as CALC_MODULE, calc_service
        from app.services.score_entry import ScoreEntryService
        from app.store import store

        _publish_match(MatchSlotService(), "男子100米", "2026-09-02", "签入保护组")
        se = ScoreEntryService()
        score_a = _confirm_score(se, "男子100米", "王飞人", "9.80")
        first_calc = calc_service.latest_for_event("男子100米")

        legacy = LegacyService()
        leg, _ = legacy.create_entry({
            "归档类型": "成绩数据", "关联赛项": "男子100米", "归档日期": "2026-09-03",
        })
        signed, msg = legacy.run_action(leg["id"], "归档")
        assert signed is not None, msg

        # 正式更正后再次重算并读榜。
        with store.edit("score_entry"):
            row = next(r for r in store.rows("score_entry") if r["id"] == score_a["id"])
            row["得分"] = "9.79"
        se.run_action(score_a["id"], "录入成绩")
        store.recalculate_ranking(1)
        store.recalculate_rankings("男子100米")

        first_stored = next(
            r for r in store.cross_read(CALC_MODULE) if r["id"] == first_calc["id"]
        )
        assert first_stored["归档状态"] == "已归档"
        assert first_stored["归档记录id"] == leg["id"]
        assert next(
            c for c in first_stored["候选成绩"] if c["成绩记录id"] == score_a["id"]
        )["得分"] == "9.80"

        # 即使重办一次指向旧凭据的归档，也只追加复核备注，原签入不被改写。
        again, _ = legacy.create_entry({
            "归档类型": "成绩数据", "关联赛项": "男子100米", "归档日期": "2026-09-04",
            "计算记录id": first_calc["id"],
        })
        # 旧凭据与当前确认成绩不一致，签字仍被拒绝；强行回链也不覆盖原签入。
        blocked, _ = legacy.run_action(again["id"], "归档")
        assert blocked is None
        calc_service.mark_archived(first_calc["id"], again["id"])
        first_stored = next(
            r for r in store.cross_read(CALC_MODULE) if r["id"] == first_calc["id"]
        )
        assert first_stored["归档记录id"] == leg["id"]

    def test_22_read_only_recalc_keeps_directions_and_makes_no_writes(self, fresh_store):
        """两个只读重算方向各自保留约定，查询不生成成绩/凭据写入。"""
        from app.services.ranking_calc import MODULE as CALC_MODULE
        from app.services.ranking import RankingService
        from app.store import store

        calc_before = len(store.cross_read(CALC_MODULE))
        score_before = len(store.cross_read("score_entry"))
        ranking_before = len(store.cross_read("ranking"))

        by_event = store.recalculate_ranking(1)
        fixed_desc = store.recalculate_rankings("男子100米")

        assert by_event["ok"] is True
        assert [r["rank"] for r in by_event["data"]["rankings"]] == list(
            range(1, len(by_event["data"]["rankings"]) + 1)
        )
        # 两个入口的既有输出字段不变。
        assert set(by_event["data"]["rankings"][0]) == {
            "rank", "participant", "score", "match_id"
        }
        assert set(fixed_desc[0]) == {"rank", "participant", "score", "match_slot"}
        # 固定降序入口：高分在前；赛项判定入口按名称关键字方向。
        scores_desc = [float(r["score"]) for r in fixed_desc]
        assert scores_desc == sorted(scores_desc, reverse=True)

        assert len(store.cross_read(CALC_MODULE)) == calc_before
        assert len(store.cross_read("score_entry")) == score_before
        assert len(store.cross_read("ranking")) == ranking_before

        # 单查排名榜接口照原有格式返回，查询本身不产生写入。
        service = RankingService()
        items, total = service.list_entries(filters={"计算依据": "男子100米"})
        assert total == len(items)
        for item in items:
            assert "当前排名" in item and "排名规则" in item
        assert len(store.cross_read(CALC_MODULE)) == calc_before

    def test_23_ranking_calc_module_is_append_only(self, fresh_store):
        """计算记录只由重算内部追加，外部登记与动作均被拒绝。"""
        from app.services.ranking_calc import RankingCalcService
        from app.services.ranking_calc import MODULE as CALC_MODULE
        from app.store import store

        service = RankingCalcService()
        entry, missing = service.create_entry({"关联赛项": "男子100米"})
        assert entry is None
        assert missing
        action, _ = service.run_action(1, "归档")
        assert action is None
        # 查询仍可正常返回。
        items, total = service.list_entries()
        assert total == len(items) == len(store.cross_read(CALC_MODULE))

    def test_24_archive_without_any_calc_is_rejected(self, fresh_store):
        """没有重算凭据时无法归档，避免无依据签入。"""
        from app.services.legacy import LegacyService

        legacy = LegacyService()
        leg, _ = legacy.create_entry({
            "归档类型": "成绩数据", "关联赛项": "不存在的赛项XYZ", "归档日期": "2026-09-03",
        })
        assert "计算记录id" not in leg
        signed, msg = legacy.run_action(leg["id"], "归档")
        assert signed is None
        assert "重算计算记录" in msg