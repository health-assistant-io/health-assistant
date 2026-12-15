FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS base

WORKDIR /app

# Runtime system dependencies (OCR/PDF tooling; no compilers in the final image)
RUN apt-get update && apt-get install -y --no-install-recommends \
    postgresql-client \
    tesseract-ocr \
    libleptonica-dev \
    poppler-utils \
    curl \
    && rm -rf /var/lib/apt/lists/*

FROM base AS deps
# Build stage: compilers + git live here only, never in the runtime layer
# (git is needed by `uv sync --frozen` to fetch the git-SHA-pinned
# family auth-kit dependency).
RUN apt-get update && apt-get install -y --no-install-recommends gcc git \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
# Workspace manifests first (cache-friendly); uv installs into /app/.venv.
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY backend/pyproject.toml backend/pyproject.toml
COPY backend/app backend/app
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev \
      --extra object-storage-s3 --extra object-storage-azure

FROM base AS seedbundle
# The image bakes the pinned, lock-verified default pack. The pack itself is
# never in git: the lock is, the build fetches the tag and verifies both
# digests + every per-file sha. Boot never fetches and never applies it.
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY backend/seed_bundle.lock.json /build/backend/seed_bundle.lock.json
COPY backend/scripts/vendor_seed_bundle.py /build/backend/scripts/vendor_seed_bundle.py
COPY backend/app/core/seed_pack /build/backend/app/core/seed_pack
COPY backend/app/core/coding_systems.py /build/backend/app/core/coding_systems.py
ARG SEED_PACK_TARBALL=""
RUN --mount=type=bind,source=.,target=/build-context,ro \
    --mount=type=cache,target=/root/.cache/seed-bundle \
    if [ -n "$SEED_PACK_TARBALL" ]; then \
      python /build/backend/scripts/vendor_seed_bundle.py --fetch \
        --lock /build/backend/seed_bundle.lock.json --dest /seed_bundle \
        --pack-tarball "/build-context/$SEED_PACK_TARBALL" \
        --cache-dir /root/.cache/seed-bundle; \
    else \
      python /build/backend/scripts/vendor_seed_bundle.py --fetch \
        --lock /build/backend/seed_bundle.lock.json --dest /seed_bundle \
        --cache-dir /root/.cache/seed-bundle; \
    fi

FROM base AS runtime
# Copy only the uv environment from the deps stage.
ENV PATH="/app/.venv/bin:$PATH"
COPY --from=deps /app/.venv /app/.venv

# WeasyPrint (the visit-summary PDF renderer) needs Pango/Cairo and a font at
# runtime; the Python package is installed by deps, not these OS libraries.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgobject-2.0-0 \
    libpango-1.0-0 \
    libpangoft2-1.0-0 \
    libcairo2 \
    libffi8 \
    fonts-dejavu-core \
    fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

# Boot smoke: the image build fails unless WeasyPrint imports and renders a
# trivial document with the installed native libraries and fonts (no network).
# The Greek and Chinese text prove non-ASCII and CJK font paths too.
RUN python -c "import weasyprint; weasyprint.HTML(string='<p>Σύνοψη επίσκεψης — 5,6 mmol/L · 就诊摘要</p>').write_pdf('/tmp/weasyprint-smoke.pdf')" \
    && test -s /tmp/weasyprint-smoke.pdf \
    && rm -f /tmp/weasyprint-smoke.pdf

# Application code — allowlisted paths only (.dockerignore guards the rest).
# Consolidated multi-source COPY so new backend files (e.g. alembic.ini) can't
# silently miss the image.
COPY backend/app /app/backend/app
COPY backend/alembic /app/backend/alembic
COPY backend/alembic.ini /app/backend/alembic.ini
COPY backend/scripts /app/backend/scripts
# Static app data read at runtime (anatomy figures, the language catalog, the
# official seed snapshot, demo mode's sample PDF). The catalog itself is the
# image-baked pack under /app/seed_bundle — the app carries no second catalog
# copy. Omitting this dir shipped images with empty wizard dropdowns and no
# figures.
COPY backend/data /app/backend/data
# Family contracts read at runtime by the extension registry (manifest +
# docs-tree schemas, the charter) and the data-lifecycle inventory. The
# registry resolves them at /app/contracts (repo-root contracts/); omitting
# this made production fail closed at startup while tests passed from a
# checkout.
COPY contracts /app/contracts
COPY backend/seed_bundle.lock.json /app/backend/seed_bundle.lock.json
COPY --from=seedbundle /seed_bundle /app/seed_bundle
ENV HA_SEED_BUNDLE_DIR=/app/seed_bundle

# Non-root runtime user (audit 2026-08 CFG-M5).
RUN useradd --create-home --uid 10001 ha \
    && mkdir -p /app/uploads /data /var/healthassistant/uploads \
    && chown -R ha:ha /app /data /var/healthassistant
USER ha

ENV PYTHONPATH=/app/backend
WORKDIR /app/backend

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
