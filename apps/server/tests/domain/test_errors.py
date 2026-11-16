"""Unit tests for the shared error taxonomy + Result (CogitoAgent P1-2 /
ErgalicsStudio P0-5 foundation). Pure — no DB, no I/O.

Pins: stable codes, advisory retriability, the canonical-only effects deny-list
(legacy codes absent → zero regression), anti-cycle cause chain, and Result as
expected-failure VALUES (not a replacement for exceptions).
"""

from __future__ import annotations

import json

import pytest

from polynoia.domain.errors import (
    NON_RETRIABLE_ERROR_CODES,
    AppError,
    Err,
    ErrorCode,
    Ok,
    Severity,
    app_error,
    err,
    is_retriable_code,
    ok,
    partition_results,
    wrap_sync,
)

# ── stable codes + advisory retriability ─────────────────────────────


def test_codes_are_stable_strings():
    assert ErrorCode.ETIMEOUT.value == "ETIMEOUT"
    assert ErrorCode("EDENIED") is ErrorCode.EDENIED
    # str enum → serializes verbatim into the ledger.
    assert json.dumps({"code": ErrorCode.EIO}) == '{"code": "EIO"}'


def test_transient_codes_advised_retriable():
    for c in ("ETIMEOUT", "ERATELIMIT", "EUNAVAILABLE", "EIO", "ENETWORK"):
        assert is_retriable_code(c) is True
        assert app_error(c, "x").retriable is True


def test_logical_codes_advised_non_retriable():
    for c in ("EINVALID", "EDENIED", "EAUTH", "ENOTFOUND", "ECONFLICT",
              "EUNSUPPORTED", "ECANCELLED", "EOVERFLOW"):
        assert is_retriable_code(c) is False
        assert app_error(c, "x").retriable is False


def test_unknown_and_legacy_codes_not_advised_retriable():
    # Conservative advice: unclassified / legacy strings are not canonical-transient.
    for c in ("EUNKNOWN", "E_IO", "E_TIMEOUT", "PreEffectGateDenied", "boom", ""):
        assert is_retriable_code(c) is False


def test_denylist_is_canonical_only_no_legacy():
    # The effects gate blocks ONLY these. Legacy codes must be ABSENT so the
    # additive gate never changes their existing retry behavior.
    assert "EDENIED" in NON_RETRIABLE_ERROR_CODES
    assert "EINVALID" in NON_RETRIABLE_ERROR_CODES
    for legacy in ("E_IO", "E_TIMEOUT", "E", "PreEffectGateDenied", "PreEffectGateError", "EUNKNOWN"):
        assert legacy not in NON_RETRIABLE_ERROR_CODES
    # Every deny-list member is a real canonical code.
    assert all(ErrorCode(c) for c in NON_RETRIABLE_ERROR_CODES)


def test_app_error_explicit_retriable_overrides_advice():
    assert app_error("ETIMEOUT", "x", retriable=False).retriable is False
    assert app_error("EDENIED", "x", retriable=True).retriable is True


def test_app_error_coerces_str_code_and_severity():
    e = AppError(code="EIO", message="disk", severity="warning")  # type: ignore[arg-type]
    assert e.code is ErrorCode.EIO and e.severity is Severity.WARNING


def test_app_error_invalid_code_raises():
    with pytest.raises(ValueError):
        app_error("NOT_A_CODE", "x")


# ── anti-cycle cause chain ───────────────────────────────────────────


def test_cause_chain_walks_to_root():
    root = app_error("EIO", "disk")
    mid = app_error("EUNAVAILABLE", "upstream", cause=root)
    top = app_error("ETIMEOUT", "outer", cause=mid)
    assert [c.code.value for c in top.cause_chain()] == ["ETIMEOUT", "EUNAVAILABLE", "EIO"]
    assert top.root_cause() is root


def test_cause_chain_terminates_on_self_cycle():
    a = app_error("EIO", "a")
    object.__setattr__(a, "cause", a)  # forge a → a
    assert [c.code.value for c in a.cause_chain()] == ["EIO"]  # visited-id guard
    assert a.root_cause() is a
    a.to_dict()  # must not blow the stack


def test_cause_chain_terminates_on_cycle():
    a = app_error("EIO", "a")
    b = app_error("EUNAVAILABLE", "b", cause=a)
    object.__setattr__(a, "cause", b)  # forge a → b → a cycle
    chain = list(a.cause_chain())
    assert len(chain) == 2  # visited-id guard stops the loop
    assert a.root_cause() is b
    # to_dict must not blow the stack on a cyclic chain.
    d = a.to_dict()
    assert d["code"] == "EIO" and d["cause"]["code"] == "EUNAVAILABLE"


def test_cause_chain_depth_capped():
    node = app_error("EIO", "leaf")
    for _ in range(60):
        node = app_error("EUNAVAILABLE", "wrap", cause=node)
    assert len(list(node.cause_chain())) <= 32


def test_to_dict_nested_and_json_safe():
    root = app_error("EIO", "disk", details={"path": "/x"})
    top = app_error("ETIMEOUT", "outer", cause=root)
    d = top.to_dict()
    assert d["code"] == "ETIMEOUT"
    assert d["cause"]["code"] == "EIO"
    assert d["cause"]["details"] == {"path": "/x"}
    json.dumps(d)  # must serialize


# ── Result: expected failures as values ──────────────────────────────


def test_ok_err_predicates_and_unwrap():
    o = ok(42)
    assert isinstance(o, Ok) and o.is_ok and not o.is_err
    assert o.unwrap() == 42 and o.unwrap_or(0) == 42
    e = err("EINVALID", "bad")
    assert isinstance(e, Err) and e.is_err and not e.is_ok
    assert e.unwrap_or(99) == 99
    assert e.error.code is ErrorCode.EINVALID


def test_err_unwrap_raises():
    with pytest.raises(ValueError):
        err("EDENIED", "no").unwrap()


def test_wrap_sync_success():
    r = wrap_sync(lambda: 7)
    assert r.is_ok and r.unwrap() == 7


def test_wrap_sync_failure_becomes_value():
    r = wrap_sync(lambda: 1 / 0)
    assert r.is_err
    assert r.error.code is ErrorCode.EUNKNOWN
    assert r.error.details["exception_type"] == "ZeroDivisionError"


def test_wrap_sync_custom_code_and_message():
    def boom():
        raise TimeoutError("slow")

    r = wrap_sync(boom, code="ETIMEOUT", message="deadline exceeded")
    assert r.is_err and r.error.code is ErrorCode.ETIMEOUT
    assert r.error.message == "deadline exceeded"
    assert r.error.retriable is True


def test_partition_results_splits_good_from_bad():
    oks, errs = partition_results([ok(1), err("EINVALID", "bad"), ok(2), err("EDENIED", "no")])
    assert oks == [1, 2]
    assert [e.code.value for e in errs] == ["EINVALID", "EDENIED"]


def test_partition_empty():
    assert partition_results([]) == ([], [])