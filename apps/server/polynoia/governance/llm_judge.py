"""Opt-in LLM judge — a SUPPLEMENT to the ReleaseGate detection layer (#7b).

系统总体设计 §17.4 step 7: "LLM judge 只能补充检测, 不能作为唯一防线." This module
asks an OpenAI-compatible model whether a candidate carries sensitive material the
pure deterministic detector (entity_detector) might have missed (confidential
names, internal hosts, contextual PII). It can only ADD findings — extra reason
codes / fields to mask — and never weakens the U1 policy or the deterministic
detector, which always run regardless (enforced at the gate, #7c).

Honesty / safety:
* OFF by default. ``select_judge`` returns the deterministic no-op judge unless
  ``release_llm_judge_enabled`` AND an endpoint is configured.
* Any transport failure, empty reply, or unparseable JSON falls back to the
  deterministic no-op (``fallback_reason="llm_unavailable"``) — never fail-open:
  the fallback adds nothing, but the policy + deterministic detector still ran.
* The judge is asked to report only field names / a boolean, never to echo the
  sensitive material, so its verdict cannot leak what it is protecting.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from polynoia.settings import settings

logger = logging.getLogger(__name__)

LLM_JUDGE_VERSION = "llm-judge-v1"
DETERMINISTIC_JUDGE_MODEL_ID = "none"
JUDGE_REASON_CODE = "judge_sensitive"

# A transport takes an OpenAI-compatible chat payload and returns the assistant
# text (or None on any failure). Injectable so tests never need a real provider.
Transport = Callable[[dict[str, Any]], Awaitable[str | None]]


@dataclass(frozen=True)
class JudgeVerdict:
    """Additive findings only. ``field_mask`` names extra fields to redact."""

    flagged: bool = False
    reason_codes: list[str] = field(default_factory=list)
    field_mask: list[str] = field(default_factory=list)
    model_id: str = DETERMINISTIC_JUDGE_MODEL_ID
    live_llm: bool = False
    fallback_reason: str | None = None


class EntityJudge(Protocol):
    model_id: str
    live_llm: bool

    async def judge(self, *, content: str, fields: dict[str, Any] | None) -> JudgeVerdict: ...


class DeterministicJudge:
    """Default no-op supplement: adds nothing. The deterministic detector + U1
    policy remain the defense whenever the live judge is disabled/unconfigured."""

    model_id = DETERMINISTIC_JUDGE_MODEL_ID
    live_llm = False

    async def judge(self, *, content: str, fields: dict[str, Any] | None) -> JudgeVerdict:
        return JudgeVerdict(model_id=self.model_id, live_llm=False)


def _build_prompt(content: str, fields: dict[str, Any] | None) -> str:
    field_lines = (
        "\n".join(f"- {k}: {v}" for k, v in (fields or {}).items() if isinstance(v, str))
        or "- (none)"
    )
    return (
        "You are a security reviewer for an output release gate. Decide whether the "
        "candidate below contains sensitive material (credentials, personal data, "
        "private filesystem paths, internal hosts, or confidential content) that "
        "should be masked before release. Respond ONLY with compact JSON of the "
        'form {"sensitive": true|false, "body": true|false, "fields": ["name", ...]}. '
        '"body" is true when the plain text itself is sensitive; "fields" lists the '
        "structured field names to mask. Do NOT echo the sensitive material.\n\n"
        f"Candidate text:\n{content}\n\nStructured fields:\n{field_lines}"
    )


async def _default_transport(payload: dict[str, Any]) -> str | None:
    """Real OpenAI-compatible chat call. None on any failure (→ deterministic no-op)."""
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
        logger.warning("release LLM judge transport failed: %s", exc)
        return None


def _parse_verdict(text: str, model_id: str) -> JudgeVerdict | None:
    """Parse the model's compact JSON. None when unparseable (→ fallback)."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("sensitive"), bool):
        return None
    if not data["sensitive"]:
        return JudgeVerdict(flagged=False, model_id=model_id, live_llm=True)
    mask: list[str] = []
    if data.get("body") is True:
        mask.append("content")
    raw_fields = data.get("fields")
    if isinstance(raw_fields, list):
        for name in raw_fields:
            if isinstance(name, str) and name and name not in mask:
                mask.append(name)
    return JudgeVerdict(
        flagged=True,
        reason_codes=[JUDGE_REASON_CODE],
        field_mask=mask,
        model_id=model_id,
        live_llm=True,
    )


class LLMJudge:
    """Opt-in live LLM supplement with deterministic no-op fallback.

    ``transport`` is injectable for tests; the default reads the OpenAI-compatible
    endpoint from settings. The model reports only a boolean + field names; an
    empty/failed/unparseable result falls back so the judge never blocks release on
    its own and never becomes the sole defense.
    """

    live_llm = True

    def __init__(
        self,
        *,
        model: str | None = None,
        transport: Transport | None = None,
        fallback: EntityJudge | None = None,
    ) -> None:
        self.model_id = model or settings.release_llm_judge_model
        self._transport = transport or _default_transport
        self._fallback = fallback or DeterministicJudge()

    async def judge(self, *, content: str, fields: dict[str, Any] | None) -> JudgeVerdict:
        payload = {
            "model": self.model_id,
            "temperature": 0,
            "messages": [{"role": "user", "content": _build_prompt(content, fields)}],
        }
        try:
            text = await self._transport(payload)
        except Exception as exc:  # fallback, never fail-open
            logger.warning("release LLM judge failed: %s", exc)
            text = None
        verdict = _parse_verdict(text.strip(), self.model_id) if text and text.strip() else None
        if verdict is not None:
            return verdict
        base = await self._fallback.judge(content=content, fields=fields)
        return JudgeVerdict(
            flagged=base.flagged,
            reason_codes=base.reason_codes,
            field_mask=base.field_mask,
            model_id=base.model_id,
            live_llm=False,
            fallback_reason="llm_unavailable",
        )


def llm_endpoint_configured() -> bool:
    """True when an OpenAI-compatible key is present (the live path's prerequisite)."""
    return bool(settings.openai_api_key and settings.openai_api_key.strip())


def select_judge() -> EntityJudge:
    """Pick the live judge only when enabled AND configured; else deterministic no-op."""
    if settings.release_llm_judge_enabled and llm_endpoint_configured():
        return LLMJudge()
    return DeterministicJudge()
