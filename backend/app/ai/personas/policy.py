"""Normative persona tool-policy resolver (plan 87 §4.7 / ADR-0083).

The resolver is a deterministic filter. It never grants a tool: a persona, a
scope policy and the caller entitlement can only narrow the product registry.
The returned ``bound`` set is what the model binder receives **and** what the
executor re-checks; the ``dropped`` list carries one stable reason per tool so
the audit row and the editor can explain every exclusion.

Malformed metadata fails closed: every required boolean, enum and rule decision
is validated before resolution. A missing ``available``/``persona_selectable``/
``always_on`` value is a ``PolicyError``, never a default-open tool.
``always_on`` is restricted to read-only, internal, system infrastructure;
``ask_user`` is the only unconditional safety floor.

Formula (plan 87 §4.7)::

    candidates = registry.chat_tools(product) ∩ caller_entitlement
    for each candidate (ordered, deny wins; lock is a floor):
      1. any locked deny at any scope -> drop
      2. any deny at the deciding scope -> drop
      3. a locked allow is a floor (it can keep a default-disabled tool)
      4. deciding scope allowlist_mode=closed without an allow -> drop
      5. persona deny -> drop
      6. persona allow -> keep (subject to grants/risk)
      7. no persona rule: any persona allow -> drop (closed allowlist);
         else keep only when default_enabled (or the locked-allow floor)
    bound = kept ∪ always_on_infrastructure

``tool_search`` is always-on only when deferred tools exist. When they do not,
it is neither bound nor dropped; this is the one documented accounting
exception in ``check-personas-contract.py``.
"""

from __future__ import annotations

from typing import Any

SCOPE_RANK = {"system": 0, "tenant": 1, "user": 2}
SAFETY_INFRASTRUCTURE = frozenset({"ask_user"})
CATEGORIES = frozenset({"retrieval", "data", "action", "agentic", "external", "system"})
RISK_CLASSES = frozenset({"read-only", "state-changing", "destructive"})
DECISIONS = frozenset({"allow", "deny"})
MODES = frozenset({"inherit", "allow", "deny"})
ALLOWLIST_MODES = frozenset({"open", "closed"})

DROP_REASONS = frozenset(
    {
        "unavailable",
        "not_persona_selectable",
        "not_entitled",
        "grant_missing",
        "locked_deny",
        "scope_deny",
        "allowlist_closed",
        "persona_deny",
        "persona_allowlist_closed",
        "default_disabled",
        "infra_disabled",
    }
)


class PolicyError(ValueError):
    """The policy input is malformed or ambiguous."""


def _require_string(container: dict[str, Any], key: str, label: str) -> str:
    value = container.get(key)
    if not isinstance(value, str) or not value:
        raise PolicyError(f"{label} must have a non-empty string {key}")
    return value


def _require_bool(container: dict[str, Any], key: str, label: str) -> bool:
    value = container.get(key)
    if not isinstance(value, bool):
        raise PolicyError(f"{label} must have a boolean {key}")
    return value


def _require_enum(
    container: dict[str, Any], key: str, allowed: frozenset[str], label: str
) -> str:
    value = container.get(key)
    if not isinstance(value, str) or value not in allowed:
        raise PolicyError(f"{label} has invalid {key}: {value!r}")
    return value


def _optional_string_or_null(container: dict[str, Any], key: str, label: str) -> None:
    if key not in container:
        return
    value = container[key]
    if value is not None and not isinstance(value, str):
        raise PolicyError(f"{label} {key} must be a string or null")


def _index_unique(items: list[dict[str, Any]], key: str, label: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for item in items:
        value = str(item.get(key, ""))
        if not value:
            raise PolicyError(f"{label} is missing {key}")
        if value in out:
            raise PolicyError(f"duplicate {label} for {value!r}")
        out[value] = item
    return out


def _validate_registry_tool(tool: Any) -> None:
    if not isinstance(tool, dict):
        raise PolicyError("registry tool must be an object")
    _require_string(tool, "tool_key", "registry tool")
    _require_enum(tool, "category", CATEGORIES, "registry tool")
    risk = _require_enum(tool, "risk_class", RISK_CLASSES, "registry tool")
    internal = _require_bool(tool, "internal", "registry tool")
    selectable = _require_bool(tool, "persona_selectable", "registry tool")
    always_on = _require_bool(tool, "always_on", "registry tool")
    _require_bool(tool, "requires_deferred", "registry tool")
    _require_bool(tool, "default_enabled", "registry tool")
    _require_bool(tool, "available", "registry tool")
    if always_on:
        if risk != "read-only" or not internal or tool.get("category") != "system":
            raise PolicyError(
                f"always_on tool {tool['tool_key']!r} must be read-only internal system infrastructure"
            )
        if selectable:
            raise PolicyError(
                f"always_on tool {tool['tool_key']!r} must not be persona_selectable"
            )
    if tool["tool_key"] == "ask_user" and not always_on:
        raise PolicyError("ask_user must remain always_on")


def _validate_entitlement(entitlement: Any) -> list[str]:
    if not isinstance(entitlement, dict):
        raise PolicyError("entitlement must be an object")
    granted = entitlement.get("granted")
    if not isinstance(granted, list) or not all(
        isinstance(item, str) and item for item in granted
    ):
        raise PolicyError("entitlement.granted must be a list of non-empty strings")
    return list(granted)


def _validate_scope_policy(policy: Any) -> None:
    if not isinstance(policy, dict):
        raise PolicyError("scope policy must be an object")
    _require_enum(policy, "scope", frozenset(SCOPE_RANK), "scope policy")
    _require_enum(policy, "allowlist_mode", ALLOWLIST_MODES, "scope policy")
    rules = policy.get("rules")
    if not isinstance(rules, list):
        raise PolicyError("scope policy rules must be a list")
    for rule in rules:
        if not isinstance(rule, dict):
            raise PolicyError("scope rule must be an object")
        _require_string(rule, "tool_key", "scope rule")
        _require_enum(rule, "decision", DECISIONS, "scope rule")
        _require_bool(rule, "locked", "scope rule")
        _optional_string_or_null(rule, "config_profile_id", "scope rule")


def _validate_persona(persona: Any) -> list[dict[str, Any]]:
    if persona is None:
        return []
    if not isinstance(persona, dict):
        raise PolicyError("persona must be an object or null")
    rules = persona.get("tool_rules")
    if not isinstance(rules, list):
        raise PolicyError("persona.tool_rules must be a list")
    for rule in rules:
        if not isinstance(rule, dict):
            raise PolicyError("persona rule must be an object")
        _require_string(rule, "tool_key", "persona rule")
        _require_enum(rule, "mode", MODES, "persona rule")
        _optional_string_or_null(rule, "config_profile_id", "persona rule")
    return rules


def resolve(document: dict[str, Any]) -> dict[str, Any]:
    """Resolve one tool-policy input into ``bound``/``dropped``/``warnings``.

    The input shape is ``contracts/personas/tool-policy.schema.json``. The
    function is pure and deterministic; it does not read the clock or any
    process/environment state. Malformed metadata raises ``PolicyError``.
    """
    if not isinstance(document, dict):
        raise PolicyError("tool-policy document must be an object")
    if document.get("schema_version") != 1:
        raise PolicyError("tool-policy schema_version must be 1")
    if document.get("kind") != "tool-policy":
        raise PolicyError("tool-policy kind must be 'tool-policy'")

    registry_items = document.get("registry")
    if not isinstance(registry_items, list):
        raise PolicyError("registry must be a list")
    for tool in registry_items:
        _validate_registry_tool(tool)
    registry = _index_unique(registry_items, "tool_key", "registry tool")

    granted = set(_validate_entitlement(document.get("entitlement")))

    scope_items = document.get("scope_policies")
    if not isinstance(scope_items, list):
        raise PolicyError("scope_policies must be a list")
    for policy in scope_items:
        _validate_scope_policy(policy)
    ordered_policies = sorted(scope_items, key=lambda p: SCOPE_RANK[p["scope"]])
    seen_scopes: set[str] = set()
    for policy in ordered_policies:
        scope = policy["scope"]
        if scope in seen_scopes:
            raise PolicyError(f"duplicate scope policy for {scope!r}")
        seen_scopes.add(scope)
    deciding = ordered_policies[0] if ordered_policies else None
    rule_maps: dict[str, dict[str, dict[str, Any]]] = {}
    for policy in ordered_policies:
        rule_maps[policy["scope"]] = _index_unique(
            list(policy["rules"]), "tool_key", f"{policy['scope']} rule"
        )

    persona_rules = _index_unique(_validate_persona(document.get("persona")), "tool_key", "persona rule")
    persona_allows = any(
        rule.get("mode") == "allow"
        and tool_key in registry
        and not registry[tool_key].get("always_on")
        for tool_key, rule in persona_rules.items()
    )

    disabled_items = document.get("disabled_infrastructure")
    if not isinstance(disabled_items, list) or not all(
        isinstance(item, str) and item for item in disabled_items
    ):
        raise PolicyError("disabled_infrastructure must be a list of non-empty strings")
    disabled_infra = set(disabled_items)
    deferred = _require_bool(document, "deferred_tools", "tool-policy")

    warnings: set[str] = set()
    for policy in ordered_policies:
        for tool_key, rule in rule_maps[policy["scope"]].items():
            if tool_key not in registry:
                warnings.add(f"scope rule references unknown tool {tool_key!r}")
            elif (
                registry[tool_key].get("always_on")
                and tool_key not in SAFETY_INFRASTRUCTURE
                and rule.get("decision") == "deny"
            ):
                warnings.add(
                    f"scope rule for always-on tool {tool_key!r} is applied as an admin disable"
                )
    for tool_key in persona_rules:
        if tool_key not in registry:
            warnings.add(f"persona rule references unknown tool {tool_key!r}")
        elif registry[tool_key].get("always_on"):
            warnings.add(f"persona rule for always-on tool {tool_key!r} ignored")
    for tool_key in disabled_infra:
        if tool_key not in registry:
            warnings.add(f"disabled infrastructure references unknown tool {tool_key!r}")

    bound: set[str] = set()
    dropped: dict[str, str] = {}

    def drop(tool_key: str, reason: str) -> None:
        if reason not in DROP_REASONS:
            raise PolicyError(f"unknown drop reason {reason!r}")
        dropped[tool_key] = reason

    def scope_rules(tool_key: str) -> list[tuple[str, dict[str, Any]]]:
        found: list[tuple[str, dict[str, Any]]] = []
        for policy in ordered_policies:
            rule = rule_maps[policy["scope"]].get(tool_key)
            if rule is not None:
                found.append((policy["scope"], rule))
        return found

    # Always-on infrastructure first: it is a union after the intersection.
    for tool_key, tool in registry.items():
        if not tool.get("always_on"):
            continue
        if tool.get("requires_deferred") and not deferred:
            # Documented exception: deferred tool_search is not active.
            continue
        if not tool.get("available", True):
            drop(tool_key, "unavailable")
            continue
        rules = scope_rules(tool_key)
        denied = any(rule.get("decision") == "deny" for _, rule in rules)
        if tool_key in SAFETY_INFRASTRUCTURE:
            if tool_key in disabled_infra or denied:
                warnings.add(f"{tool_key} is always available and cannot be disabled")
            bound.add(tool_key)
            continue
        if tool_key in disabled_infra:
            drop(tool_key, "infra_disabled")
            continue
        if denied:
            drop(tool_key, "scope_deny")
            continue
        bound.add(tool_key)

    # Candidate tools: registry ∩ entitlement, then scope policy, then persona.
    for tool_key, tool in registry.items():
        if tool.get("always_on"):
            continue
        if not tool.get("available", True):
            drop(tool_key, "unavailable")
            continue
        if not tool.get("persona_selectable", True):
            drop(tool_key, "not_persona_selectable")
            continue

        risk = tool.get("risk_class")
        if risk == "state-changing" and tool_key not in granted:
            drop(tool_key, "grant_missing")
            continue
        if risk == "read-only" and tool_key not in granted:
            drop(tool_key, "not_entitled")
            continue
        # Destructive tools are candidates without a grant: the grant table is
        # not their mechanism; every call still confirms through HITL.

        rules = scope_rules(tool_key)
        if any(rule.get("decision") == "deny" and rule.get("locked") for _, rule in rules):
            drop(tool_key, "locked_deny")
            continue
        if any(rule.get("decision") == "deny" for _, rule in rules):
            drop(tool_key, "scope_deny")
            continue
        deciding_allow = False
        if deciding is not None:
            rule = rule_maps[deciding["scope"]].get(tool_key)
            deciding_allow = bool(rule and rule.get("decision") == "allow")
            if deciding.get("allowlist_mode") == "closed" and not deciding_allow:
                drop(tool_key, "allowlist_closed")
                continue
        locked_allow = any(
            rule.get("decision") == "allow" and rule.get("locked") for _, rule in rules
        )

        rule = persona_rules.get(tool_key)
        mode = rule.get("mode") if rule else "inherit"
        if mode == "deny":
            drop(tool_key, "persona_deny")
            continue
        if mode == "allow":
            bound.add(tool_key)
            continue
        if persona_allows:
            drop(tool_key, "persona_allowlist_closed")
            continue
        if locked_allow or tool.get("default_enabled"):
            bound.add(tool_key)
        else:
            drop(tool_key, "default_disabled")

    return {
        "bound": sorted(bound),
        "dropped": [
            {"tool_key": key, "reason": reason}
            for key, reason in sorted(dropped.items())
        ],
        "warnings": sorted(warnings),
    }
