"""Hosted demo only: what testers may not change in the admin pages.

On with demo login (app/auth/demo_login.py), so never on Kvarteret's real deployment. Testers
share one demo, so nothing is deleted or archived, and access in Admin-kontoer cannot be
changed (a tester could lock another out). An email outside @example.dev is refused too:
one real email in the database would make demo_guard.py shut every demo login. The tester gets a
short message, as a toast for HTMX requests and as a page otherwise.
"""

from __future__ import annotations

import re
from html import escape

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from app.auth.demo_login import DEMO_EMAIL_DOMAIN, is_demo_email

DELETE_MESSAGE = "I demoen kan ingenting slettes eller arkiveres, så alle testerne ser de samme dataene."
ACCESS_MESSAGE = (
    "I demoen kan ingen endre tilganger i Admin-kontoer, så ingen testere blir stengt ute. "
    "Du kan fortsatt se kontoene og logge inn som en annen."
)
EMAIL_MESSAGE = (
    f"I demoen kan bare e-poster som slutter på {DEMO_EMAIL_DOMAIN} lagres, "
    f"for eksempel fornavn.etternavn{DEMO_EMAIL_DOMAIN}. Ingen e-post sendes ut fra demoen."
)
_EMAIL = re.compile(r"[^\s@<>\"',;]+@[^\s@<>\"',;]+\.[^\s@<>\"',;]+")
_FORM_TYPES = ("application/x-www-form-urlencoded", "multipart/form-data")


def refusal(method: str, path: str, values: list[str]) -> str | None:
    """Why the demo refuses the request, or None. Values are the submitted form fields."""
    if method == "DELETE" or (
        method == "POST" and path.rstrip("/").endswith("/archive")
    ):
        return DELETE_MESSAGE
    if (
        method in {"POST", "PUT", "PATCH"}
        and (path == "/admin-accounts" or path.startswith("/admin-accounts/"))
        and not path.rstrip("/").endswith("/impersonate")
    ):
        # Taking a tester's leader role away would lock them out of the demo.
        return ACCESS_MESSAGE
    if method in {"POST", "PUT", "PATCH"}:
        for value in values:
            if any(not is_demo_email(found) for found in _EMAIL.findall(value)):
                return EMAIL_MESSAGE
    return None


def refused_response(request: Request, message: str) -> Response:
    if request.headers.get("HX-Request"):
        # htmx-error-feedback.js shows the detail of a JSON error as a message at the top.
        return JSONResponse({"detail": message}, status_code=403)
    back = escape(request.headers.get("referer") or "/", quote=True)
    return HTMLResponse(
        f'<!doctype html><html lang="nb"><meta charset="utf-8"><title>Ikke i demoen</title>'
        f'<body style="font-family:sans-serif;max-width:36rem;margin:4rem auto;padding:0 1rem">'
        f"<h1>Ikke i demoen</h1><p>{escape(message)}</p>"
        f'<p><a href="{back}">Tilbake</a></p></body></html>',
        status_code=403,
    )


def forwarded_host(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    """The headers with Host set to X-Forwarded-Host, when there is one.

    The demo's website serves Personal's pages under its own address, so links Personal builds
    (static files, search fields) must point there, not at Personal's own host.
    """
    forwarded = next(
        (value for name, value in headers if name == b"x-forwarded-host"), None
    )
    if not forwarded:
        return headers
    host = forwarded.split(b",")[0].strip()
    return [(name, value) for name, value in headers if name != b"host"] + [
        (b"host", host)
    ]


def install_demo_limits(app: FastAPI) -> None:
    @app.middleware("http")
    async def demo_limits(request: Request, call_next):
        request.scope["headers"] = forwarded_host(list(request.scope["headers"]))
        path = request.url.path
        if path.startswith(("/api/", "/static/")):
            return await call_next(request)
        method = (
            request.query_params.get("_method")
            or request.headers.get("X-HTTP-Method-Override")
            or request.method
        ).upper()
        values: list[str] = []
        content_type = request.headers.get("content-type", "")
        if method in {"POST", "PUT", "PATCH"} and content_type.startswith(_FORM_TYPES):
            await request.body()  # cached, so the route still reads the form
            form = await request.form()
            values = [value for value in form.values() if isinstance(value, str)]
        message = refusal(method, path, values)
        if message is not None:
            return refused_response(request, message)
        return await call_next(request)
