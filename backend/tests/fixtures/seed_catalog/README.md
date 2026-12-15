# Frozen seed-catalog fixture (offline tests only)

This directory is a **frozen snapshot** of the published catalog's item files,
committed so the backend test suite runs offline without fetching the seeds
repository or depending on a sibling checkout.

It is not an authoring home and it is never shipped. The catalog's authoring
home is the published `health-assistant-seeds` repository; the app keeps only
the lock and the image-baked bundle. Runtime readers resolve through
`app.core.seed_pack.bundled.seed_content_home`, and tests point `HA_SEEDS_DIR`
here (see `backend/tests/conftest.py`).

Add or change catalog items in the seeds repository, not here. Regenerate this
snapshot only when a test genuinely needs the new bytes.
