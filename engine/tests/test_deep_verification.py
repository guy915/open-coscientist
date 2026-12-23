from __future__ import annotations

from typing import cast
from unittest.mock import AsyncMock

import pytest

import co_scientist.science.reflection.deep_verification as leaf
from co_scientist.domains.research_state.models import Hypothesis
from co_scientist.domains.research_state.state import WorkflowState
from co_scientist.science import evidence_context as dve
from co_scientist.science.reflection import review_evidence
from co_scientist.science.reflection.review_gate import VERIFICATION_QUERIES_KEY
from co_scientist.science.reflection import deep_verification as dv
from tests._llm_fake import mock_call_llm_json
from tests._state import (
    make_article,
    make_hypothesis,
    make_review,
    make_state,
    make_verification_response,
)


def _finalist(text: str, **overrides: object) -> Hypothesis:
    """A reviewed idea alone in its pool is a finalist: depth goes only there."""
    return make_hypothesis(text=text, reviews=[make_review()], **overrides)


def _state() -> WorkflowState:
    return cast(WorkflowState, {"run_id": "run-1"})


async def test_a_resumed_run_does_not_re_verify(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A memory-only marker would rebuy whole-pool verification after every
    restart."""
    fake = mock_call_llm_json(monkeypatch, leaf, make_verification_response())

    h = _finalist("verified before the restart")
    await dv.deep_verification_node(make_state(hypotheses=[h]))
    assert fake.await_count == 1

    restored = Hypothesis.from_dict(h.to_dict())
    await dv.deep_verification_node(make_state(hypotheses=[restored]))

    assert fake.await_count == 1


async def test_a_failed_verification_spends_the_one_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failures consume issuance too; lower retry budgets answer transient
    failures."""
    calls = 0

    async def _boom(*_args: object, **_kwargs: object) -> dict[str, object]:
        nonlocal calls
        calls += 1
        raise RuntimeError("verifier unavailable")

    monkeypatch.setattr(leaf, "call_llm_json", _boom)

    h = _finalist("leader", elo_rating=2000)
    state = make_state(hypotheses=[h])
    await dv.deep_verification_node(state)
    await dv.deep_verification_node(state)

    assert calls == 1
    assert h.deep_verification_fingerprint is None
    assert h.deep_verification_verdict == dv.VERDICT_UNVERIFIED


async def test_blocked_ideas_are_not_verified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = mock_call_llm_json(monkeypatch, leaf, make_verification_response())
    blocked = make_hypothesis(text="blocked", review_disposition="inaccurate")

    await dv.deep_verification_node(make_state(hypotheses=[blocked]))

    assert fake.await_count == 0
    assert not dv.verification_issued(blocked)


def _corpus_state(**overrides: object) -> WorkflowState:
    return make_state(
        hypotheses=[_finalist("leader", elo_rating=2000)],
        articles=[
            make_article(
                "Sertraline membrane study",
                abstract="sertraline proton motive force bacterial membrane",
                used_in_analysis=True,
            ),
            make_article(
                "Unrelated ecology survey",
                abstract="soil microbiome diversity survey",
                used_in_analysis=True,
            ),
            make_article(
                "Retracted sertraline study",
                abstract="sertraline proton motive force bacterial membrane",
                is_retracted=True,
            ),
        ],
        research_goal="goal",
        model_name="test/model",
        run_id="r1",
        mcp_available=False,
        **overrides,
    )


async def test_a_finalist_without_review_queries_pays_one_cheap_query_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The discarded first verification answer used to cost a full call."""
    verification = AsyncMock(return_value=make_verification_response(verdict="holds"))
    queries = AsyncMock(return_value={"queries": ["sertraline proton motive force"]})
    monkeypatch.setattr(leaf, "call_llm_json", verification)
    monkeypatch.setattr(review_evidence, "call_llm_json", queries)

    output = await dv.deep_verification_node(_corpus_state())

    assert verification.await_count == 1
    assert queries.await_count == 1
    prompt = verification.await_args_list[0].kwargs["prompt"]
    assert "Targeted evidence" in prompt
    probe_evidence = prompt.split("Targeted evidence", 1)[1]
    assert "Sertraline membrane study" in probe_evidence
    assert "Unrelated ecology survey" not in probe_evidence
    assert "Retracted sertraline study" not in prompt
    hypothesis = output["hypotheses"][0]
    result_errors = hypothesis.enrichments["deep_verification"]["retrieval_errors"]
    assert dve.CORPUS_FALLBACK_NOTE in result_errors
    assert hypothesis.deep_verification_verdict == "holds"
    assert output["metrics"].llm_calls == 2


async def test_a_failed_query_call_still_verifies_once_without_targeted_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    verification = AsyncMock(return_value=make_verification_response(verdict="holds"))
    monkeypatch.setattr(leaf, "call_llm_json", verification)
    monkeypatch.setattr(
        review_evidence, "call_llm_json", AsyncMock(side_effect=RuntimeError("no queries"))
    )

    output = await dv.deep_verification_node(_corpus_state())

    assert verification.await_count == 1
    assert "Targeted evidence" not in verification.await_args_list[0].kwargs["prompt"]
    assert output["hypotheses"][0].deep_verification_verdict == "holds"


async def test_review_queries_replace_the_query_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    verification = AsyncMock(return_value=make_verification_response(verdict="holds"))
    queries = AsyncMock(return_value={"queries": ["never used"]})
    monkeypatch.setattr(leaf, "call_llm_json", verification)
    monkeypatch.setattr(review_evidence, "call_llm_json", queries)
    state = _corpus_state()
    state["hypotheses"][0].enrichments[VERIFICATION_QUERIES_KEY] = [
        "sertraline proton motive force"
    ]

    output = await dv.deep_verification_node(state)

    assert queries.await_count == 0
    assert verification.await_count == 1
    assert output["metrics"].llm_calls == 1


async def test_undermined_needs_a_failing_fundamental_assumption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Undermined demotes an idea below sound ones, so it must rest on an
    assumption the verifier itself called fundamental."""
    mock_call_llm_json(
        monkeypatch,
        leaf,
        make_verification_response(verdict="undermined"),
    )

    hypothesis = _finalist("thin evidence, no fundamental failure")
    await dv.deep_verification_node(make_state(hypotheses=[hypothesis]))

    assert hypothesis.deep_verification_verdict == "weakened"
    assert hypothesis.enrichments["deep_verification"][dv.DOWNGRADED_VERDICT_KEY] == "undermined"


async def test_undermined_survives_when_a_fundamental_assumption_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_call_llm_json(
        monkeypatch,
        leaf,
        make_verification_response(
            verdict="undermined",
            probes=[
                {
                    "question": "q",
                    "answer": "a",
                    "reasoning": "r",
                    "assumption_is_fundamental": True,
                }
            ],
        ),
    )

    hypothesis = _finalist("a load-bearing assumption fails")
    await dv.deep_verification_node(make_state(hypotheses=[hypothesis]))

    assert hypothesis.deep_verification_verdict == "undermined"


async def test_a_likely_false_sub_assumption_also_supports_undermined(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_call_llm_json(
        monkeypatch,
        leaf,
        make_verification_response(
            verdict="undermined",
            sub_assumptions=[{"assumption": "s", "verification": "v", "status": "likely_false"}],
        ),
    )

    hypothesis = _finalist("a sub-assumption points the other way")
    await dv.deep_verification_node(make_state(hypotheses=[hypothesis]))

    assert hypothesis.deep_verification_verdict == "undermined"


def test_a_large_corpus_cannot_crowd_out_the_scientists_own_sources() -> None:
    """The cut falls on the joined text, so private material used to go first."""
    state = make_state(
        articles=[
            make_article(f"Paper {i}", abstract="corpus " * 400, used_in_analysis=True)
            for i in range(30)
        ],
        context_enrichment_sources=[{"display": "Lab protocol: keep the assay below 37 C."}],
    )

    context = dv._verification_evidence_context(state)

    assert "Lab protocol: keep the assay below 37 C." in context
    assert "Paper 0" in context
    assert len(context) <= dv._MAX_VERIFICATION_CONTEXT_CHARS + 4
