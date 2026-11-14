"""U8-c pluggable answer composition tests (§15.3, §31.3, §30 U8).

Freeze the U8-c exit conditions:
* DeterministicComposer (default) joins the grounded claim statements; no live LLM,
  no inference disguised as fact. Empty evidence → the explicit "unknown" (INV-16).
* LLMComposer (opt-in) rephrases ONLY the supplied claims; an empty / None / raising
  transport falls back to the deterministic answer (never fail-open, §31.3) and is
  honestly marked live_llm=False, fallback_reason="llm_unavailable".
* select_composer picks the live path only when enabled AND an endpoint is configured.
* grounding_metrics measures evidence coverage / unsupported over claims vs a bundle.
"""

from __future__ import annotations

from types import SimpleNamespace

from polynoia.mediation.answer import UNKNOWN_ANSWER, Claim
from polynoia.mediation.composer import (
    DETERMINISTIC_MODEL_ID,
    DeterministicComposer,
    LLMComposer,
    grounding_metrics,
    llm_endpoint_configured,
    select_composer,
)
from polynoia.settings import settings


def _claim(statement: str, ref: str) -> Claim:
    return Claim(
        statement=statement, kind="progress", frame_ids=["f1"], source_refs=[{"id": ref}]
    )


# ── DeterministicComposer (default, no live LLM) ───────────────────────


async def test_deterministic_composer_joins_grounded_claims() -> None:
    comp = DeterministicComposer()
    claims = [_claim("Run started.", "e1"), _claim("2 step(s) recorded.", "e2")]
    out = await comp.compose(claims=claims, question="progress?")
    assert out.content == "Run started. 2 step(s) recorded."
    assert out.model_id == DETERMINISTIC_MODEL_ID
    assert out.live_llm is False
    assert out.fallback_reason is None


async def test_deterministic_composer_empty_is_unknown() -> None:
    out = await DeterministicComposer().compose(claims=[], question=None)
    assert out.content == UNKNOWN_ANSWER  # never a guess (INV-16)
    assert out.live_llm is False


# ── grounding_metrics (evidence coverage over claims vs bundle) ────────


def test_grounding_metrics_full_coverage() -> None:
    claims = [_claim("a", "e1"), _claim("b", "e2")]
    bundle = SimpleNamespace(source_refs=[{"id": "e1"}, {"id": "e2"}])
    coverage, unsupported = grounding_metrics(claims, bundle)
    assert coverage == 1.0 and unsupported == 0


def test_grounding_metrics_flags_unsupported() -> None:
    claims = [_claim("a", "e1"), _claim("b", "e9")]  # e9 not in the frozen bundle
    bundle = SimpleNamespace(source_refs=[{"id": "e1"}])
    coverage, unsupported = grounding_metrics(claims, bundle)
    assert coverage == 0.5 and unsupported == 1


def test_grounding_metrics_no_claims_is_vacuously_full() -> None:
    coverage, unsupported = grounding_metrics([], None)
    assert coverage == 1.0 and unsupported == 0


# ── LLMComposer (opt-in live rephrasing + deterministic fallback) ──────


async def test_llm_composer_live_success() -> None:
    async def transport(payload):
        return "  The run has started and recorded two steps.  "

    comp = LLMComposer(model="test-model", transport=transport)
    out = await comp.compose(claims=[_claim("Run started.", "e1")], question="progress?")
    assert out.live_llm is True
    assert out.model_id == "test-model"
    assert out.content == "The run has started and recorded two steps."
    assert out.fallback_reason is None


async def test_llm_composer_empty_falls_back() -> None:
    async def transport(payload):
        return "   "

    comp = LLMComposer(transport=transport)
    claims = [_claim("Run started.", "e1")]
    out = await comp.compose(claims=claims, question=None)
    assert out.live_llm is False
    assert out.fallback_reason == "llm_unavailable"
    assert out.content == "Run started."  # the grounded deterministic answer
    assert out.model_id == DETERMINISTIC_MODEL_ID


async def test_llm_composer_none_falls_back() -> None:
    async def transport(payload):
        return None

    out = await LLMComposer(transport=transport).compose(claims=[], question=None)
    assert out.live_llm is False
    assert out.fallback_reason == "llm_unavailable"
    assert out.content == UNKNOWN_ANSWER


async def test_llm_composer_transport_raises_falls_back() -> None:
    async def transport(payload):
        raise RuntimeError("provider down")

    out = await LLMComposer(transport=transport).compose(
        claims=[_claim("Run started.", "e1")], question=None
    )
    assert out.live_llm is False  # never fail-open (§31.3)
    assert out.fallback_reason == "llm_unavailable"
    assert out.content == "Run started."


async def test_llm_composer_prompt_is_constrained_to_claims() -> None:
    seen: list[dict] = []

    async def transport(payload):
        seen.append(payload)
        return "ok"

    claims = [_claim("Run started.", "e1"), _claim("2 step(s) recorded.", "e2")]
    await LLMComposer(model="m", transport=transport).compose(claims=claims, question="how far?")
    assert len(seen) == 1
    payload = seen[0]
    assert payload["model"] == "m"
    assert payload["temperature"] == 0
    prompt = payload["messages"][0]["content"]
    assert "Run started." in prompt and "2 step(s) recorded." in prompt
    assert "ONLY" in prompt  # instructed to add no facts
    assert "how far?" in prompt


# ── select_composer (enabled AND configured gate) ──────────────────────


def test_select_composer_disabled_is_deterministic(monkeypatch) -> None:
    monkeypatch.setattr(settings, "mediator_live_llm_enabled", False)
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    assert isinstance(select_composer(), DeterministicComposer)


def test_select_composer_enabled_unconfigured_is_deterministic(monkeypatch) -> None:
    monkeypatch.setattr(settings, "mediator_live_llm_enabled", True)
    monkeypatch.setattr(settings, "openai_api_key", None)
    assert llm_endpoint_configured() is False
    assert isinstance(select_composer(), DeterministicComposer)


def test_select_composer_enabled_configured_is_llm(monkeypatch) -> None:
    monkeypatch.setattr(settings, "mediator_live_llm_enabled", True)
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    assert llm_endpoint_configured() is True
    assert isinstance(select_composer(), LLMComposer)