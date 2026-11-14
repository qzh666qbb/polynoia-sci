"""#7a deterministic entity detector — pure, offline, no model."""

from __future__ import annotations

from polynoia.governance.entity_detector import (
    ENTITY_DETECTOR_VERSION,
    detect_entities,
)


def test_benign_prose_detects_nothing():
    d = detect_entities("The task finished successfully. 3 of 5 subtasks done.")
    assert not d.detected
    assert d.field_mask == []
    assert d.reason_codes == []
    assert d.version == ENTITY_DETECTOR_VERSION


def test_secret_in_body_masks_content():
    d = detect_entities("key is sk-abcdefgh12345678 ok")
    assert d.detected
    assert d.field_mask == ["content"]
    assert d.reason_codes == ["entity_secret"]
    assert all(h.field is None for h in d.hits)


def test_bearer_and_kv_secret_kinds():
    # Both credential shapes map to the single "secret" kind (one hit per kind/field).
    d = detect_entities("Authorization: Bearer abcdef123456789 and password=hunter2")
    assert d.reason_codes == ["entity_secret"]
    assert len(d.hits) == 1
    assert detect_entities("Bearer abcdef123456789").reason_codes == ["entity_secret"]
    assert detect_entities("password=hunter2").reason_codes == ["entity_secret"]


def test_absolute_path_masks_content():
    d = detect_entities("open /Users/alice/secret.txt now")
    assert d.reason_codes == ["entity_path"]
    assert d.field_mask == ["content"]


def test_windows_path():
    d = detect_entities(r"see C:\Users\bob\file.txt")
    assert d.reason_codes == ["entity_path"]


def test_pii_mobile_and_id_and_email():
    # All three shapes map to the single "pii" kind (one hit per kind/field).
    d = detect_entities("call 13812345678 or mail a.b@example.com id 11010119900101123X")
    assert d.reason_codes == ["entity_pii"]
    assert len(d.hits) == 1
    assert detect_entities("call 13812345678").reason_codes == ["entity_pii"]
    assert detect_entities("mail a.b@example.com").reason_codes == ["entity_pii"]
    assert detect_entities("id 11010119900101123X").reason_codes == ["entity_pii"]


def test_structured_fields_mask_only_offending_keys():
    d = detect_entities(
        "summary",
        {"title": "release notes", "token": "token=abc123456", "note": "plain"},
    )
    assert d.field_mask == ["token"]
    assert d.reason_codes == ["entity_secret"]
    assert {h.field for h in d.hits} == {"token"}


def test_mixed_kinds_sorted_reason_codes():
    d = detect_entities("mail a@b.com path /etc/passwd key sk-abcdefgh12345678")
    assert d.reason_codes == ["entity_path", "entity_pii", "entity_secret"]
    assert d.field_mask == ["content"]


def test_non_string_fields_ignored():
    d = detect_entities("body", {"count": 3, "flag": True, "nested": {"x": "sk-abcdefgh12345678"}})
    assert not d.detected


def test_hits_never_carry_raw_secret_value():
    d = detect_entities("sk-abcdefgh12345678")
    # EntityHit exposes only kind + field, never the matched material.
    assert all(set(h.__dict__) == {"kind", "field"} for h in d.hits)
