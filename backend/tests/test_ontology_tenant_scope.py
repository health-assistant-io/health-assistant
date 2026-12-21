"""BUG-003 regression: the ontology Pass-2 slug dedupe is tenant-scoped.

Pre-fix contract: ``process_unknown_biomarkers`` checked
``BiomarkerDefinition.slug == proposed_slug`` with no tenant filter, so a
foreign tenant's row with the same slug suppressed the current tenant's new
definition.

Post-fix contract pinned here: the check only considers the current tenant's
rows plus global (NULL-tenant) rows — a foreign slug no longer suppresses a
tenant definition, while a global row still dedupes as intended.
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.ai.pipeline.ontology import process_unknown_biomarkers
from app.core.database import AsyncSessionLocal
from app.models.biomarker_model import BiomarkerDefinition
from app.models.enums import CatalogScope, CodingSystem
from app.models.tenant_model import TenantModel


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


class _FakeNlpExtractor:
    """The slice of the NLP extractor the Pass-2 biomarker handler consumes."""

    def __init__(self, slug: str, *, proposed_code: str | None = None, is_telemetry: bool = False):
        self.slug = slug
        self.proposed_code = proposed_code
        self.is_telemetry = is_telemetry

    async def parse_document_pass_2_biomarkers(self, unknown_bios):
        return SimpleNamespace(
            definitions=[
                SimpleNamespace(
                    raw_name_match="Shared Slug",
                    proposed_slug=self.slug,
                    name="Shared Slug Marker",
                    proposed_coding_system="custom",
                    proposed_code=self.proposed_code,
                    category="",
                    suggested_aliases=[],
                    reference_range_min=None,
                    reference_range_max=None,
                    preferred_unit_symbol=None,
                    info=None,
                    is_telemetry=self.is_telemetry,
                )
            ]
        )


async def _tenant(db, name: str) -> TenantModel:
    tenant = TenantModel(id=uuid.uuid4(), name=name, slug=_unique(name.lower()))
    db.add(tenant)
    await db.flush()
    return tenant


@pytest.mark.asyncio
async def test_foreign_slug_does_not_suppress_current_tenant_definition():
    async with AsyncSessionLocal() as db:
        tenant_a = await _tenant(db, "OntoA")
        tenant_b = await _tenant(db, "OntoB")
        shared_slug = _unique("shared-marker")
        db.add(
            BiomarkerDefinition(
                slug=shared_slug,
                name="Foreign Marker",
                aliases=[],
                coding_system=CodingSystem.LOINC,
                scope=CatalogScope.TENANT,
                tenant_id=tenant_b.id,
            )
        )
        await db.commit()

        slug_map: dict = {}
        await process_unknown_biomarkers(
            db, [{"text": "Shared Slug"}], _FakeNlpExtractor(shared_slug), tenant_a.id, slug_map
        )
        await db.commit()

        rows = (
            (
                await db.execute(
                    select(BiomarkerDefinition).where(
                        BiomarkerDefinition.slug == shared_slug,
                        BiomarkerDefinition.tenant_id == tenant_a.id,
                    )
                )
            )
            .scalars()
            .all()
        )

    assert len(rows) == 1, (
        "a foreign tenant's slug suppressed the current tenant's new definition (BUG-003)"
    )
    assert rows[0].tenant_id == tenant_a.id
    assert rows[0].scope == CatalogScope.TENANT


@pytest.mark.asyncio
async def test_global_slug_still_dedupes():
    """The tenant filter must not stop dedupe against the global catalog."""
    async with AsyncSessionLocal() as db:
        tenant_a = await _tenant(db, "OntoGlobal")
        shared_slug = _unique("global-marker")
        db.add(
            BiomarkerDefinition(
                slug=shared_slug,
                name="Global Marker",
                aliases=[],
                coding_system=CodingSystem.LOINC,
                scope=CatalogScope.SYSTEM,
                tenant_id=None,
            )
        )
        await db.commit()

        slug_map: dict = {}
        await process_unknown_biomarkers(
            db, [{"text": "Shared Slug"}], _FakeNlpExtractor(shared_slug), tenant_a.id, slug_map
        )
        await db.commit()

        rows = (
            (
                await db.execute(
                    select(BiomarkerDefinition).where(
                        BiomarkerDefinition.slug == shared_slug,
                        BiomarkerDefinition.tenant_id == tenant_a.id,
                    )
                )
            )
            .scalars()
            .all()
        )

    assert rows == [], "a global row with the slug should still suppress a tenant duplicate"


@pytest.mark.asyncio
async def test_ontology_auto_create_refuses_cgm_family_telemetry():
    from app.catalogs.policy import CatalogPolicyError

    async with AsyncSessionLocal() as db:
        tenant = await _tenant(db, "OntoCGM")
        await db.commit()
        slug = _unique("cgm-bio")
        extractor = _FakeNlpExtractor(slug, proposed_code="2339-0", is_telemetry=True)
        with pytest.raises(CatalogPolicyError) as excinfo:
            await process_unknown_biomarkers(
                db, [{"text": "Blood Glucose"}], extractor, tenant.id, {}
            )
        assert excinfo.value.code == "cgm_telemetry_not_supported"
        await db.rollback()

    async with AsyncSessionLocal() as db:
        rows = (
            (await db.execute(select(BiomarkerDefinition).where(BiomarkerDefinition.slug == slug)))
            .scalars()
            .all()
        )
    assert rows == []


@pytest.mark.asyncio
async def test_ontology_auto_create_non_cgm_telemetry_still_allowed():
    async with AsyncSessionLocal() as db:
        tenant = await _tenant(db, "OntoTelemetry")
        slug = _unique("hr-bio")
        extractor = _FakeNlpExtractor(slug, is_telemetry=True)
        await process_unknown_biomarkers(db, [{"text": "Heart Rate"}], extractor, tenant.id, {})
        await db.commit()
        row = (
            await db.execute(select(BiomarkerDefinition).where(BiomarkerDefinition.slug == slug))
        ).scalar_one()
    assert row.is_telemetry is True
    assert row.tenant_id == tenant.id
