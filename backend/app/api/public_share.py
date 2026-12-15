"""The public share page — the only unauthenticated clinical surface.

Routes:

* ``GET /share`` — the passcode prompt, or the frozen snapshot when the
  10-minute ``__Host-ha_share`` cookie is valid. The token never appears in a
  URL path: it lives in the fragment and is sent only in the POST body.
  Session cookies are ignored entirely: this module never reads them.
* ``POST /share`` — ``{token, passcode}``; capped body, per-IP and
  per-attempt-token rate limits, bcrypt off the event loop, then the per-link
  Postgres lockout counters and the stored snapshot.

Expired, revoked, unknown and wrong-token requests all render the **same**
neutral page. Registered/revoked snapshots carry ``script-src 'none'``; the
passcode prompt uses a per-response nonce. Nothing logs the token, the
passcode or the summary body.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import secrets
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.core import tenant_context
from app.core.database import AsyncSessionLocal
from app.core.i18n import accept_language_locale, normalize_locale, t
from app.core.rate_limit import check_account_limit, rate_limit
from app.services.clinical import share_link_service as shares

router = APIRouter()

#: A share unlock body is two short strings; anything larger is hostile.
SHARE_BODY_CAP_BYTES = 4 * 1024

_BASE_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "X-Robots-Tag": "noindex, nofollow, noarchive",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}

_CSP_BASE = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


def _csp(script_nonce: str | None) -> str:
    directive = f"script-src 'nonce-{script_nonce}'" if script_nonce else "script-src 'none'"
    return f"{_CSP_BASE}; {directive}"


def _gone_body(locale: str) -> str:
    return (
        f"<h1>{html.escape(t('share.gone.title', locale))}</h1>"
        f"<p>{html.escape(t('share.gone.body', locale))}</p>"
    )


_PROMPT_TEMPLATE = """<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow, noarchive">
<title>{title}</title>
<style>
body {{ font-family: "DejaVu Sans", "Noto Sans CJK SC", "Noto Sans", Arial, sans-serif;
       color: #1f2937; max-width: 32rem;
       margin: 12vh auto; padding: 0 1rem; font-size: 16px; line-height: 1.5; }}
h1 {{ font-size: 1.4rem; margin: 0 0 .25rem; }}
p {{ margin: .5rem 0; }}
form {{ margin-top: 1.5rem; }}
label {{ display: block; font-weight: bold; margin-bottom: .5rem; }}
input {{ width: 100%; box-sizing: border-box; font-size: 1.5rem; letter-spacing: .25em;
        padding: .6rem .75rem; border: 1px solid #9ca3af; border-radius: 6px; }}
button {{ margin-top: 1rem; width: 100%; font-size: 1rem; padding: .75rem;
         border: 0; border-radius: 6px; background: #1f2937; color: #fff; }}
.error {{ color: #b91c1c; }}
</style></head><body>
<h1>{title}</h1>
<p>{subtitle}</p>
{error}
<form id="share-form">
  <label for="code">{label}</label>
  <input id="code" name="code" type="text" inputmode="numeric" autocomplete="one-time-code"
         pattern="[0-9]*" autofocus>
  <button type="submit">{open_label}</button>
</form>
<script nonce="{nonce}">
(function () {{
  var form = document.getElementById('share-form');
  var code = document.getElementById('code');
  if (form) {{
    form.addEventListener('submit', function (event) {{
      event.preventDefault();
      var token = location.hash ? location.hash.slice(1) : '';
      fetch('/share', {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json'}},
        credentials: 'same-origin',
        body: JSON.stringify({{token: token, passcode: code.value}})
      }}).then(function (response) {{
        return response.text();
      }}).then(function (body) {{
        document.open();
        document.write(body);
        document.close();
      }});
    }});
  }}
}})();
</script>
</body></html>"""


def _gone_page(locale: str = "en") -> str:
    loc = normalize_locale(locale)
    return _PROMPT_SHELL.format(
        lang=html.escape(loc),
        title=html.escape(t("summary.title", loc)),
        content=_gone_body(loc),
    )


_PROMPT_SHELL = """<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow, noarchive">
<title>{title}</title>
<style>
body {{ font-family: "DejaVu Sans", "Noto Sans CJK SC", "Noto Sans", Arial, sans-serif;
       color: #1f2937; max-width: 32rem;
       margin: 12vh auto; padding: 0 1rem; font-size: 16px; line-height: 1.5; }}
h1 {{ font-size: 1.4rem; margin: 0 0 .25rem; }}
p {{ margin: .5rem 0; }}
</style></head><body>{content}</body></html>"""


def _page_locale(request: Request) -> str:
    return accept_language_locale(request.headers.get("accept-language"))


def _prompt_page(
    *,
    digits: int | None = None,
    error: str | None = None,
    disabled: bool = False,
    nonce: str,
    locale: str = "en",
) -> str:
    loc = normalize_locale(locale)
    label = (
        t("share.prompt.label_digits", loc, digits=digits)
        if digits
        else t("share.prompt.label", loc)
    )
    subtitle = t("share.prompt.subtitle", loc)
    error_html = f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ""
    page = _PROMPT_TEMPLATE.format(
        lang=html.escape(loc),
        title=html.escape(t("summary.title", loc)),
        subtitle=html.escape(subtitle),
        label=html.escape(label),
        open_label=html.escape(t("share.prompt.open", loc)),
        error=error_html,
        nonce=nonce,
    )
    if disabled:
        page = page.replace("<input ", '<input disabled ').replace(
            f'<button type="submit">{html.escape(t("share.prompt.open", loc))}</button>',
            f'<button type="submit" disabled>{html.escape(t("share.prompt.open", loc))}</button>',
        )
    return page


def _html(content: str, status: int = 200, *, nonce: str | None = None) -> HTMLResponse:
    csp = _csp(nonce)
    headers = {
        **_BASE_HEADERS,
        "Content-Security-Policy": csp,
        # The global security middleware runs inside this one and rewrites the
        # CSP; the marker lets the outer share middleware restore the route's
        # choice (nonce for the prompt, ``script-src 'none'`` for snapshots).
        "X-Share-CSP": csp,
    }
    return HTMLResponse(content=content, status_code=status, headers=headers)


def _prompt_response(
    *,
    digits: int | None = None,
    error: str | None = None,
    status: int = 200,
    disabled: bool = False,
    locale: str = "en",
) -> HTMLResponse:
    nonce = secrets.token_urlsafe(16)
    return _html(
        _prompt_page(
            digits=digits, error=error, disabled=disabled, nonce=nonce, locale=locale
        ),
        status,
        nonce=nonce,
    )


def _gone_response(locale: str = "en") -> HTMLResponse:
    return _html(_gone_page(locale=locale), status=404)


async def _read_capped_body(request: Request) -> bytes:
    """Stream the body with a hard cap; abort at the first over-cap chunk.

    ``Content-Length`` is a hint a chunked request can omit, so the body is
    never buffered with ``request.body()``. The ASGI stream is drained chunk
    by chunk into a bounded buffer; the 413 is raised as soon as the cap is
    crossed and the connection header asks the server to close it.
    """
    content_length = request.headers.get("content-length")
    if (
        content_length
        and content_length.isdigit()
        and int(content_length) > SHARE_BODY_CAP_BYTES
    ):
        raise HTTPException(
            status_code=413,
            detail="Request body too large",
            headers={"Connection": "close"},
        )
    raw = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        raw.extend(chunk)
        if len(raw) > SHARE_BODY_CAP_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Request body too large",
                headers={"Connection": "close"},
            )
    # FastAPI's Request.json() reads this cache; the stream is already drained.
    request._body = bytes(raw)  # type: ignore[attr-defined]
    return bytes(raw)


def _attempt_token(raw: bytes) -> str:
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return ""
    if not isinstance(payload, dict):
        return ""
    return str(payload.get("token") or "")


async def _share_unlock_guard(
    request: Request,
    _ip_limit=Depends(rate_limit("share_unlock_ip", max_requests=30, window=60)),  # noqa: B008
) -> None:
    """Per-IP plus per-attempted-token budgets, before any bcrypt work.

    An unknown token is charged exactly like a wrong passcode for a real link
    (5 per hour, 20 per day), so random-token probing is not free.
    """
    raw = await _read_capped_body(request)
    token = _attempt_token(raw)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest() if token else "missing"
    await check_account_limit(
        "share_unlock_token",
        digest,
        max_requests=5,
        window=3600,
        bucket="share",
        detail="Too many attempts for this link. Please try again later.",
    )
    await check_account_limit(
        "share_unlock_token_life",
        digest,
        max_requests=20,
        window=86400,
        bucket="share",
        detail="Too many attempts for this link. Please try again later.",
    )


def _is_closed(link, *, now: dt.datetime | None = None) -> bool:
    moment = now or dt.datetime.now(dt.UTC)
    return link.status.value != "active" or link.expires_at <= moment


def _link_id_from_cookie(value: str | None) -> UUID | None:
    if not value:
        return None
    head = value.split(":", 1)[0]
    try:
        return UUID(head)
    except (TypeError, ValueError):
        return None


async def _link_available(db, link) -> bool:
    """The record behind the link must still be owned and live.

    A deactivated tenant, a deleted owner (``created_by_user_id`` goes NULL via
    the FK) or a deactivated owner closes the link even before expiry.
    """
    from app.models.enums import IntegrationStatus
    from app.models.tenant_model import TenantModel
    from app.models.user_integration import UserIntegration
    from app.models.user_model import UserModel

    if link.created_by_user_id is None or link.created_by_integration_id is None:
        return False
    tenant = await db.get(TenantModel, link.tenant_id)
    if tenant is None or not tenant.is_active:
        return False
    owner = await db.get(UserModel, link.created_by_user_id)
    if owner is None or not owner.is_active:
        return False
    integration = await db.get(UserIntegration, link.created_by_integration_id)
    return integration is not None and integration.status == IntegrationStatus.ACTIVE


def _snapshot_response(link) -> HTMLResponse | None:
    body = shares.serve_snapshot(link)
    if not body:
        return None
    return _html(body)


@router.get("/share", include_in_schema=False)
async def share_root(request: Request):
    """No token in the URL (the fragment carries it); serve the cookie or prompt."""
    page_locale = _page_locale(request)
    cookie = request.cookies.get(shares.SHARE_COOKIE_NAME)
    link_id = _link_id_from_cookie(cookie)
    if link_id is not None:
        async with AsyncSessionLocal() as db:
            with tenant_context.system_scope("share:cookie"):
                link = await shares.load_link_by_id(db, link_id=link_id)
                if (
                    link is not None
                    and shares.is_live(link)
                    and shares.cookie_matches(link, cookie)
                    and await _link_available(db, link)
                ):
                    response = _snapshot_response(link)
                    if response is not None:
                        return response
    return _prompt_response(locale=page_locale)


@router.post("/share", include_in_schema=False)
async def share_unlock(
    request: Request,
    _guard=Depends(_share_unlock_guard),
):
    """Verify the passcode and return the frozen snapshot (one-time cookie)."""
    page_locale = _page_locale(request)
    try:
        payload = await request.json()
    except Exception:
        return _gone_response(page_locale)
    if not isinstance(payload, dict):
        return _gone_response(page_locale)
    token = str(payload.get("token") or "")
    passcode = str(payload.get("passcode") or "")
    if not token:
        return _gone_response(page_locale)

    # Short transaction #1: resolve the token and capture the hash. No pooled
    # connection survives the bcrypt wait below.
    passcode_hash: str | None = None
    link_id: UUID | None = None
    async with AsyncSessionLocal() as db:
        with tenant_context.system_scope("share:lookup"):
            link = await shares.load_link_by_token(db, token=token)
            if link is None or _is_closed(link) or not await _link_available(db, link):
                link = None
            elif (locked := shares.locked_for_minutes(link)) > 0:
                return _prompt_response(
                    error=t("share.error.locked", page_locale, minutes=locked),
                    status=429,
                    locale=page_locale,
                )
            else:
                passcode_hash = link.passcode_hash
                link_id = link.id

    if passcode_hash is None or link_id is None:
        # Unknown/dead token spends the same bcrypt budget, off the pool.
        await shares.spend_dummy_check(passcode)
        return _gone_response(page_locale)

    matched = await shares.check_passcode(passcode, passcode_hash)

    # Short transaction #2: record the outcome under the row lock.
    async with AsyncSessionLocal() as db:
        with tenant_context.system_scope("share:record"):
            try:
                link, outcome = await shares.record_attempt(
                    db, link_id=link_id, matched=matched
                )
            except shares.ShareUnavailableError:
                await db.rollback()
                return _gone_response(page_locale)
            except shares.ShareLockedError as exc:
                await db.rollback()
                return _prompt_response(
                    error=t("share.error.locked", page_locale, minutes=exc.minutes),
                    status=429,
                    locale=page_locale,
                )

            if outcome.ok:
                snapshot = shares.serve_snapshot(link)
                if not snapshot:
                    await db.rollback()
                    return _gone_response(page_locale)
                cookie = shares.make_share_cookie(link)
                await db.commit()
                response = _html(snapshot)
                response.set_cookie(
                    shares.SHARE_COOKIE_NAME,
                    cookie,
                    max_age=shares.SHARE_COOKIE_TTL_SECONDS,
                    httponly=True,
                    secure=True,
                    samesite="strict",
                    path="/",
                )
                return response

            tenant_id = link.tenant_id
            patient_id = link.patient_id
            locked_id = link.id
            await db.commit()
            if outcome.locked:
                await shares.notify_owner_link_locked(
                    tenant_id=tenant_id,
                    patient_id=patient_id,
                    link_id=locked_id,
                )
                return _prompt_response(
                    error=t(
                        "share.error.locked",
                        page_locale,
                        minutes=outcome.lockout_minutes,
                    ),
                    status=429,
                    locale=page_locale,
                )
            return _prompt_response(
                error=t(
                    "share.error.wrong_code",
                    page_locale,
                    tries=outcome.tries_left,
                ),
                status=401,
                locale=page_locale,
            )


__all__ = ["router"]


class ShareSecurityHeadersMiddleware:
    """Pin the share page's stricter headers over the global baseline.

    The global ``SecurityHeadersMiddleware`` writes ``Referrer-Policy:
    strict-origin-when-cross-origin`` and the API CSP on every response. The
    public share page must instead be ``no-referrer`` with no external asset,
    so this outermost middleware rewrites only ``/share*`` responses.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path != "/share" and not path.startswith("/share/"):
            await self.app(scope, receive, send)
            return

        from starlette.datastructures import MutableHeaders

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in _BASE_HEADERS.items():
                    headers[name] = value
                route_csp = headers.get("x-share-csp")
                headers["content-security-policy"] = route_csp or _csp(None)
                if route_csp:
                    del headers["x-share-csp"]
            await send(message)

        await self.app(scope, receive, send_with_headers)

