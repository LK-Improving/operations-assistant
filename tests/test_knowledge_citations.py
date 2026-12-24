from __future__ import annotations

import json

from core.context import AgentState
from domain.analysis.evidence import requires_evidence, revise_final_answer
from domain.knowledge.citations import (
    make_citation_id,
    project_turn_citations,
    validate_and_remap_citations,
)


def test_citation_id_format_and_tenant_stability() -> None:
    c1 = make_citation_id("tenant-a", "chk_1")
    c2 = make_citation_id("tenant-a", "chk_1")
    c3 = make_citation_id("tenant-b", "chk_1")
    assert c1 == c2
    assert c1 != c3
    assert c1.startswith("S") and len(c1) == 11


def test_validate_and_remap_filters_hallucinated_citations() -> None:
    cid1 = make_citation_id("tenant-a", "chk_1")
    cid2 = make_citation_id("tenant-a", "chk_2")
    hits = [
        {"marker": "S1", "citation_id": cid1, "doc_id": "d1", "chunk_id": "chk_1", "title": "净成交规则", "content": "扣除退款"},
        {"marker": "S2", "citation_id": cid2, "doc_id": "d2", "chunk_id": "chk_2", "title": "风控阈值", "content": "超过5000元人工审核"},
    ]
    raw = f"净成交需扣除退款 [{cid1}]，大额单需人审 [S2]，但假引用 [S99] 和 [Sdeadbeef01] 不能保留。"
    res = validate_and_remap_citations(raw, hits)
    assert res.changed is True
    assert "[S1]" in res.cleaned_answer
    assert "[S2]" in res.cleaned_answer
    assert "[S99]" not in res.cleaned_answer
    assert "[Sdeadbeef01]" not in res.cleaned_answer
    assert [i.id for i in res.used_items] == ["S1", "S2"]
    assert set(res.invalid_citations) == {"S99", "Sdeadbeef01"}


def test_turn_citations_do_not_leak_to_next_greeting_turn() -> None:
    state = AgentState()
    state.add_user_message("GMV 统计口径是什么？")
    cid = make_citation_id("tenant-a", "chk_1")
    state.add_tool_message(
        "tc_1",
        "search_knowledge_base",
        json.dumps(
            {
                "ok": True,
                "results": [
                    {
                        "marker": "S1",
                        "citation_id": cid,
                        "doc_id": "doc_1",
                        "chunk_id": "chk_1",
                        "title": "口径规范",
                        "source": "rules.md",
                        "score": 0.032,
                        "snippet": "净成交GMV扣除取消与退款。",
                        "content": "净成交GMV扣除取消与退款订单金额。",
                    }
                ],
            },
            ensure_ascii=False,
        ),
    )
    state.final_answer = "净成交GMV会扣除取消与退款金额 [S1]。"
    state.add_assistant_message(state.final_answer)

    turn1 = project_turn_citations(state, run_id="tr_1")
    assert len(turn1.items) == 1
    assert turn1.items[0].id == "S1"
    assert turn1.items[0].citation_id == cid

    # 下一轮闲聊「你好」：严禁串台到上一轮来源胶囊
    state.add_user_message("你好")
    state.final_answer = "你好！请问有什么可以帮您？"
    state.add_assistant_message(state.final_answer)
    turn2 = project_turn_citations(state, run_id="tr_2")
    assert turn2.items == []


def test_evidence_guard_allows_knowledge_definitions_while_protecting_live_metrics() -> None:
    # 业务口径/规则定义问题不应被 NO_EVIDENCE 覆盖
    assert requires_evidence("净成交 GMV 统计口径是什么？") is False
    assert requires_evidence("支付转化率的计算公式和定义规范是什么？") is False
    assert requires_evidence("退款扣减后的成交额怎么算？大额异常单超过多少钱需要人审？") is False

    # 实时指标数字与归因问题仍必须要求 get_metrics
    assert requires_evidence("昨天的 GMV 是多少？") is True
    assert requires_evidence("为什么今天转化率下降？") is True
    assert requires_evidence("今天的支付转化率呢") is True
    assert requires_evidence("运营指标") is True

    state = AgentState()
    state.add_user_message("GMV 统计口径是什么？")
    state.final_answer = "按规则，净成交 GMV 剔除已取消与退款金额 [S1]。"
    assert revise_final_answer(state) is None
