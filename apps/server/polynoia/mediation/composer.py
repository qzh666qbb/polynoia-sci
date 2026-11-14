"""U8 pluggable answer composition (系统总体设计 §15.3, Jarvis §10.8, §30 U8).

The mediator answer is composed from the SAME evidence-bound claims the shadow
engine builds (``answer.build_claims``): every factual statement cites TraceFrames
inside the frozen EvidenceBundle. Composition is pluggable:

* :class:`DeterministicComposer` (default) joins the grounded claim statements —
  no live LLM, no inference disguised as fact (INV-16). With no evidence it returns
  the explicit "unknown", never a guess.
* :class:`LLMComposer` (opt-in) asks an OpenAI-compatible endpoint to rephrase the
  grounded claims into a natural answer. It is given ONLY the claims + the user's
  question and instructed to add no facts; any failure, empty result, or disabled
  flag falls back to the deterministic answer (never fail-open, §31.3).

Honest boundary: the recorded grounding (coverage / unsupported) is measured over
the deterministic CLAIMS, which are evidence-bound by construction. Live-LLM prose
groundedness is scored by the offline eval (U8 benchmark), not asserted here; the
deterministic fallback guarantees a grounded answer whenever the LLM is unavailable.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from polynoia.mediation.answer import Claim, compose_answer
from polynoia.settings import settings

logger = logging.getLogger(__name__)

DETERMINISTIC_MODEL_ID = "deterministic-shadow"

# A transport takes an OpenAI-compatible chat payload and returns the assistant
# text (or None on any failure). Injectable so tests never need a real provider.
Transport = Callable[[dict[str, Any]], Awaitable[str | None]]


@dataclass(frozen=True)
class ComposedAnswer:
    content: str
    model_id: str
    live_llm: bool
    fallback_reason: str | None = None


def grounding_metrics(claims: list[Claim], bundle: Any | None) -> tuple[float, int]:
    """Evidence coverage / unsupported count over claims vs a frozen bundle (§15.3)."""
    bundle_refs = {ref.get("id") for ref in (bundle.source_refs if bundle else [])}
    supported = sum(
        1
        for c in claims
        if c.source_refs and {ref.get("id") for ref in c.source_refs} <= bundle_refs
    )
    coverage = supported / len(claims) if claims else 1.0
    return coverage, len(claims) - supported


class AnswerComposer(Protocol):
    model_id: str
    live_llm: bool

    async def compose(self, *, claims: list[Claim], question: str | None) -> ComposedAnswer: ...


class DeterministicComposer:
    """Default: join the grounded claim statements (no live LLM, INV-16)."""

    model_id = DETERMINISTIC_MODEL_ID
    live_llm = False

    async def compose(self, *, claims: list[Claim], question: str | None) -> ComposedAnswer:
        return ComposedAnswer(
            content=compose_answer(claims), model_id=self.model_id, live_llm=False
        )


def _build_prompt(claims: list[Claim], question: str | None) -> str:
    facts = "\n".join(f"- {c.statement}" for c in claims) or "- (no execution evidence yet)"
    q = question or "What is the current execution progress?"
    return (
        "You are a progress mediator. Answer the user's question using ONLY the "
        "grounded facts below. Do not add facts, numbers, or outcomes that are not "
        "listed. If the facts are insufficient, say so explicitly. Be concise.\n\n"
        f"Grounded facts:\n{facts}\n\nUser question: {q}"
    )


async def _default_transport(payload: dict[str, Any]) -> str | None:
    """Real OpenAI-compatible chat call. None on any failure (→ deterministic fallback)."""
    import httpx

    api_key = settings.openai_api_key
    base_url = settings.openai_api_base_url or "https://api.openai.com/v1"
    if not api_key:
        return None
    try:
        async with httpx.AsyncClient(base_url=base_url, timeout=30.0, trust_env=False) as client:
            r = await client.post(
                "/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {api_key}"},
            )
            if r.status_code != 200:
                return None
            return r.json()["choices"][0]["message"]["content"]
    except Exception as exc:  # any transport failure falls back, never fail-open
        logger.warning("mediator LLM transport failed: %s", exc)
        return None


class LLMComposer:
    """Opt-in live LLM rephrasing of grounded claims, with deterministic fallback.

    ``transport`` is injectable for tests; the default reads the OpenAI-compatible
    endpoint from settings. The model is constrained to the supplied claims; an
    empty/failed result falls back so a grounded answer is always produced.
    """

    live_llm = True

    def __init__(
        self,
        *,
        model: str | None = None,
        transport: Transport | None = None,
        fallback: AnswerComposer | None = None,
    ) -> None:
        self.model_id = model or settings.mediator_llm_model
        self._transport = transport or _default_transport
        self._fallback = fallback or DeterministicComposer()

    async def compose(self, *, claims: list[Claim], question: str | None) -> ComposedAnswer:
        payload = {
            "model": self.model_id,
            "temperature": 0,
            "messages": [{"role": "user", "content": _build_prompt(claims, question)}],
        }
        try:
            text = await self._transport(payload)
        except Exception as exc:  # fallback, never fail-open
            logger.warning("mediator LLM compose failed: %s", exc)
            text = None
        if text and text.strip():
            return ComposedAnswer(content=text.strip(), model_id=self.model_id, live_llm=True)
        base = await self._fallback.compose(claims=claims, question=question)
        return ComposedAnswer(
            content=base.content,
            model_id=base.model_id,
            live_llm=False,
            fallback_reason="llm_unavailable",
        )


def llm_endpoint_configured() -> bool:
    """True when an OpenAI-compatible key is present (the live path's prerequisite)."""
    return bool(settings.openai_api_key and settings.openai_api_key.strip())


def select_composer() -> AnswerComposer:
    """Pick the live LLM composer only when enabled AND configured; else deterministic."""
    if settings.mediator_live_llm_enabled and llm_endpoint_configured():
        return LLMComposer()
    return DeterministicComposer()