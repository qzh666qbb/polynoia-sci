"""#7b opt-in LLM judge — supplement only, deterministic no-op fallback.

Freeze the #7b exit conditions (系统总体设计 §17.4 step 7, §31.3):
* DeterministicJudge (default) adds nothing; the detector + policy stay the defense.
* LLMJudge (opt-in) reports only a boolean + field names; sensitive → additive
  reason code / mask, not-sensitive → empty. Empty / None / raising / unparseable
  transport falls back to the deterministic no-op (never fail-open) and is honestly
  marked live_llm=False, fallback_reason="llm_unavailable".
* select_judge picks the live path only when enabled AND an endpoint is configured.
* The verdict never echoes the sensitive material (only field names / a flag).
"""

from __future__ import annotations

from polynoia.governance.llm_judge import (
    DETERMINISTIC_JUDGE_MODEL_ID,
    JUDGE_REASON_CODE,
    DeterministicJudge,
    LLMJudge,
    llm_endpoint_configured,
    select_judge,
)
from polynoia.settings import settings

# ── DeterministicJudge (default, no live LLM) ──────────────────────────


async def test_deterministic_judge_adds_nothing() -> None:
    out = await DeterministicJudge().judge(content="sk-abcdefgh12345678", fields=None)
    assert out.flagged is False
    assert out.reason_codes == []
    assert out.field_mask == []
    assert out.model_id == DETERMINISTIC_JUDGE_MODEL_ID
    assert out.live_llm is False
    assert out.fallback_reason is None


# ── LLMJudge (opt-in live supplement + deterministic fallback) ─────────


async def test_llm_judge_sensitive_body_and_fields() -> None:
    async def transport(payload):
        return '{"sensitive": true, "body": true, "fields": ["token", "token"]}'

    out = await LLMJudge(model="test-model", transport=transport).judge(
        content="internal host 10.0.0.9", fields={"token": "x"}
    )
    assert out.live_llm is True
    assert out.model_id == "test-model"
    assert out.flagged is True
    assert out.reason_codes == [JUDGE_REASON_CODE]
    assert out.field_mask == ["content", "token"]  # dedup, body first
    assert out.fallback_reason is None


async def test_llm_judge_sensitive_fields_only() -> None:
    async def transport(payload):
        return '{"sensitive": true, "body": false, "fields": ["note"]}'

    out = await LLMJudge(transport=transport).judge(content="benign", fields={"note": "x"})
    assert out.flagged is True
    assert out.field_mask == ["note"]  # no "content" when body is clean


async def test_llm_judge_not_sensitive_is_empty() -> None:
    async def transport(payload):
        return '{"sensitive": false, "body": false, "fields": []}'

    out = await LLMJudge(transport=transport).judge(content="all good", fields=None)
    assert out.live_llm is True
    assert out.flagged is False
    assert out.reason_codes == []
    assert out.field_mask == []


async def test_llm_judge_empty_falls_back() -> None:
    async def transport(payload):
        return "   "

    out = await LLMJudge(transport=transport).judge(content="x", fields=None)
    assert out.live_llm is False
    assert out.fallback_reason == "llm_unavailable"
    assert out.flagged is False
    assert out.model_id == DETERMINISTIC_JUDGE_MODEL_ID


async def test_llm_judge_none_falls_back() -> None:
    async def transport(payload):
        return None

    out = await LLMJudge(transport=transport).judge(content="x", fields=None)
    assert out.live_llm is False
    assert out.fallback_reason == "llm_unavailable"
    assert out.flagged is False


async def test_llm_judge_transport_raises_falls_back() -> None:
    async def transport(payload):
        raise RuntimeError("provider down")

    out = await LLMJudge(transport=transport).judge(content="x", fields=None)
    assert out.live_llm is False  # never fail-open (§31.3)
    assert out.fallback_reason == "llm_unavailable"
    assert out.flagged is False


async def test_llm_judge_unparseable_falls_back() -> None:
    async def transport(payload):
        return "this is not json"

    out = await LLMJudge(transport=transport).judge(content="x", fields=None)
    assert out.live_llm is False
    assert out.fallback_reason == "llm_unavailable"
    assert out.flagged is False


async def test_llm_judge_missing_sensitive_key_falls_back() -> None:
    async def transport(payload):
        return '{"body": true, "fields": ["note"]}'  # no boolean "sensitive"

    out = await LLMJudge(transport=transport).judge(content="x", fields=None)
    assert out.live_llm is False
    assert out.fallback_reason == "llm_unavailable"
    assert out.flagged is False


async def test_llm_judge_prompt_is_constrained_and_no_echo() -> None:
    seen: list[dict] = []

    async def transport(payload):
        seen.append(payload)
        return '{"sensitive": false}'

    await LLMJudge(model="m", transport=transport).judge(
        content="candidate body text", fields={"note": "field text", "count": 3}
    )
    assert len(seen) == 1
    payload = seen[0]
    assert payload["model"] == "m"
    assert payload["temperature"] == 0
    prompt = payload["messages"][0]["content"]
    assert "candidate body text" in prompt
    assert "note: field text" in prompt
    assert "count" not in prompt  # non-string fields are not sent
    assert "JSON" in prompt
    assert "Do NOT echo" in prompt  # instructed not to leak the material


async def test_llm_judge_verdict_never_carries_raw_secret() -> None:
    async def transport(payload):
        return '{"sensitive": true, "body": true, "fields": ["token"]}'

    out = await LLMJudge(transport=transport).judge(
        content="sk-abcdefgh12345678", fields={"token": "sk-secret9999"}
    )
    # Only field names / a flag — the matched material is never in the verdict.
    assert "sk-abcdefgh12345678" not in str(out.field_mask)
    assert "sk-secret9999" not in str(out.field_mask)
    assert out.field_mask == ["content", "token"]


# ── select_judge (enabled AND configured gate) ─────────────────────────


def test_select_judge_disabled_is_deterministic(monkeypatch) -> None:
    monkeypatch.setattr(settings, "release_llm_judge_enabled", False)
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    assert isinstance(select_judge(), DeterministicJudge)


def test_select_judge_enabled_unconfigured_is_deterministic(monkeypatch) -> None:
    monkeypatch.setattr(settings, "release_llm_judge_enabled", True)
    monkeypatch.setattr(settings, "openai_api_key", None)
    assert llm_endpoint_configured() is False
    assert isinstance(select_judge(), DeterministicJudge)


def test_select_judge_enabled_configured_is_llm(monkeypatch) -> None:
    monkeypatch.setattr(settings, "release_llm_judge_enabled", True)
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    assert llm_endpoint_configured() is True
    assert isinstance(select_judge(), LLMJudge)
