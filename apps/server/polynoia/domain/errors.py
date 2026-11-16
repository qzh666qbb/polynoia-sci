"""Stable error taxonomy + lightweight Result for expected-failure boundaries.

Pattern borrowed from ErgalicsStudio's AppError/Result (MIT) and CogitoAgent's
rich error codes — REWRITTEN for Python, not copied. Shared foundation for
CogitoAgent P1-2 (tool annotations + error codes) and ErgalicsStudio P0-5
(data-quality engine): built ONCE here, consumed by both.

Honest boundaries:
- Result is ONLY for expected failures (data validation, tool returns). It does
  NOT replace Python exceptions for programmer errors / illegal states.
- ``retriable`` is ADVISORY. runtime/effects keeps its authoritative retry_policy
  + INV-09 gate and consults this taxonomy only to TIGHTEN (block a known
  non-retriable code), never to loosen. Unrecognized / legacy codes are NOT in
  the effects deny-list, so existing retry behavior is preserved.
- Pure module: no SQLAlchemy, no pydantic, no I/O — portable + unit-testable.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

_MAX_CAUSE_DEPTH = 32


class ErrorCode(StrEnum):
    """Stable, serializable error codes (stored verbatim in the effect ledger)."""

    EINVALID = "EINVALID"          # malformed input / schema violation
    EDENIED = "EDENIED"            # approval / permission denied
    EAUTH = "EAUTH"                # authentication failed
    ENOTFOUND = "ENOTFOUND"        # missing resource
    ECONFLICT = "ECONFLICT"        # state conflict / illegal transition
    ETIMEOUT = "ETIMEOUT"          # deadline exceeded
    ERATELIMIT = "ERATELIMIT"      # throttled
    EUNAVAILABLE = "EUNAVAILABLE"  # transient upstream down
    EIO = "EIO"                    # I/O failure
    ENETWORK = "ENETWORK"          # network failure
    EUNSUPPORTED = "EUNSUPPORTED"  # operation not supported
    ECANCELLED = "ECANCELLED"      # aborted by user / caller
    EOVERFLOW = "EOVERFLOW"        # size / quota exceeded
    EUNKNOWN = "EUNKNOWN"          # unclassified


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    FATAL = "fatal"


# Advisory retriability: transient infra failures may retry; logical / permission
# / validation failures cannot be fixed by retrying.
_RETRIABLE_CODES = frozenset(
    {
        ErrorCode.ETIMEOUT,
        ErrorCode.ERATELIMIT,
        ErrorCode.EUNAVAILABLE,
        ErrorCode.EIO,
        ErrorCode.ENETWORK,
    }
)
_NON_RETRIABLE_CODES = frozenset(
    {
        ErrorCode.EINVALID,
        ErrorCode.EDENIED,
        ErrorCode.EAUTH,
        ErrorCode.ENOTFOUND,
        ErrorCode.ECONFLICT,
        ErrorCode.EUNSUPPORTED,
        ErrorCode.ECANCELLED,
        ErrorCode.EOVERFLOW,
    }
)
# EUNKNOWN is in neither set: unclassified → not ADVISED retriable, but the
# effects gate does not block it (the gate only blocks canonical non-retriable).

# String-valued deny-list the effects ledger consults. Canonical codes ONLY —
# legacy strings (E_IO / E_TIMEOUT / PreEffectGateDenied / …) are absent, so the
# additive gate never changes their existing retry behavior.
NON_RETRIABLE_ERROR_CODES: frozenset[str] = frozenset(
    c.value for c in _NON_RETRIABLE_CODES
)


def is_retriable_code(code: str | ErrorCode) -> bool:
    """Advisory: is this a canonical transient (retriable) code?

    Unknown / legacy codes return False (conservative advice). This is NOT the
    effects gate — the gate blocks only ``NON_RETRIABLE_ERROR_CODES`` and leaves
    unrecognized codes retriable-by-default to preserve existing behavior.
    """
    try:
        ec = ErrorCode(code)
    except ValueError:
        return False
    return ec in _RETRIABLE_CODES


@dataclass(frozen=True)
class AppError:
    """A classified, serializable error value with an anti-cycle cause chain."""

    code: ErrorCode
    message: str
    severity: Severity = Severity.ERROR
    retriable: bool = False
    details: dict[str, Any] = field(default_factory=dict)
    cause: AppError | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.code, ErrorCode):
            object.__setattr__(self, "code", ErrorCode(self.code))
        if not isinstance(self.severity, Severity):
            object.__setattr__(self, "severity", Severity(self.severity))
        if self.cause is self:
            raise ValueError("AppError cause cannot reference itself")

    def cause_chain(self) -> Iterator[AppError]:
        """Walk self → cause → … with cycle + depth guards (never infinite)."""
        seen: set[int] = set()
        node: AppError | None = self
        depth = 0
        while node is not None and id(node) not in seen and depth < _MAX_CAUSE_DEPTH:
            seen.add(id(node))
            yield node
            node = node.cause
            depth += 1

    def root_cause(self) -> AppError:
        last = self
        for node in self.cause_chain():
            last = node
        return last

    def to_dict(self) -> dict[str, Any]:
        """Nested, JSON-safe dict built from the guarded chain (no recursion blowup)."""
        nodes = list(self.cause_chain())
        out: dict[str, Any] | None = None
        for node in reversed(nodes):
            d: dict[str, Any] = {
                "code": node.code.value,
                "message": node.message,
                "severity": node.severity.value,
                "retriable": node.retriable,
                "details": dict(node.details),
            }
            if out is not None:
                d["cause"] = out
            out = d
        return out  # type: ignore[return-value]  # chain always yields >=1 (self)


def app_error(
    code: str | ErrorCode,
    message: str,
    *,
    severity: Severity = Severity.ERROR,
    retriable: bool | None = None,
    details: dict[str, Any] | None = None,
    cause: AppError | None = None,
) -> AppError:
    """Build an AppError; ``retriable`` defaults to the taxonomy's advice."""
    ec = code if isinstance(code, ErrorCode) else ErrorCode(code)
    return AppError(
        code=ec,
        message=message,
        severity=severity,
        retriable=is_retriable_code(ec) if retriable is None else retriable,
        details=dict(details or {}),
        cause=cause,
    )


# ── Lightweight Result: expected failures as VALUES (not exceptions) ──────────
@dataclass(frozen=True)
class Ok[T]:
    value: T

    @property
    def is_ok(self) -> bool:
        return True

    @property
    def is_err(self) -> bool:
        return False

    def unwrap(self) -> T:
        return self.value

    def unwrap_or(self, default: T) -> T:
        return self.value


@dataclass(frozen=True)
class Err:
    error: AppError

    @property
    def is_ok(self) -> bool:
        return False

    @property
    def is_err(self) -> bool:
        return True

    def unwrap(self) -> Any:
        raise ValueError(f"unwrap on Err: {self.error.code.value}: {self.error.message}")

    def unwrap_or(self, default: Any) -> Any:
        return default


type Result[T] = Ok[T] | Err


def ok[T](value: T) -> Ok[T]:
    return Ok(value)


def err(
    code: str | ErrorCode,
    message: str,
    *,
    severity: Severity = Severity.ERROR,
    retriable: bool | None = None,
    details: dict[str, Any] | None = None,
    cause: AppError | None = None,
) -> Err:
    return Err(
        app_error(
            code,
            message,
            severity=severity,
            retriable=retriable,
            details=details,
            cause=cause,
        )
    )


def wrap_sync[T](
    fn: Callable[[], T],
    *,
    code: str | ErrorCode = ErrorCode.EUNKNOWN,
    message: str | None = None,
) -> Result[T]:
    """Run ``fn`` at an expected-failure boundary; an exception becomes an Err.

    Only for boundaries where failure is a normal outcome (validation, parsing,
    tool returns). Programmer errors should still raise — do not wrap everything.
    """
    try:
        return Ok(fn())
    except Exception as exc:  # boundary converts ANY expected failure to a value
        return err(
            code,
            message or str(exc) or type(exc).__name__,
            details={"exception_type": type(exc).__name__},
        )


def partition_results[T](
    results: Iterable[Result[T]],
) -> tuple[list[T], list[AppError]]:
    """Split a batch into (ok values, errors) — the GIGO 'good rows not blocked
    by bad rows' primitive the data-quality engine (Ergalics P0-5) builds on."""
    oks: list[T] = []
    errs: list[AppError] = []
    for r in results:
        if r.is_ok:
            oks.append(r.unwrap())
        else:
            errs.append(r.error)
    return oks, errs