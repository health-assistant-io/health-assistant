"""Code-owned health tool catalog and the persona tool-policy bridge (plan 87c §4.6).

The catalog is the app-side half of the family contract: it names every chat
tool health can bind, with the metadata the vendored resolver validates
(``category``, ``risk_class``, ``internal``, ``persona_selectable``,
``always_on``, ``default_enabled`` …) plus a UI-only ``phi`` flag that is never
sent to the resolver. Integration tools are deliberately **not** in the
catalog: their provider-defined names are not stable enough for a saved
persona rule, so they are inherited when the integration is active and are
unioned after resolution (H5).

The effective set is always ``candidate tools ∩ scope policy ∩ persona rules ∩
always-on`` — a persona can only narrow what the caller already has.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.personas import policy
from app.models.tool_policy_model import AIToolPolicy, AIToolPolicySet

#: Internal policy identifier for the always-on safety floor.
ASK_USER = "ask_user"

#: The one tool health must never hide.
ALWAYS_ON = frozenset({ASK_USER})

#: Tools the family contract defines for products that have a skill loader or
#: deferred-tool search. Health has neither; a persona rule for them is merely
#: an unknown-tool warning, never a bound tool.
UNSUPPORTED_ALWAYS_ON = frozenset({"load_skill", "tool_search"})

#: Provider-defined integration tools are inherited, not persona-selectable.
INTEGRATION_PREFIX = "integration:"


@dataclass(frozen=True)
class ToolDescriptor:
    tool_key: str
    category: str
    risk_class: str
    internal: bool = False
    persona_selectable: bool = True
    always_on: bool = False
    default_enabled: bool = True
    requires_deferred: bool = False
    available: bool = True
    source: str = "builtin"
    phi: bool = False

    def as_policy_dict(self) -> dict[str, Any]:
        return {
            "tool_key": self.tool_key,
            "category": self.category,
            "risk_class": self.risk_class,
            "internal": self.internal,
            "persona_selectable": self.persona_selectable,
            "always_on": self.always_on,
            "requires_deferred": self.requires_deferred,
            "default_enabled": self.default_enabled,
            "available": self.available,
        }


def _read(tool_key: str, *, category: str = "data", phi: bool = True) -> ToolDescriptor:
    return ToolDescriptor(tool_key=tool_key, category=category, risk_class="read-only", phi=phi)


def _retrieval(tool_key: str, *, phi: bool = False) -> ToolDescriptor:
    return ToolDescriptor(tool_key=tool_key, category="retrieval", risk_class="read-only", phi=phi)


def _action(tool_key: str) -> ToolDescriptor:
    # propose_* never writes directly: it emits a HITL card whose explicit
    # confirmation is the grant. It stays state-changing for the risk badge.
    return ToolDescriptor(
        tool_key=tool_key, category="action", risk_class="state-changing", phi=True
    )


_PROPOSE_TOOLS = (
    "propose_anatomy_graph_generation",
    "propose_create_clinical_event",
    "propose_define_allergy",
    "propose_define_biomarker",
    "propose_define_medication",
    "propose_prescribe_medication",
    "propose_record_allergy",
    "propose_record_biomarker_result",
)

_BUILTIN_TOOLS: tuple[ToolDescriptor, ...] = (
    ToolDescriptor(
        tool_key=ASK_USER,
        category="system",
        risk_class="read-only",
        internal=True,
        persona_selectable=False,
        always_on=True,
        phi=False,
    ),
    _read("get_patient_summary"),
    _read("get_patient_alerts"),
    _read("get_recent_biomarkers"),
    _read("get_biomarker_history"),
    _read("search_available_biomarkers", category="retrieval"),
    _read("get_aggregated_biomarker_trends"),
    _read("get_biomarker_details", category="retrieval"),
    _read("get_current_medications"),
    _read("get_patient_medication_history"),
    _read("get_medication_catalog_details", category="retrieval"),
    _read("search_medications", category="retrieval"),
    _read("get_current_allergies"),
    _read("get_patient_allergy_history"),
    _read("get_allergy_catalog_details", category="retrieval"),
    _read("search_allergens", category="retrieval"),
    _read("get_recent_examinations"),
    _read("get_examination_details"),
    _read("get_clinical_events"),
    _read("get_clinical_event_details"),
    _read("get_patient_documents"),
    _read("get_document_content"),
    _retrieval("search_catalogs"),
    _retrieval("explore_catalog_relations"),
    _retrieval("discover_missing_related"),
    _retrieval("search_concepts"),
    _retrieval("get_concept_neighborhood"),
    _retrieval("get_entity_concepts"),
    _retrieval("get_link_schema"),
    ToolDescriptor(
        tool_key="get_system_time",
        category="system",
        risk_class="read-only",
        internal=True,
        phi=False,
    ),
    *(_action(key) for key in _PROPOSE_TOOLS),
)

TOOL_CATALOG: dict[str, ToolDescriptor] = {tool.tool_key: tool for tool in _BUILTIN_TOOLS}

#: Every default-enabled key in the catalog; a persona with no rules resolves
#: to exactly this set, which is what health binds today.
DEFAULT_CHAT_TOOL_KEYS: tuple[str, ...] = tuple(
    sorted(key for key, tool in TOOL_CATALOG.items() if tool.default_enabled)
)


def integration_descriptor(tool_key: str) -> ToolDescriptor:
    """Metadata for a provider-defined integration tool (never selectable)."""
    return ToolDescriptor(
        tool_key=tool_key,
        category="external",
        risk_class="read-only",
        internal=False,
        persona_selectable=False,
        always_on=False,
        default_enabled=True,
        source="integration",
        phi=False,
    )


def registry_items(tool_names: Iterable[str]) -> list[dict[str, Any]]:
    """Registry projection for the tools actually assembled for this turn.

    Only real bound candidates enter the resolver. A name outside the catalog
    is an active integration tool and is inherited after resolution.
    """
    items: list[dict[str, Any]] = []
    for name in sorted(set(tool_names)):
        descriptor = TOOL_CATALOG.get(name) or integration_descriptor(name)
        items.append(descriptor.as_policy_dict())
    return items


async def _scope_policy_rows(
    db: AsyncSession, tenant_id: Any
) -> list[dict[str, Any]]:
    """Load the system/tenant tool ceilings in resolver input shape.

    Only sets that exist produce a policy object; the resolver's deciding-scope
    rules (locked deny absolute, closed allowlist) are then applied verbatim.
    """
    result = await db.execute(
        select(AIToolPolicySet).where(
            (AIToolPolicySet.scope == "system")
            | ((AIToolPolicySet.scope == "tenant") & (AIToolPolicySet.tenant_id == tenant_id))
        )
    )
    policies: list[dict[str, Any]] = []
    for policy_set in result.scalars().all():
        rules_result = await db.execute(
            select(AIToolPolicy).where(AIToolPolicy.policy_set_id == policy_set.id)
        )
        rules = [
            {
                "tool_key": rule.tool_key,
                "decision": rule.decision,
                "locked": bool(rule.locked),
                "config_profile_id": (
                    str(rule.config_profile_id) if rule.config_profile_id else None
                ),
            }
            for rule in rules_result.scalars().all()
        ]
        policies.append(
            {
                "scope": policy_set.scope,
                "allowlist_mode": policy_set.allowlist_mode,
                "rules": rules,
            }
        )
    return policies


def policy_document(
    *,
    tool_names: Iterable[str],
    persona_rules: Iterable[Mapping[str, Any]] | None,
    scope_policies: Iterable[Mapping[str, Any]] = (),
    granted: Iterable[str] | None = None,
    disabled_infrastructure: Iterable[str] = (),
) -> dict[str, Any]:
    names = sorted(set(tool_names))
    if granted is None:
        # Health's current read tools are available whenever assembled; every
        # propose_* is card-only and its explicit confirmation is the grant.
        granted = [name for name in names if name != ASK_USER]
    rules = [
        {
            "tool_key": str(rule["tool_key"]),
            "mode": str(rule.get("mode", "inherit")),
            "config_profile_id": rule.get("config_profile_id"),
        }
        for rule in (persona_rules or [])
    ]
    return {
        "schema_version": 1,
        "kind": "tool-policy",
        "registry": registry_items(names),
        "entitlement": {"granted": sorted(set(granted))},
        "scope_policies": list(scope_policies),
        "persona": {"tool_rules": rules} if rules else None,
        "disabled_infrastructure": sorted(set(disabled_infrastructure)),
        "deferred_tools": False,
    }


def policy_hash(document: Mapping[str, Any], bound: Iterable[str]) -> str:
    """Stable digest of the resolved policy input plus the bound set."""
    payload = {
        "document": document,
        "bound": sorted(set(bound)),
        "resolver": "policy.py/v1",
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


async def resolve_bound_tools(
    db: AsyncSession,
    *,
    tenant_id: Any,
    tool_names: Iterable[str],
    persona_rules: Iterable[Mapping[str, Any]] | None = None,
    granted: Iterable[str] | None = None,
    scope_policies: Iterable[Mapping[str, Any]] | None = None,
    disabled_infrastructure: Iterable[str] = (),
) -> dict[str, Any]:
    """Resolve the effective tool set for one turn.

    Returns ``{"bound", "dropped", "warnings", "tool_policy_hash"}``. The
    ``bound`` list is what the model binder receives **and** what ``tool_exec``
    re-checks. Active integration tools (not persona-selectable) are inherited
    after the resolver unless a locked scope deny names them.
    """
    names = sorted(set(tool_names))
    if scope_policies is None:
        scope_policies = await _scope_policy_rows(db, tenant_id)
    document = policy_document(
        tool_names=names,
        persona_rules=persona_rules,
        scope_policies=scope_policies,
        granted=granted,
        disabled_infrastructure=disabled_infrastructure,
    )
    try:
        resolved = policy.resolve(document)
    except policy.PolicyError as exc:
        # Malformed stored metadata fails closed: bind only the safety floor.
        resolved = {
            "bound": sorted(name for name in names if name in ALWAYS_ON),
            "dropped": [
                {"tool_key": name, "reason": "unavailable"}
                for name in names
                if name not in ALWAYS_ON
            ],
            "warnings": [f"policy_error:{type(exc).__name__}"],
        }

    locked_denies = {
        str(rule["tool_key"])
        for scope in scope_policies
        for rule in scope.get("rules", [])
        if rule.get("decision") == "deny" and rule.get("locked")
    }
    inherited_integrations = [
        name
        for name in names
        if name not in TOOL_CATALOG
        and name not in UNSUPPORTED_ALWAYS_ON
        and name not in locked_denies
    ]
    bound = sorted(set(resolved["bound"]) | set(inherited_integrations))
    return {
        "bound": bound,
        "dropped": resolved["dropped"],
        "warnings": resolved["warnings"],
        "tool_policy_hash": policy_hash(document, bound),
    }


__all__ = [
    "ALWAYS_ON",
    "ASK_USER",
    "DEFAULT_CHAT_TOOL_KEYS",
    "TOOL_CATALOG",
    "ToolDescriptor",
    "integration_descriptor",
    "policy_document",
    "policy_hash",
    "registry_items",
    "resolve_bound_tools",
]
