#!/usr/bin/env bash
# B1.2 gate: the committed Kotlin model layer must match a fresh generation
# from bridge-api.schema.json. Any hand edit (or a schema change shipped
# without the same-commit regeneration) exits nonzero.
#
# The Gradle twin is `:bridge-models:verifyGeneratedModels`, which regenerates
# into build/ and diffs; this script is the cheap CI gate next to the Python
# and TS generators.
set -euo pipefail
cd "$(dirname "$0")/.."
python3 scripts/generate_kotlin_models.py --check
