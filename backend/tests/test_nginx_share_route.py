"""The public share page must reach the backend, not the SPA.

A share link is ``APP_URL + /share#<token>``. nginx proxies everything the
backend does not own to the frontend SPA, and the SPA's router has no
``/share`` path — it renders ``NotFoundPage``. Without an explicit rule, every
share link a patient sent to a clinician was a dead end on a real install
(observed 2026-12-14: the link only worked while ``APP_URL`` pointed straight at
the backend port, which no install does).

These tests pin the rule in both shipped configs so a future "simplify nginx"
change cannot quietly re-break the one unauthenticated clinical surface.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

DOCKER = Path(__file__).resolve().parents[2] / "docker"


def _conf(name: str) -> str:
    return (DOCKER / name).read_text()


@pytest.mark.parametrize("conf_name", ["nginx.conf", "nginx-TLS.conf"])
def test_share_is_routed_to_the_backend(conf_name: str) -> None:
    text = _conf(conf_name)
    match = re.search(r"location = /share \{(?P<body>.*?)\n    \}", text, re.S)
    assert match is not None, f"{conf_name} has no explicit `location = /share`"
    assert "proxy_pass http://backend:8000;" in match.group("body"), (
        f"{conf_name}: /share must proxy to the backend"
    )


@pytest.mark.parametrize("conf_name", ["nginx.conf", "nginx-TLS.conf"])
def test_share_rule_precedes_the_spa_catch_all(conf_name: str) -> None:
    text = _conf(conf_name)
    share = text.index("location = /share")
    catch_all = text.rindex("location / {")
    assert share < catch_all, (
        f"{conf_name}: /share must be declared before the catch-all, or the "
        "SPA shadows it"
    )


@pytest.mark.parametrize("conf_name", ["nginx.conf", "nginx-TLS.conf"])
def test_share_rule_keeps_the_forwarded_headers(conf_name: str) -> None:
    """Re-declaring any proxy_set_header cancels server-level inheritance."""
    text = _conf(conf_name)
    body = re.search(r"location = /share \{(?P<body>.*?)\n    \}", text, re.S).group("body")
    for header in ("Host", "X-Real-IP", "X-Forwarded-For", "X-Forwarded-Proto"):
        assert f"proxy_set_header {header}" in body, (
            f"{conf_name}: /share drops {header}; the backend would see "
            "Host: backend:8000 and TrustedHost would reject it"
        )
