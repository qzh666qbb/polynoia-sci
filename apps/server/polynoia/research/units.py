"""Unit system + significant figures (ErgalicsStudio P1-4).

Pattern borrowed from ErgalicsStudio's ``units`` core — the 7-dimension SI
exponent vector, recursive-descent unit-expression parser, longest-first SI
prefix matching, difference-only affine temperature, and sigfig string
decomposition (MIT) — REWRITTEN for Python, not copied. Pure functions, zero
SQLAlchemy / zero I/O: unit expressions and numeric strings arrive as plain
``str`` (the caller reads CSV/JSON at the boundary). STEM analysis / writing
skills call this to catch an agent's dimensional errors (e.g. treating
``J/(mol·K)`` — molar entropy / heat capacity — as if it were energy).

Surfaces:
* ``parse_unit``        — recursive-descent parse of ``J/(mol·K)``, ``m/s^2``,
  ``kg·m/s^2``, ``km``, ``mM`` … into a ``Unit`` (dimension + SI scale).
* ``compatible``        — do two units share the same 7-dimension vector?
* ``convert``           — linear (multiplicative) conversion between compatible
  units. REFUSES absolute affine (°C/°F) conversion — see the boundary below.
* ``convert_difference``— convert a Δ quantity; affine offsets cancel, so
  Δ°F → ΔK = 5/9 works while absolute °F → K does not.
* ``sigfigs``           — count significant figures from the WRITTEN string
  (trailing-zero precision is preserved, not guessed from a float).
* ``round_sigfigs`` / ``format_sigfigs`` — round / render to n significant figures.
* ``parse_quantity``    — split ``"1.2300 J/(mol·K)"`` into value + sigfigs + unit.

Honest boundaries (never overclaim):
* Dimensional algebra is LINEAR (multiply / divide / power) over the 7 SI base
  exponents [m, kg, s, A, K, mol, cd]. It is not a full quantity calculus.
* °C and °F are AFFINE (offset) units. Only DIFFERENCES convert (Δ°C = ΔK,
  Δ°F = 5/9·ΔK). Absolute offset conversion (°C → K via +273.15) is INTENTIONALLY
  NOT SUPPORTED: an additive offset is incompatible with linear dimensional
  algebra, so ``convert`` returns ``EUNSUPPORTED`` rather than silently pretending
  a temperature is a linear quantity. Use ``convert_difference`` for Δ values.
* Prefix matching is longest-first and an EXACT symbol always wins over a
  prefix decomposition (so ``cd`` is candela, not centi-day; ``min`` is minute).
  The mass base is the gram (``g`` = 1e-3 kg); prefixes attach to it, so ``kg``
  resolves as kilo+gram = 1 kg. Prefixes on affine temperature are rejected.
* ``sigfigs`` trailing-zero convention: trailing zeros are significant only when
  a decimal point or scientific notation is present. Integer trailing zeros
  (``100``) are AMBIGUOUS and treated as NOT significant (→ 1); ``100.`` → 3,
  ``1.00e2`` → 3. An all-zero mantissa reports 1 (a stated convention, not a
  measurement claim). This decomposes the written string — it never invents
  precision a float already lost.
* Conversion factors are exact SI definitions / pinned constants (eV, cal, atm,
  Da), not measured-quantity uncertainties. Arithmetic is float; tests pin to
  hand-computed exact values with a dual tolerance.
* ``Result`` is used ONLY at expected-failure boundaries (parse, conversion,
  sigfig of a non-number). Programmer errors still raise.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from polynoia.domain.errors import ErrorCode, Result, err, ok

# SI base dimension order: length, mass, time, current, temperature, amount,
# luminous intensity. The exponent vector is the identity of a dimension.
DIM_NAMES = ("m", "kg", "s", "A", "K", "mol", "cd")

UNITS_LABEL = "量纲代数仅线性(乘除幂);°C/°F 仅按差值换算,绝对偏移换算明确放弃(与线性量纲代数不兼容)"
SIGFIG_LABEL = "有效数字按书写字符串分解;整数尾零无小数点视为不显著(约定,非猜测),全零记 1"

# A pathological exponent (m^1e9) must not materialize an overflowing scale.
_MAX_EXPONENT = 100.0
# Dimensions are compared with a tolerance so fractional powers (m^0.5) stay
# compatible across float rounding without admitting genuinely different dims.
_DIM_EPS = 1e-9


def _dim(
    length: float = 0.0,
    mass: float = 0.0,
    time: float = 0.0,
    current: float = 0.0,
    temp: float = 0.0,
    amount: float = 0.0,
    luminous: float = 0.0,
) -> tuple[float, ...]:
    return (
        float(length),
        float(mass),
        float(time),
        float(current),
        float(temp),
        float(amount),
        float(luminous),
    )


def _dim_add(a: tuple[float, ...], b: tuple[float, ...]) -> tuple[float, ...]:
    return tuple(x + y for x, y in zip(a, b, strict=True))


def _dim_sub(a: tuple[float, ...], b: tuple[float, ...]) -> tuple[float, ...]:
    return tuple(x - y for x, y in zip(a, b, strict=True))


def _dim_scale(a: tuple[float, ...], n: float) -> tuple[float, ...]:
    return tuple(x * n for x in a)


def _dim_dict(a: tuple[float, ...]) -> dict[str, float]:
    """Named exponents, integral floats rendered as ints for clean JSON."""
    return {
        name: (int(e) if float(e).is_integer() else e)
        for name, e in zip(DIM_NAMES, a, strict=True)
    }


@dataclass(frozen=True)
class Unit:
    """A parsed unit: its dimension vector, SI scale, and affine offset.

    ``scale`` is multiplicative: 1 [this unit] = ``scale`` [SI base units].
    ``offset`` is nonzero ONLY for affine temperature (°C/°F) and is used solely
    to document the abandoned absolute conversion; ``affine`` flags those units
    so ``convert`` can refuse them honestly.
    """

    symbol: str
    dim: tuple[float, ...]
    scale: float
    offset: float = 0.0
    affine: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "dimension": _dim_dict(self.dim),
            "scale": self.scale,
            "offset": self.offset,
            "affine": self.affine,
        }


def _u(
    symbol: str,
    dim: tuple[float, ...],
    scale: float,
    offset: float = 0.0,
    affine: bool = False,
) -> Unit:
    return Unit(symbol=symbol, dim=dim, scale=scale, offset=offset, affine=affine)


# ── Unit registry (exact SI definitions + pinned constants) ───────────────────
# The mass base is the GRAM so SI prefixes attach correctly (kg = kilo+gram).
_UNITS: dict[str, Unit] = {
    # SI base
    "m": _u("m", _dim(length=1), 1.0),
    "g": _u("g", _dim(mass=1), 1e-3),
    "s": _u("s", _dim(time=1), 1.0),
    "A": _u("A", _dim(current=1), 1.0),
    "K": _u("K", _dim(temp=1), 1.0),
    "mol": _u("mol", _dim(amount=1), 1.0),
    "cd": _u("cd", _dim(luminous=1), 1.0),
    # coherent SI derived
    "N": _u("N", _dim(length=1, mass=1, time=-2), 1.0),
    "J": _u("J", _dim(length=2, mass=1, time=-2), 1.0),
    "W": _u("W", _dim(length=2, mass=1, time=-3), 1.0),
    "Pa": _u("Pa", _dim(length=-1, mass=1, time=-2), 1.0),
    "C": _u("C", _dim(time=1, current=1), 1.0),
    "V": _u("V", _dim(length=2, mass=1, time=-3, current=-1), 1.0),
    "F": _u("F", _dim(length=-2, mass=-1, time=4, current=2), 1.0),
    "Ω": _u("Ω", _dim(length=2, mass=1, time=-3, current=-2), 1.0),
    "S": _u("S", _dim(length=-2, mass=-1, time=3, current=2), 1.0),
    "Wb": _u("Wb", _dim(length=2, mass=1, time=-2, current=-1), 1.0),
    "T": _u("T", _dim(mass=1, time=-2, current=-1), 1.0),
    "H": _u("H", _dim(length=2, mass=1, time=-2, current=-2), 1.0),
    "Hz": _u("Hz", _dim(time=-1), 1.0),
    "lm": _u("lm", _dim(luminous=1), 1.0),
    "lx": _u("lx", _dim(length=-2, luminous=1), 1.0),
    "Bq": _u("Bq", _dim(time=-1), 1.0),
    "Gy": _u("Gy", _dim(length=2, time=-2), 1.0),
    "Sv": _u("Sv", _dim(length=2, time=-2), 1.0),
    "kat": _u("kat", _dim(amount=1, time=-1), 1.0),
    "rad": _u("rad", _dim(), 1.0),
    "sr": _u("sr", _dim(), 1.0),
    "1": _u("1", _dim(), 1.0),
    # non-SI accepted / pinned constants
    "L": _u("L", _dim(length=3), 1e-3),
    "t": _u("t", _dim(mass=1), 1e3),
    "min": _u("min", _dim(time=1), 60.0),
    "h": _u("h", _dim(time=1), 3600.0),
    "d": _u("d", _dim(time=1), 86400.0),
    "eV": _u("eV", _dim(length=2, mass=1, time=-2), 1.602176634e-19),
    "Da": _u("Da", _dim(mass=1), 1.66053906660e-27),
    "bar": _u("bar", _dim(length=-1, mass=1, time=-2), 1e5),
    "atm": _u("atm", _dim(length=-1, mass=1, time=-2), 101325.0),
    "cal": _u("cal", _dim(length=2, mass=1, time=-2), 4.184),
    "Å": _u("Å", _dim(length=1), 1e-10),
    "%": _u("%", _dim(), 0.01),
    # affine temperature — DIFFERENCE-ONLY (absolute offset conversion abandoned)
    "°C": _u("°C", _dim(temp=1), 1.0, offset=273.15, affine=True),
    "°F": _u("°F", _dim(temp=1), 5.0 / 9.0, offset=273.15 - 32.0 * 5.0 / 9.0, affine=True),
}
# ASCII / spelling aliases resolve to the same canonical unit.
for _alias, _canon in (
    ("ohm", "Ω"),
    ("l", "L"),
    ("liter", "L"),
    ("litre", "L"),
    ("degC", "°C"),
    ("celsius", "°C"),
    ("degF", "°F"),
    ("fahrenheit", "°F"),
    ("angstrom", "Å"),
    ("sec", "s"),
    ("amp", "A"),
):
    _UNITS[_alias] = _UNITS[_canon]

# SI prefixes Q..y (2022 additions included). Longest-first matching is derived
# from key length at lookup time. "u" is an ASCII alias for micro (μ / µ).
_PREFIXES: dict[str, float] = {
    "Q": 1e30, "R": 1e27, "Y": 1e24, "Z": 1e21, "E": 1e18, "P": 1e15, "T": 1e12,
    "G": 1e9, "M": 1e6, "k": 1e3, "h": 1e2, "da": 1e1, "d": 1e-1, "c": 1e-2,
    "m": 1e-3, "μ": 1e-6, "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15,
    "a": 1e-18, "z": 1e-21, "r": 1e-24, "y": 1e-27,
}
_PREFIXES_BY_LEN = sorted(_PREFIXES, key=len, reverse=True)


class _UnitError(Exception):
    """Internal parse/algebra failure, caught at the ``parse_unit`` boundary."""


def _resolve_symbol(tok: str) -> Unit:
    """Exact symbol first, then longest-first prefix + base symbol."""
    if tok in _UNITS:
        return _UNITS[tok]
    for p in _PREFIXES_BY_LEN:
        if tok.startswith(p):
            rest = tok[len(p):]
            if rest in _UNITS:
                base = _UNITS[rest]
                if base.affine:
                    raise _UnitError(
                        f"prefix on affine temperature unit '{tok}' is not supported"
                    )
                return _u(tok, base.dim, base.scale * _PREFIXES[p])
    raise _UnitError(f"unknown unit symbol '{tok}'")


# ── Tokenizer + recursive-descent parser ──────────────────────────────────────
_SUPERSCRIPT = {
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4", "⁵": "5",
    "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9", "⁻": "-", "⁺": "+",
}
_SUPER_RUN = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]+")
# A word is a run of letters / unit glyphs (°C, μ, Ω, Å). Digits are exponents or
# dimensionless scales, never part of a symbol.
_TOKEN = re.compile(r"[A-Za-z°μΩÅ%]+|\d*\.?\d+|[*/^()+\-]")


def _normalize(expr: str) -> str:
    for ch in ("·", "⋅", "∙"):
        expr = expr.replace(ch, "*")
    expr = expr.replace("**", "^")
    expr = _SUPER_RUN.sub(lambda m: "^" + "".join(_SUPERSCRIPT[c] for c in m.group(0)), expr)
    return expr.replace("µ", "μ")


def _tokenize(expr: str) -> list[tuple[str, str]]:
    toks: list[tuple[str, str]] = []
    for raw in _TOKEN.findall(_normalize(expr)):
        if raw[0].isdigit() or (raw[0] == "." and len(raw) > 1):
            toks.append(("num", raw))
        elif raw in "*/^":
            toks.append(("op", raw))
        elif raw in "+-":
            toks.append(("sign", raw))
        elif raw == "(":
            toks.append(("lp", raw))
        elif raw == ")":
            toks.append(("rp", raw))
        else:
            toks.append(("word", raw))
    # Implicit multiplication: operand followed by operand (kg m, 2m, (a)(b)).
    out: list[tuple[str, str]] = []
    for t in toks:
        if out:
            prev = out[-1][0]
            if prev in ("word", "num", "rp") and t[0] in ("word", "num", "lp"):
                out.append(("op", "*"))
        out.append(t)
    return out


def _mul(a: Unit, b: Unit) -> Unit:
    scale = a.scale * b.scale
    if not math.isfinite(scale):
        raise _UnitError("unit scale overflowed in multiplication")
    return _u(f"{a.symbol}·{b.symbol}", _dim_add(a.dim, b.dim), scale)


def _div(a: Unit, b: Unit) -> Unit:
    if b.scale == 0:
        raise _UnitError("division by a zero-scale unit")
    scale = a.scale / b.scale
    if not math.isfinite(scale):
        raise _UnitError("unit scale overflowed in division")
    denom = b.symbol if not any(c in b.symbol for c in "·/") else f"({b.symbol})"
    return _u(f"{a.symbol}/{denom}", _dim_sub(a.dim, b.dim), scale)


def _pow(a: Unit, n: float) -> Unit:
    try:
        scale = a.scale ** n
    except OverflowError as exc:
        raise _UnitError("unit scale overflowed in power") from exc
    if not math.isfinite(scale):
        raise _UnitError("unit scale overflowed in power")
    base = a.symbol if not any(c in a.symbol for c in "·/^") else f"({a.symbol})"
    nn = int(n) if float(n).is_integer() else n
    return _u(f"{base}^{nn}", _dim_scale(a.dim, n), scale)


class _Parser:
    def __init__(self, toks: list[tuple[str, str]]) -> None:
        self.toks = toks
        self.i = 0

    def _peek(self) -> tuple[str, str] | None:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def _take(self) -> tuple[str, str]:
        t = self._peek()
        if t is None:
            raise _UnitError("unexpected end of unit expression")
        self.i += 1
        return t

    def expr(self) -> Unit:
        u = self.term()
        while (t := self._peek()) and t[0] == "op" and t[1] in "*/":
            self._take()
            rhs = self.term()
            u = _mul(u, rhs) if t[1] == "*" else _div(u, rhs)
        return u

    def term(self) -> Unit:
        u = self.factor()
        t = self._peek()
        if t and t[0] == "op" and t[1] == "^":
            self._take()
            u = _pow(u, self._exponent())
        return u

    def factor(self) -> Unit:
        kind, val = self._take()
        if kind == "lp":
            u = self.expr()
            close = self._peek()
            if not close or close[0] != "rp":
                raise _UnitError("missing closing ')' in unit expression")
            self._take()
            return u
        if kind == "word":
            return _resolve_symbol(val)
        if kind == "num":
            return _u(val, _dim(), float(val))
        raise _UnitError(f"unexpected token '{val}' in unit expression")

    def _exponent(self) -> float:
        sign = 1.0
        t = self._peek()
        if t and t[0] == "sign":
            self._take()
            sign = -1.0 if t[1] == "-" else 1.0
        kind, val = self._take()
        if kind != "num":
            raise _UnitError("exponent must be a number")
        n = sign * float(val)
        if abs(n) > _MAX_EXPONENT:
            raise _UnitError(f"exponent magnitude exceeds {_MAX_EXPONENT:g}")
        return n


def parse_unit(expr: str) -> Result[Unit]:
    """Parse a unit expression into a ``Unit`` (Result at the parse boundary).

    Accepts ``*`` / ``·`` / whitespace for multiplication, ``/`` for division,
    ``^`` / ``**`` / unicode superscripts for powers, and parentheses. Malformed
    input or an unknown symbol is an ``Err(EINVALID)`` value, never a half-parse.
    """
    if not isinstance(expr, str) or not expr.strip():
        return err(ErrorCode.EINVALID, "unit expression must be a non-empty string")
    try:
        toks = _tokenize(expr)
        if not toks:
            raise _UnitError("empty unit expression")
        p = _Parser(toks)
        u = p.expr()
        if p.i != len(toks):
            raise _UnitError(f"unexpected trailing token '{toks[p.i][1]}'")
        return ok(u)
    except _UnitError as exc:
        return err(ErrorCode.EINVALID, str(exc))
    except (ValueError, OverflowError) as exc:
        return err(ErrorCode.EINVALID, f"malformed unit expression: {exc}")


def compatible(a: Unit, b: Unit) -> bool:
    """True when two units share the same 7-dimension exponent vector."""
    return all(abs(x - y) <= _DIM_EPS for x, y in zip(a.dim, b.dim, strict=True))


def units_compatible(a_expr: str, b_expr: str) -> Result[bool]:
    """Parse two expressions and report dimensional compatibility (Result)."""
    ua = parse_unit(a_expr)
    if ua.is_err:
        return ua
    ub = parse_unit(b_expr)
    if ub.is_err:
        return ub
    return ok(compatible(ua.unwrap(), ub.unwrap()))


def convert(value: float, from_unit: Unit, to_unit: Unit) -> Result[float]:
    """Linear conversion of an ABSOLUTE quantity between compatible units.

    Refuses affine (°C/°F) units honestly: an additive offset is incompatible
    with linear dimensional algebra. Use ``convert_difference`` for Δ values.
    """
    if not compatible(from_unit, to_unit):
        return err(
            ErrorCode.EINVALID,
            f"incompatible dimensions: {from_unit.symbol} vs {to_unit.symbol}",
        )
    if from_unit.affine or to_unit.affine:
        return err(
            ErrorCode.EUNSUPPORTED,
            "absolute °C/°F offset conversion is intentionally unsupported "
            "(incompatible with linear dimensional algebra); use convert_difference for Δ",
        )
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return err(ErrorCode.EINVALID, "value must be a number")
    if to_unit.scale == 0:
        return err(ErrorCode.EINVALID, "target unit has zero scale")
    result = float(value) * from_unit.scale / to_unit.scale
    if not math.isfinite(result):
        return err(ErrorCode.EOVERFLOW, "conversion result overflowed")
    return ok(result)


def convert_difference(delta: float, from_unit: Unit, to_unit: Unit) -> Result[float]:
    """Convert a DIFFERENCE (Δ) between compatible units; affine offsets cancel.

    This is the honest path for temperature intervals: Δ°F → ΔK = 5/9, Δ°C = ΔK.
    It never applies an absolute offset, so it cannot mislabel a temperature.
    """
    if not compatible(from_unit, to_unit):
        return err(
            ErrorCode.EINVALID,
            f"incompatible dimensions: {from_unit.symbol} vs {to_unit.symbol}",
        )
    if not isinstance(delta, (int, float)) or isinstance(delta, bool):
        return err(ErrorCode.EINVALID, "delta must be a number")
    if to_unit.scale == 0:
        return err(ErrorCode.EINVALID, "target unit has zero scale")
    result = float(delta) * from_unit.scale / to_unit.scale
    if not math.isfinite(result):
        return err(ErrorCode.EOVERFLOW, "difference conversion result overflowed")
    return ok(result)


# ── Significant figures (string decomposition) ────────────────────────────────
_NUM_RE = re.compile(r"^([+-]?)(\d*)(?:\.(\d*))?(?:[eE]([+-]?\d+))?$")


def sigfigs(s: str) -> Result[int]:
    """Count significant figures in a WRITTEN numeric string.

    Trailing zeros are significant only with a decimal point / scientific
    notation; integer trailing zeros are ambiguous and treated as not
    significant. An all-zero mantissa reports 1 (a stated convention). The
    written precision is preserved — this never re-derives sigfigs from a float.
    """
    if not isinstance(s, str):
        return err(ErrorCode.EINVALID, "sigfigs expects a numeric string")
    m = _NUM_RE.match(s.strip())
    if not m:
        return err(ErrorCode.EINVALID, f"'{s}' is not a numeric string")
    _sign, int_part, frac_part, _exp = m.groups()
    digits = (int_part or "") + (frac_part or "")
    if not digits:
        return err(ErrorCode.EINVALID, f"'{s}' has no digits")
    if all(c == "0" for c in digits):
        return ok(1)
    if frac_part is not None:
        # Decimal present: leading zeros are placeholders, everything else counts.
        return ok(len(digits.lstrip("0")))
    # Integer: leading AND trailing zeros are placeholders (trailing ambiguous).
    stripped = digits.lstrip("0").rstrip("0")
    return ok(len(stripped) if stripped else 1)


def round_sigfigs(value: float, n: int) -> float:
    """Round a float to ``n`` significant figures (n >= 1)."""
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        raise ValueError("n must be a positive integer")
    if not math.isfinite(value):
        raise ValueError("value must be finite")
    if value == 0:
        return 0.0
    return float(format(value, f".{n}g"))


def format_sigfigs(value: float, n: int) -> str:
    """Render a float with exactly ``n`` significant figures (n >= 1)."""
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        raise ValueError("n must be a positive integer")
    if not math.isfinite(value):
        raise ValueError("value must be finite")
    return format(value, f".{n}g")


# ── Quantity = value + written precision + unit ───────────────────────────────
@dataclass(frozen=True)
class Quantity:
    value: float
    sigfigs: int | None
    unit: Unit | None
    raw: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "sigfigs": self.sigfigs,
            "unit": self.unit.to_dict() if self.unit else None,
            "raw": self.raw,
        }


_QUANTITY_RE = re.compile(r"^([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*(.*)$", re.DOTALL)


def parse_quantity(s: str) -> Result[Quantity]:
    """Split ``"1.2300 J/(mol·K)"`` into value + sigfigs + unit (Result).

    A leading number is required; the remainder (if any) is a unit expression.
    A bare number yields ``unit=None`` (dimensionless). Used by the data-quality
    ``unit`` expectation to validate a column of quantity strings.
    """
    if not isinstance(s, str) or not s.strip():
        return err(ErrorCode.EINVALID, "quantity must be a non-empty string")
    t = s.strip()
    m = _QUANTITY_RE.match(t)
    if not m:
        return err(ErrorCode.EINVALID, f"'{s}' is not a quantity (leading number required)")
    num_str, rest = m.groups()
    value = float(num_str)
    if not math.isfinite(value):
        return err(ErrorCode.EOVERFLOW, f"quantity value overflowed: '{num_str}'")
    sf = sigfigs(num_str)
    sf_val = sf.unwrap() if sf.is_ok else None
    rest = rest.strip()
    unit: Unit | None = None
    if rest:
        parsed = parse_unit(rest)
        if parsed.is_err:
            return parsed
        unit = parsed.unwrap()
    return ok(Quantity(value=value, sigfigs=sf_val, unit=unit, raw=t))
