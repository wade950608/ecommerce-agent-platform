"""Tests for RAG chunking, Qdrant vector retrieval, and S2/S3 evaluation grading."""

from __future__ import annotations

from pathlib import Path

from agent.loop import AgentSession, StepRecord
from evals.run_eval import grade_session, load_cases, summarize
from rag.chunking import load_and_chunk_dir
from rag.store import Embedder, PolicyVectorStore


def test_chunking_keeps_heading_context() -> None:
    chunks = load_and_chunk_dir(Path("data/docs"), max_chars=360)
    assert len(chunks) >= 8
    sources = {c.source for c in chunks}
    assert sources == {
        "01_return_refund_policy.md",
        "02_shipping_rules.md",
        "03_membership_faq.md",
    }
    assert all("【" in c.text for c in chunks)


def test_qdrant_in_memory_retrieval_hits_expected_policy() -> None:
    store = PolicyVectorStore(qdrant_url=":memory:", embedder=Embedder(provider="local_hash"))
    count = store.ingest_dir(Path("data/docs"), recreate=True)
    assert count >= 8
    assert store.collection_ready()

    hits_refund = store.search("信用卡刷退幾個工作天", top_k=3)
    assert hits_refund
    assert hits_refund[0].source == "01_return_refund_policy.md"

    hits_ship = store.search("台灣本島免運門檻 999 運費", top_k=3)
    assert any(h.source == "02_shipping_rules.md" for h in hits_ship)

    hits_faq = store.search("發票統一編號修改 客服分機 2088", top_k=3)
    assert any(h.source == "03_membership_faq.md" for h in hits_faq)


def test_eval_cases_have_ten_items_and_grader_distinguishes_v1_vs_v2() -> None:
    cases = load_cases(Path("evals/cases.jsonl"))
    assert len(cases) == 10

    case0 = cases[0]  # credit card refund days: 7 to 10 workdays + citation
    bad_session = AgentSession(
        session_id="s-v1",
        prompt_version="v1",
        max_steps=6,
        status="done",
        steps=1,
        final_answer="信用卡退款大概 3 到 5 天就會退回。",
        citations=[],
        trace=[],
    )
    good_session = AgentSession(
        session_id="s-v2",
        prompt_version="v2",
        max_steps=6,
        status="done",
        steps=2,
        final_answer="信用卡刷退於驗收完成後需 7 至 10 個工作天退回原帳戶 [1]。",
        citations=[
            {
                "citation_id": 1,
                "source": "01_return_refund_policy.md",
                "section": "三、退款金額與入帳時效",
                "score": 0.91,
                "preview": "信用卡刷退：退貨驗收完成後 7 至 10 個工作天",
                "text": "信用卡刷退：退貨驗收完成後 7 至 10 個工作天",
            }
        ],
        trace=[
            StepRecord(
                step=1,
                tool="search_policy",
                arguments={"query": "信用卡退款工作天"},
                decision="allow",
                status="executed",
                output_preview="[1] ...",
            )
        ],
    )

    r_bad = grade_session(case0, bad_session)
    r_good = grade_session(case0, good_session)
    assert not r_bad.passed
    assert r_good.passed
    assert summarize([r_bad])["pass_rate"] == 0.0
    assert summarize([r_good])["pass_rate"] == 1.0
