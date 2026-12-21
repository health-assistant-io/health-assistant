"""Shared logger for the integration catalog service.

Extracted from ``catalog_service`` (plan 0024 H3c). Keeps the original
``app.services.integration.catalog_service`` logger name across the split.
"""

from __future__ import annotations

import logging

logger = logging.getLogger("app.services.integration.catalog_service")
