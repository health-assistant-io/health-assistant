"""The public share page — the only unauthenticated clinical surface.

Routes:

* ``GET /share`` and ``GET /share/{token}`` — the passcode prompt, or the
  frozen snapshot when the 30-minute ``__Host-ha_share`` cookie is valid.
  Session cookies are ignored entirely: this module never imports or reads
  them.
* ``POST /share`` — ``{token, passcode}``; verifies the slow hash, updates the
  per-link Postgres lockout counters, and returns the stored snapshot.

Expired, revoked, unknown and wrong-token requests all render the **same**
``GONE_PAGE`` bytes. Headers on every response: ``Cache-Control: no-store``,
``X-Robots-Tag: noindex``, ``Referrer-Policy: no-referrer`` and a CSP that
forbids every external asset. Nothing logs the token, the passcode or the
summary body.
"""

from __future__ import annotations

import datetime as dt
import html
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.core import tenant_context
from app.core.authz.policy import RouteClass, policy
from app.core.database import AsyncSessionLocal
from app.core.security import _dummy_hash, verify_password
from app.services.clinical import share_link_service as shares

router = APIRouter()

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "X-Robots-Tag": "noindex, nofollow, noarchive",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
        "img-src data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
}

_GONE_BODY = (
    "<h1>This link is no longer available.</h1>"
    "<p>Ask the person who sent it to you for a new link.</p>"
)

_PROMPT_TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow, noarchive">
<title>Visit summary</title>
<style>
body {{ font-family: "DejaVu Sans", Arial, sans-serif; color: #1f2937; max-width: 32rem;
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
<h1>Visit summary</h1>
<p>{subtitle}</p>
{error}
<form id="share-form">
  <label for="code">{label}</label>
  <input id="code" name="code" type="text" inputmode="numeric" autocomplete="one-time-code"
         pattern="[0-9]*" autofocus>
  <button type="submit">Open</button>
</form>
<script>
(function () {{
  var form = document.getElementById('share-form');
  var code = document.getElementById('code');
  if (form) {{
    form.addEventListener('submit', function (event) {{
      event.preventDefault();
      var token = location.hash ? location.hash.slice(1) : '';
      if (!token) {{
        var parts = location.pathname.replace(/\\/+$/, '').split('/');
        token = parts[parts.length - 1] || '';
      }}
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


def _gone_page() -> str:
    return _PROMPT_SHELL.format(content=_GONE_BODY)


_PROMPT_SHELL = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow, noarchive">
<title>Visit summary</title>
<style>
body {{ font-family: "DejaVu Sans", Arial, sans-serif; color: #1f2937; max-width: 32rem;
       margin: 12vh auto; padding: 0 1rem; font-size: 16px; line-height: 1.5; }}
h1 {{ font-size: 1.4rem; margin: 0 0 .25rem; }}
p {{ margin: .5rem 0; }}
</style></head><body>{content}</body></html>"""


def _prompt_page(
    *,
    digits: int | None = None,
    error: str | None = None,
    disabled: bool = False,
) -> str:
    label = f"Enter the {digits}-digit code" if digits else "Enter the code"
    subtitle = "Enter the code you were given to open this summary."
    error_html = f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ""
    page = _PROMPT_TEMPLATE.format(subtitle=subtitle, label=label, error=error_html)
    if disabled:
        page = page.replace("<input ", '<input disabled ').replace(
            '<button type="submit">', '<button type="submit" disabled>'
        )
    return page


def _html(content: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(content=content, status_code=status, headers=SECURITY_HEADERS)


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


async def _active_link(db, token: str):
    return await shares.load_link_by_token(db, token=token)


@router.get("/share", include_in_schema=False)
@policy(RouteClass.PUBLIC)
async def share_root(request: Request):
    """No token in the URL (the fragment carries it); serve the cookie or prompt."""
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
                ):
                    return _html(shares.serve_snapshot(link))
    return _html(_prompt_page())


@router.get("/share/{token}", include_in_schema=False)
@policy(RouteClass.PUBLIC)
async def share_token_page(token: str, request: Request):
    """Cookie → frozen snapshot; otherwise a prompt; dead tokens → gone."""
    async with AsyncSessionLocal() as db:
        with tenant_context.system_scope("share:token"):
            link = await _active_link(db, token)
            if link is None or _is_closed(link):
                return _html(_gone_page(), status=404)
            cookie = request.cookies.get(shares.SHARE_COOKIE_NAME)
            if shares.cookie_matches(link, cookie) and shares.is_live(link):
                return _html(shares.serve_snapshot(link))
            locked = shares.locked_for_minutes(link)
            if locked:
                return _html(
                    _prompt_page(
                        error=(
                            "Too many wrong codes. This link is locked for "
                            f"{locked} minutes."
                        )
                    ),
                    status=429,
                )
            return _html(_prompt_page(digits=link.passcode_length))


@router.post("/share", include_in_schema=False)
@policy(RouteClass.PUBLIC)
async def share_unlock(request: Request):
    """Verify the passcode and return the frozen snapshot (one-time cookie)."""
    try:
        payload = await request.json()
    except Exception:
        return _html(_gone_page(), status=404)
    if not isinstance(payload, dict):
        return _html(_gone_page(), status=404)
    token = str(payload.get("token") or "")
    passcode = str(payload.get("passcode") or "")
    if not token:
        return _html(_gone_page(), status=404)

    async with AsyncSessionLocal() as db:
        with tenant_context.system_scope("share:unlock"):
            link = await _active_link(db, token)
            if link is None or _is_closed(link):
                # Uniform timing for unknown/dead tokens: spend one bcrypt check.
                verify_password(passcode, _dummy_hash())
                return _html(_gone_page(), status=404)

            try:
                outcome = await shares.verify_passcode(db, link=link, passcode=passcode)
            except shares.ShareUnavailableError:
                await db.rollback()
                return _html(_gone_page(), status=404)
            except shares.ShareLockedError as exc:
                await db.rollback()
                return _html(
                    _prompt_page(
                        error=(
                            "Too many wrong codes. This link is locked for "
                            f"{exc.minutes} minutes."
                        )
                    ),
                    status=429,
                )

            if outcome.ok:
                snapshot = shares.serve_snapshot(link)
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
            link_id = link.id
            await db.commit()
            if outcome.locked:
                await shares.notify_owner_link_locked(
                    tenant_id=tenant_id,
                    patient_id=patient_id,
                    link_id=link_id,
                )
                return _html(
                    _prompt_page(
                        error=(
                            "Too many wrong codes. This link is locked for "
                            f"{outcome.lockout_minutes} minutes."
                        )
                    ),
                    status=429,
                )
            return _html(
                _prompt_page(error=f"That code isn't right. {outcome.tries_left} tries left."),
                status=401,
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
                for name, value in SECURITY_HEADERS.items():
                    headers[name] = value
            await send(message)

        await self.app(scope, receive, send_with_headers)

