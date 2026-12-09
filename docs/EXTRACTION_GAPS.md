# Extraction Limitations & Known Gaps

Document extraction is deliberately conservative but not perfect. This page
lists every known limitation of the document pipeline, so a result that looks
wrong is not mistaken for intended behaviour. The pipeline itself is described
in [EXTRACTION_PIPELINE.md](EXTRACTION_PIPELINE.md).

Each limitation carries an owner and a one-line status:

- **Open** — the behaviour described is the current behaviour.
- **Partially mitigated** — a guard reduces the impact, but the limitation is
  not removed.

| # | Limitation | Owner | Status |
|---|---|---|---|
| 1 | A numeric result for a state biomarker is not rejected: the numeric branch does not check the matched definition's `value_type`. | Extraction pipeline | Open |
| 2 | Pass 1 asks the model for `document_category` and `patient_info`, but nothing persists them; the analytics read of `documents.entities["document_category"]` is always empty. | Extraction pipeline | Open |
| 3 | An unconvertible unit is flagged, not guessed: the row keeps the printed unit, is marked `unit_unconverted`, and is left unscored. | Data quality | Partially mitigated |
| 4 | There is no within-document de-duplication: repeated rows become repeated observations, and re-extraction deletes and recreates every observation of the examination. | Extraction pipeline | Open |
| 5 | Rows written before the one-sided-range convention are not repaired; only re-extraction of the examination fixes an inverted one-sided range. | Data quality | Open |
| 6 | Observation provenance is a substring match against the aggregated text, so the document link can point at the wrong document when a marker name repeats. | Data quality | Open |
| 7 | The unknown-biomarker slug lookup expects exactly one row; when a tenant row and a system row share a slug, extraction fails instead of reusing one. | Extraction pipeline | Open |
| 8 | There is no per-row review gate: extraction writes observations directly. The proposal/approval flow applies to agent-initiated changes, not to document extraction. | Extraction pipeline | Open |
| 9 | The cascade gate's blank-examination completion write is never committed, so an examination whose included documents are all blank can keep its previous status. | Extraction pipeline | Open |
| 10 | Nothing marks a stuck document `failed` at the stalled threshold; a document abandoned in `processing` keeps the examination's cascade gate waiting until a restart. | Operations | Open |
| 11 | The cascade gate can start the NLP task twice: its advisory lock only de-duplicates overlapping checks, and its key differs between worker replicas. | Extraction pipeline | Open |
| 12 | Celery workers assemble the biomarker catalog under a system tenant context, so another tenant's auto-created names and aliases can reach the model prompt and the slug map. | Security | Open |
| 13 | The whole biomarker catalog is sent in every Pass 1 prompt, so prompt size and cost grow with the catalog and a large tenant catalog approaches the context limit. | AI platform | Open |
| 14 | Document text is untrusted input to the extractor. A high-risk prompt-injection verdict now stops the run before any model call, but there is still no per-row review before observations are written. | Security | Partially mitigated |
| 15 | A missing printed range leaves `relative_score` null even when the definition or a stratified range knows one; status still resolves through the definition range. | Data quality | Partially mitigated |

## Reporting a new gap

When extraction produces a result that is not explained by this list, capture
the examination, the document, and the task log, then open an issue with the
reproduction. Do not include patient-identifying document text in the report.
