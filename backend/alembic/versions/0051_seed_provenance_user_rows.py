"""Reach for pack-less ``seed_item_provenance`` rows (the user_modified freeze).

``0016_rls`` anchored ``seed_item_provenance`` to its source version
(``EXISTS seed_source_versions``), but :func:`mark_user_modified` creates the
row for a hand-made catalog item with ``source_version_id`` NULL (ADR 0056 D3),
which that anchor can never satisfy. Under the runtime role every human
catalog create therefore failed after its audit commit had already persisted
the item: the API answered 500 for a row that was saved.

A pack-less row now follows its catalog item instead:

* read — the item is visible to the caller (the item table's own read policy);
* write — the item is the caller's tenant's, or the system actor writes. A
  tenant can never freeze a shared system row for everyone. ``units`` and
  ``biomarker_states`` carry no tenant, so their freeze is the system actor's.

Pack-anchored rows keep the 0016 rule unchanged. Downgrade restores it.

Revision ID: 0051_seed_provenance_user_rows
Revises: 0050_persona_media_assets
Create Date: 2026-12-15
"""

from __future__ import annotations

from alembic import op

revision = "0051_seed_provenance_user_rows"
down_revision = "0050_persona_media_assets"
branch_labels = None
depends_on = None

TABLE = "seed_item_provenance"
POLICY = "rls_tenant_parent"
POLICIES = (
    "rls_seed_item_provenance_select",
    "rls_seed_item_provenance_insert",
    "rls_seed_item_provenance_update",
    "rls_seed_item_provenance_delete",
)

_TENANT_CTX = "(SELECT NULLIF(current_setting('app.tenant_id', true), ''))::uuid"
_SYSTEM_CTX = "COALESCE((SELECT NULLIF(current_setting('app.system', true), ''))::boolean, false)"

TENANT_ENTITY_TABLES = {
    "concept": "concepts",
    "concept-edge": "concept_edges",
    "medication": "medication_catalog",
    "vaccine": "vaccine_catalog",
    "allergy": "allergy_catalog",
    "clinical-event-type": "clinical_event_types",
    "anatomy": "anatomy_structures",
    "biomarker": "biomarker_definitions",
}
GLOBAL_ENTITY_TABLES = {
    "unit": "units",
    "biomarker-state": "biomarker_states",
}

PACK_ANCHOR = (
    f"EXISTS (SELECT 1 FROM seed_source_versions p WHERE p.id = {TABLE}.source_version_id)"
)


def _entity(table: str, extra: str = "") -> str:
    return f"EXISTS (SELECT 1 FROM {table} e WHERE e.id = {TABLE}.entity_id{extra})"


def _user_row(branches: dict[str, str]) -> str:
    cases = " ".join(f"WHEN '{label}' THEN {expr}" for label, expr in branches.items())
    return (
        f"({TABLE}.source_version_id IS NULL AND CASE {TABLE}.entity_type {cases} ELSE false END)"
    )


READ = _user_row(
    {label: _entity(t) for label, t in {**TENANT_ENTITY_TABLES, **GLOBAL_ENTITY_TABLES}.items()}
)
WRITE = _user_row(
    {
        **{
            label: _entity(t, f" AND (e.tenant_id = {_TENANT_CTX} OR {_SYSTEM_CTX})")
            for label, t in TENANT_ENTITY_TABLES.items()
        },
        **{label: f"{_SYSTEM_CTX} AND {_entity(t)}" for label, t in GLOBAL_ENTITY_TABLES.items()},
    }
)


def _drop_policies() -> None:
    for name in (POLICY, *POLICIES):
        op.execute(f"DROP POLICY IF EXISTS {name} ON {TABLE}")


def upgrade() -> None:
    _drop_policies()
    op.execute(f"CREATE POLICY {POLICIES[0]} ON {TABLE} FOR SELECT USING ({PACK_ANCHOR} OR {READ})")
    op.execute(
        f"CREATE POLICY {POLICIES[1]} ON {TABLE} FOR INSERT WITH CHECK ({PACK_ANCHOR} OR {WRITE})"
    )
    op.execute(
        f"CREATE POLICY {POLICIES[2]} ON {TABLE} FOR UPDATE "
        f"USING ({PACK_ANCHOR} OR {WRITE}) WITH CHECK ({PACK_ANCHOR} OR {WRITE})"
    )
    op.execute(
        f"CREATE POLICY {POLICIES[3]} ON {TABLE} FOR DELETE USING ({PACK_ANCHOR} OR {WRITE})"
    )


def downgrade() -> None:
    _drop_policies()
    op.execute(
        f"CREATE POLICY {POLICY} ON {TABLE} USING ({PACK_ANCHOR}) WITH CHECK ({PACK_ANCHOR})"
    )
