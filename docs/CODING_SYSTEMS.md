# Coding Systems

> The app-owned registry that defines every clinical code system Health
> Assistant stores, validates, publishes over FHIR and renders in the UI.

Coding systems used to be uneven: a few columns carried a `loinc` / `snomed` /
`custom` enum, `concepts.coding_system` was already a free string, the FHIR
facade hardcoded the ICD-10 URI, and the badge had its own closed label union.
The registry replaces those scattered definitions with **one row per system**.
A new system needs a row and its licence notice, not an enum migration.

## The registry

The rows live in `backend/app/core/coding_systems.py` — a **stdlib-only**
module (no ORM) so the pack-contract validator can import it under a plain
interpreter. Each row has:

| Field | Meaning |
|---|---|
| `id` | Immutable lowercase identifier stored in `coding_system` / `standard_system` columns |
| `label` | Display name (`LOINC`, `SNOMED CT`, `ICD-10-CM`, …) |
| `uri` | The exact FHIR `system` URI (`http://loinc.org`, `http://snomed.info/sct`, …) |
| `lookup_url` | Optional public resolver template; `{code}` is replaced with the code |
| `colour` | Hex colour used by the code badge |
| `kind` | `identity` (a primary identity namespace), `classification` (a classification) or `mapping` (an external cross-reference) |
| `licence` | Short licence identifier for the system |
| `notice_ref` | Pointer into the pack/repository `NOTICE` (absent for app-owned systems) |
| `fhir_published` | Whether the FHIR facade publishes this system as a vocabulary |

Ids are never renamed: a stored `coding_system` value is the id. `uri` is the
FHIR `system`; the same row resolves both directions.

The three formerly-enumerated columns — `anatomy_structures.standard_system`,
`biomarker_definitions.coding_system` and `clinical_events.coding_system` —
are `String(50)` columns in the database, bound through `CodingSystemType`
(`backend/app/models/coding_system.py`). The Python `CodingSystem` enum
remains as a legacy alias for the three built-ins (`loinc`, `snomed`,
`custom`) and resolves its `fhir_system` through the registry. Stored values
did not change in the widening migration.

**Uppercase storage boundary:** `CodingSystemType` writes the uppercase names
the Postgres enum held (`LOINC`, `MONDO`, …) so the widening migration is
value-preserving, and returns the lowercase registry id (`loinc`, `mondo`) on
read. Seeders, importers, exports and the API all see the lowercase id;
only the raw column bytes are uppercase. Add a system as a lowercase id and
the column type handles the storage form.

## Adding a system

1. Add one `CodingSystemDef` row in `backend/app/core/coding_systems.py`.
2. Add its licence notice to the relevant `NOTICE` and point `notice_ref` at it.
3. Mirror the display fields in `frontend/src/lib/codingSystems.ts` if the UI
   should label or link it — `frontend/src/config/codingSystems.ts` derives the
   form list from that single display registry, so there is no second map.
4. Add the system to a pack's rule table if the pack may carry its codes.

No Alembic revision, parser change or enum edit is required. A pack may only
reference registered ids/URIs; the seed validator refuses an unknown system
with the typed error `CODING_SYSTEM_UNKNOWN`.

## Consumers

- **Seed packs** — the pack validator resolves every item's `coding_system`,
  `standard_system` and `system` value against the registry before an item
  reaches a seeder. `system` may be an id or the FHIR URI.
- **FHIR facade** — `backend/app/facade/terminology.py` resolves the disease
  vocabulary's `CodeSystem.identifier` and `ValueSet.compose.include.system`
  from the registry; no hardcoded system URL remains on that path.
- **UI** — `CodeBadge` reads label, colour and lookup URL from the display
  registry, so a newly registered system (for example MONDO) renders without a
  frontend union change.

## Tests

`backend/tests/test_coding_system_registry.py` pins the row shape, the
id↔URI round-trip, the legacy enum alias, the published-vocabulary list and
the widened column type. `backend/tests/test_seed_pack_schema.py` carries a
MONDO positive case and unknown-system red cases. The migration round-trip is
`backend/tests/test_migration_0027_coding_system.py`.
