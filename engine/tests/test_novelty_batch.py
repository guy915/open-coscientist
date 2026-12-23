from __future__ import annotations

import json
from typing import Any

import pytest

from co_scientist.science.generation.literature_tools import validate
from co_scientist.science.schemas import HYPOTHESIS_NOVELTY_ANALYSIS_BATCH_SCHEMA

_ANALYSIS = {
    "methods_used": "m",
    "populations_studied": "p",
    "mechanisms_investigated": "x",
    "key_findings": "finding",
    "stated_limitations": "l",
    "future_work_suggested": "f",
    "novelty_assessment": "orthogonal",
    "overlap_explanation": "different",
}


def _papers(count: int, fulltext: str = "Body.") -> dict[str, dict[str, Any]]:
    return {
        f"p{i}": {"title": f"Paper {i}", "authors": [], "year": 2024, "fulltext": fulltext}
        for i in range(1, count + 1)
    }


def _answering(batch: dict[str, Any] | Exception) -> tuple[list[str], list[str], Any]:
    names: list[str] = []
    prompts: list[str] = []

    async def answer(*, prompt: str, **kwargs: Any) -> dict[str, Any]:
        options = kwargs.get("options")
        names.append(options.prompt_name if options else "single")
        prompts.append(prompt)
        if "### Paper 1" in prompt:
            if isinstance(batch, Exception):
                raise batch
            return batch
        return dict(_ANALYSIS, key_findings="single-paper finding")

    return names, prompts, answer


async def test_a_drafts_papers_share_one_novelty_call(monkeypatch: pytest.MonkeyPatch) -> None:
    batch = {"analyses": [{"paper_index": n, **_ANALYSIS} for n in (1, 2, 3)]}
    names, _, answer = _answering(batch)
    monkeypatch.setattr(validate, "call_llm_json", answer)

    analyses, calls = await validate._analyze_papers_novelty("idea", 1, _papers(3), "m")

    assert names == ["hypothesis_novelty_analysis_batch"]
    assert calls == 1
    assert [a["paper_metadata"]["paper_id"] for a in analyses] == ["p1", "p2", "p3"]
    assert analyses[0]["analysis"]["novelty_assessment"] == "orthogonal"
    assert "paper_index" not in analyses[0]["analysis"]


async def test_an_omitted_or_garbled_paper_is_analyzed_on_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch = {
        "analyses": [
            {"paper_index": 1, **_ANALYSIS},
            {"paper_index": 2, **_ANALYSIS, "novelty_assessment": "unclear"},
            {"paper_index": 9, **_ANALYSIS},
        ]
    }
    names, _, answer = _answering(batch)
    monkeypatch.setattr(validate, "call_llm_json", answer)

    analyses, calls = await validate._analyze_papers_novelty("idea", 1, _papers(3), "m")

    assert names == ["hypothesis_novelty_analysis_batch", "single", "single"]
    assert calls == 3
    assert [a["paper_metadata"]["paper_id"] for a in analyses] == ["p1", "p2", "p3"]
    assert analyses[1]["analysis"]["key_findings"] == "single-paper finding"


async def test_a_failed_batch_falls_back_to_one_call_per_paper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names, _, answer = _answering(RuntimeError("bad answer"))
    monkeypatch.setattr(validate, "call_llm_json", answer)

    analyses, calls = await validate._analyze_papers_novelty("idea", 1, _papers(2), "m")

    assert names == ["hypothesis_novelty_analysis_batch", "single", "single"]
    assert calls == 3
    assert len(analyses) == 2


async def test_one_paper_is_analyzed_without_a_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    names, _, answer = _answering({"analyses": []})
    monkeypatch.setattr(validate, "call_llm_json", answer)

    analyses, calls = await validate._analyze_papers_novelty("idea", 1, _papers(1), "m")

    assert names == ["single"]
    assert calls == 1
    assert len(analyses) == 1


async def test_the_batched_request_stays_bounded_whatever_the_paper_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fulltext = "\n\n".join(f"Section {j}: causal rescue assay evidence. " * 40 for j in range(300))
    batch = {"analyses": [{"paper_index": n, **_ANALYSIS} for n in (1, 2, 3)]}
    _, prompts, answer = _answering(batch)
    monkeypatch.setattr(validate, "call_llm_json", answer)

    await validate._analyze_papers_novelty("causal rescue", 1, _papers(3, fulltext), "m")

    schema = HYPOTHESIS_NOVELTY_ANALYSIS_BATCH_SCHEMA
    assert len((prompts[0] + json.dumps(schema)).encode()) <= 32_000
    assert "omitted text is not evidence of absence" in prompts[0]
