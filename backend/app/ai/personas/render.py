"""Restricted ``{{variable}}`` template renderer for Python products.

The user/tenant dialect is deliberately not a template language. A template may
contain literal text and dot-path variable substitutions only::

    Hello {{user.first_name}}, today is {{today}}.

There are no expressions, arithmetic, filters, loops, conditionals, includes,
imports, macros or attribute/method traversal. A template cannot execute code.

Production API
--------------
``render_persona(version, context, code_allowlist)`` is the only product entry
point. It derives the allowed set itself::

    allowed = set(version["variables_schema"]) & set(code_allowlist)

so product code never supplies a free allowlist. Required variables that have
no value raise ``missing_value``; the caller uses the typed outcome to fall back
to the same persona's last-good version.

The ``jinja_sandboxed`` engine is **not selectable**. Engineer seed packs are
rendered by ``render_engineer_seed(template, context, allowed)`` only; that
function is never reachable from a pack or request. It uses
``ImmutableSandboxedEnvironment`` + ``StrictUndefined``, no loaders, curated
filters and a running output cap.

Caps (plan 87 §4.6): 8 KiB template, 16 KiB rendered, 100 substitutions.
Rendered output is bounded *while* it is built, not after allocating the full
string. A rendered value is truncated at a UTF-8 boundary.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from typing import Any

# Explicit whitespace class: ``\s`` includes U+001C–U+001F, U+0085, U+00A0 and
# U+FEFF; those are ordinary characters in the dialect and must not be trimmed.
WS = " \t\n\r\f\v"
TOKEN_RE = re.compile(
    r"\{\{[" + WS + r"]*([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)[" + WS + r"]*\}\}"
)
# A lone `}}` is ordinary text (JSON examples in prompts use it); only an
# opening template delimiter starts syntax the restricted dialect refuses.
UNSUPPORTED_MARKERS = ("{{", "{%", "{#")

MAX_TEMPLATE_BYTES = 8 * 1024
MAX_RENDERED_BYTES = 16 * 1024
MAX_SUBSTITUTIONS = 100
MAX_SEED_STATEMENTS = 100

# Sentinel: distinguishes "path absent" from an explicit null/None value.
_MISSING = object()

JINJA_FILTER_ALLOWLIST = {
    "capitalize",
    "default",
    "join",
    "length",
    "lower",
    "replace",
    "title",
    "trim",
    "upper",
}


class TemplateError(ValueError):
    """A template or render request is outside the contract."""

    def __init__(self, code: str, message: str, token: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.token = token

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.token is not None:
            payload["token"] = self.token
        return payload


def _check_encoding(value: str) -> None:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise TemplateError(
            "invalid_encoding", "template or value contains an unpaired surrogate"
        ) from exc


def _encode_size(value: str) -> int:
    _check_encoding(value)
    return len(value.encode("utf-8"))


def _reject_unparsed(template: str, spans: list[tuple[int, int]]) -> None:
    last = 0
    for start, end in spans:
        fragment = template[last:start]
        if any(marker in fragment for marker in UNSUPPORTED_MARKERS):
            raise TemplateError(
                "unsupported_syntax",
                "template contains syntax outside the restricted {{variable}} dialect",
            )
        last = end
    tail = template[last:]
    if any(marker in tail for marker in UNSUPPORTED_MARKERS):
        raise TemplateError(
            "unsupported_syntax",
            "template contains syntax outside the restricted {{variable}} dialect",
        )


def validate_template(template: str, allowed: Iterable[str]) -> None:
    """Raise ``TemplateError`` unless the template is plain allowed tokens."""
    if not isinstance(template, str):
        raise TemplateError("invalid_template", "template must be a string")
    if _encode_size(template) > MAX_TEMPLATE_BYTES:
        raise TemplateError(
            "template_too_large",
            f"template exceeds the {MAX_TEMPLATE_BYTES}-byte size limit",
        )
    allowed_set = set(allowed)
    matches = list(TOKEN_RE.finditer(template))
    if len(matches) > MAX_SUBSTITUTIONS:
        raise TemplateError(
            "too_many_substitutions",
            f"template exceeds the {MAX_SUBSTITUTIONS}-substitution limit",
        )
    for match in matches:
        name = match.group(1)
        if name not in allowed_set:
            raise TemplateError(
                "unknown_variable", f"unknown template variable '{name}'", token=name
            )
    _reject_unparsed(template, [match.span() for match in matches])


def _lookup(context: Mapping[str, Any], name: str) -> Any:
    node: Any = context
    for part in name.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return _MISSING
        node = node[part]
    return node


def _format_exponential(value: float) -> str:
    mantissa, exponent = format(value, ".15e").split("e")
    mantissa = mantissa.rstrip("0").rstrip(".")
    exp = int(exponent)
    sign = "+" if exp >= 0 else "-"
    return f"{mantissa}e{sign}{abs(exp)}"


def _format_decimal(value: float) -> str:
    text = format(value, ".17f").rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _format_number(value: int | float) -> str:
    """One canonical formatter shared with render.ts/render.mjs.

    It mirrors ECMAScript ``Number#toString`` for the scalar cases the context
    allowlist can produce: NaN/±Infinity, -0, integer-valued numbers below
    1e21, decimal notation for 1e-6 ≤ |x| < 1e21 and normalized exponential
    notation outside that range.
    """
    if isinstance(value, bool):
        raise TypeError("bool is formatted before _format_number")
    if isinstance(value, int):
        return str(value)
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    if value == 0:
        return "0"
    if value.is_integer():
        if abs(value) < 1e21:
            return str(int(value))
        return _format_exponential(value)
    if abs(value) < 1e-6 or abs(value) >= 1e21:
        return _format_exponential(value)
    text = repr(value)
    if "e" in text or "E" in text:
        return _format_decimal(value)
    return text


def _stringify(value: Any, *, token: str) -> str:
    if value is _MISSING or value is None:
        return ""
    if isinstance(value, str):
        _check_encoding(value)
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return _format_number(value)
    raise TemplateError(
        "unsupported_value_type",
        f"template variable '{token}' has a non-scalar value",
        token=token,
    )


def _append_budget(parts: list[str], text: str, total: int) -> tuple[int, bool]:
    """Append ``text`` until the running byte cap is reached."""
    if total >= MAX_RENDERED_BYTES:
        return total, True
    _check_encoding(text)
    data = text.encode("utf-8")
    remaining = MAX_RENDERED_BYTES - total
    if len(data) >= remaining:
        parts.append(data[:remaining].decode("utf-8", errors="ignore"))
        return MAX_RENDERED_BYTES, True
    parts.append(text)
    return total + len(data), False


def _render_with_allowed(
    template: str,
    context: Mapping[str, Any] | None,
    allowed: Iterable[str],
    required: Iterable[str] = (),
) -> str:
    """Low-level corpus/test renderer. Product code uses ``render_persona``."""
    allowed_set = set(allowed)
    validate_template(template, allowed_set)
    values = context or {}
    for token in sorted(set(required) & allowed_set):
        value = _lookup(values, token)
        if value is _MISSING or value is None:
            raise TemplateError(
                "missing_value",
                f"required template variable '{token}' has no value",
                token=token,
            )
    parts: list[str] = []
    total = 0
    last = 0
    for match in TOKEN_RE.finditer(template):
        total, done = _append_budget(parts, template[last : match.start()], total)
        if done:
            return "".join(parts)
        token = match.group(1)
        total, done = _append_budget(parts, _stringify(_lookup(values, token), token=token), total)
        if done:
            return "".join(parts)
        last = match.end()
    _append_budget(parts, template[last:], total)
    return "".join(parts)


def render_persona(
    version: Mapping[str, Any],
    context: Mapping[str, Any] | None,
    code_allowlist: Iterable[str],
) -> str:
    """Render a persona version using only its projected, code-owned context.

    ``allowed = set(version.variables_schema) & set(code_allowlist)``. A pack
    that names ``env.SECRET`` outside the code allowlist has that key ignored,
    and a template token for it fails as ``unknown_variable``.
    """
    if not isinstance(version, Mapping):
        raise TemplateError("invalid_persona", "persona version must be an object")
    template = version.get("prompt_template")
    variables = version.get("variables_schema") or {}
    if not isinstance(variables, Mapping):
        raise TemplateError("invalid_persona", "variables_schema must be an object")
    allowed = set(variables) & set(code_allowlist)
    required = {
        key
        for key, spec in variables.items()
        if key in allowed
        and isinstance(spec, Mapping)
        and spec.get("required") is True
    }
    return _render_with_allowed(template, context, allowed, required)


def render_persona_safe(
    version: Mapping[str, Any],
    context: Mapping[str, Any] | None,
    code_allowlist: Iterable[str],
) -> dict[str, Any]:
    """Render a persona and return a typed outcome instead of raising."""
    try:
        return {"ok": True, "output": render_persona(version, context, code_allowlist)}
    except TemplateError as exc:
        return {"ok": False, "output": None, "error": exc.as_dict()}


def render_persona_with_fallback(
    version: Mapping[str, Any],
    context: Mapping[str, Any] | None,
    code_allowlist: Iterable[str],
    fallback_version: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Render ``version``; on a typed error render the last-good version.

    An empty prompt is never returned: if both fail the typed error survives.
    """
    first = render_persona_safe(version, context, code_allowlist)
    if first["ok"]:
        return first
    if fallback_version is None:
        return first
    second = render_persona_safe(fallback_version, context, code_allowlist)
    second["used_fallback"] = True
    second["primary_error"] = first["error"]
    return second


def _project_context(
    context: Mapping[str, Any] | None, allowed: Iterable[str]
) -> dict[str, Any]:
    """Build a nested context containing only exact allowlisted paths."""
    source = context or {}
    projected: dict[str, Any] = {}
    for path in sorted(allowed):
        value = _lookup(source, path)
        node = projected
        parts = path.split(".")
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        node[parts[-1]] = None if value is _MISSING else value
    return projected


def render_engineer_seed(
    template: str,
    context: Mapping[str, Any] | None,
    allowed: Iterable[str],
) -> str:
    """Seed-only sandboxed render. Never reachable from a pack or request.

    Uses ``ImmutableSandboxedEnvironment`` + ``StrictUndefined``, no loaders,
    a curated filter allowlist and a running output cap. Statement markers
    (``{{`` and ``{%``) are capped like substitutions.
    """
    try:
        from jinja2 import StrictUndefined
        from jinja2.sandbox import ImmutableSandboxedEnvironment
    except ImportError as exc:  # pragma: no cover - exercised only without jinja2
        raise TemplateError(
            "engine_unavailable",
            "engineer seed rendering requires jinja2, which is not installed",
        ) from exc

    if not isinstance(template, str):
        raise TemplateError("invalid_template", "template must be a string")
    if _encode_size(template) > MAX_TEMPLATE_BYTES:
        raise TemplateError(
            "template_too_large",
            f"template exceeds the {MAX_TEMPLATE_BYTES}-byte size limit",
        )
    statements = template.count("{{") + template.count("{%")
    if statements > MAX_SEED_STATEMENTS:
        raise TemplateError(
            "too_many_substitutions",
            f"template exceeds the {MAX_SEED_STATEMENTS}-statement limit",
        )

    allowed_set = set(allowed)
    environment = ImmutableSandboxedEnvironment(
        undefined=StrictUndefined,
        autoescape=False,
        loader=None,
        keep_trailing_newline=True,
    )
    environment.globals.clear()
    environment.filters = {
        name: environment.filters[name]
        for name in JINJA_FILTER_ALLOWLIST
        if name in environment.filters
    }
    try:
        compiled = environment.from_string(template)
        generator = compiled.generate(_project_context(context, allowed_set))
        parts: list[str] = []
        total = 0
        for chunk in generator:
            if not isinstance(chunk, str):
                chunk = str(chunk)
            total, done = _append_budget(parts, chunk, total)
            if done:
                break
        return "".join(parts)
    except TemplateError:
        raise
    except Exception as exc:  # noqa: BLE001 - sandbox/undefined errors are typed
        raise TemplateError("render_failed", str(exc)) from exc
