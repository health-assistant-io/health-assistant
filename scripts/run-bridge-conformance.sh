#!/usr/bin/env bash
# One bridge conformance suite, three runners (B1.4).
#
# All three SDKs read the same schema/fixtures.json conformance block in place
# (no SDK-local copies):
#   * Python: pydantic TypeAdapter over the generated layer, every component
#   * TypeScript: node --test over the built dist/ declarations + the type test
#   * Kotlin: :bridge-models:jvmTest over the generated ConformanceRegistry
# The conformance matrix is checked first: its count must equal the schema
# component count and no SDK level may shrink against BRIDGE_CONFORMANCE_BASE.
#
# Dependencies are installed by the caller (CI install steps, or locally:
#   cd integrations/health-assistant-bridge/python-sdk && python -m pip install -e ".[dev]"
#   cd integrations/health-assistant-bridge/ts-sdk && npm ci
# ).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
BRIDGE="$ROOT/integrations/health-assistant-bridge"
if [[ -n "${PYTHON:-}" ]]; then
  PYTHON_BIN="$PYTHON"
elif [[ -x "$BRIDGE/python-sdk/.venv/bin/python" ]]; then
  PYTHON_BIN="$BRIDGE/python-sdk/.venv/bin/python"
else
  PYTHON_BIN="python3"
fi

matrix_args=()
if [[ -n "${BRIDGE_CONFORMANCE_BASE:-}" ]]; then
  matrix_args=(--base "$BRIDGE_CONFORMANCE_BASE")
fi

echo "==> conformance matrix (component x SDK coverage)"
"$PYTHON_BIN" "$BRIDGE/scripts/check_conformance_matrix.py" "${matrix_args[@]}"

echo "==> Python SDK fixture decode (every component)"
(cd "$BRIDGE/python-sdk" && "$PYTHON_BIN" -m pytest tests/test_conformance.py -q)

echo "==> TypeScript SDK decode + type test"
(cd "$BRIDGE/ts-sdk" \
  && npm run build --silent \
  && node --test test/conformance.test.mjs \
  && npm run test:types --silent)

echo "==> Kotlin bridge-models conformance registry"
if [[ -z "${JAVA_HOME:-}" && -d /usr/lib/jvm/java-25-openjdk-amd64 ]]; then
  export JAVA_HOME=/usr/lib/jvm/java-25-openjdk-amd64
fi
(cd "$BRIDGE/kotlin-sdk" && ./gradlew :bridge-models:jvmTest --console=plain -q)

echo "bridge conformance: Python, TypeScript and Kotlin green"
