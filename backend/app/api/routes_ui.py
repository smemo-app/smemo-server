"""Server-gerenderte UI-Seiten.

Die Seiten enthalten bewusst **keine** Daten – alles wird per ``/api/*`` geladen.
Damit funktioniert die Session-Auth sauber über Cookie/Header und es gibt kein
serverseitiges Caching von Transkripten im HTML.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from ..config import __version__ as app_version
from ..i18n import DEFAULT_LANGUAGE, LANGUAGE_COOKIE, make_translator, normalize_language
from ..security import extract_session_token
from ..storage import is_valid_session_id
from ..uiprefs import DEFAULT_THEME, THEME_COOKIE, THEME_COOKIE_MAX_AGE, normalize_theme
from .deps import context, current_user, is_admin

router = APIRouter(tags=["ui"])


def _ui_user(request: Request) -> dict[str, Any] | None:
    """Angemeldeter Benutzer für HTML-Seiten (dort greift ``require_token`` nicht)."""
    ctx = context(request)
    if not ctx.settings.multi_user:
        return None
    token = extract_session_token(request)
    if not token:
        return None
    try:
        return ctx.auth.user_for_token(token)
    except Exception:  # noqa: BLE001 - defekte Sitzung = nicht angemeldet
        return None


def _templates(request: Request) -> Jinja2Templates:
    return request.app.state.templates


def _base_context(request: Request, page: str, **extra: object) -> dict:
    ctx = context(request)
    lang = str(getattr(request.state, "lang", DEFAULT_LANGUAGE))
    theme = str(getattr(request.state, "theme", DEFAULT_THEME))
    return {
        "request": request,
        "page": page,
        "lang": lang,
        "theme": theme,
        "t": make_translator(lang),
        "app_name": "Smemo",
        "app_version": app_version,
        "mock_pipeline": ctx.settings.mock_pipeline,
        **extra,
    }


def _render(request: Request, template: str, page: str, **extra: object) -> HTMLResponse:
    return _templates(request).TemplateResponse(
        request=request, name=template, context=_base_context(request, page, **extra)
    )


def _safe_next(value: str) -> str:
    """Nur lokale Pfade als Weiterleitung zulassen (kein Open Redirect)."""
    candidate = str(value or "").strip()
    if not candidate.startswith("/") or candidate.startswith("//"):
        return "/"
    if "\\" in candidate or "\n" in candidate or "\r" in candidate:
        return "/"
    return candidate


def _login_redirect(request: Request, next_path: str) -> RedirectResponse | None:
    """Ohne gültige Sitzung auf ``/login`` umleiten (Mehrbenutzer-Betrieb)."""
    ctx = context(request)
    if not ctx.settings.multi_user:
        return None
    if _ui_user(request) is not None:
        return None
    return RedirectResponse(
        url=f"/login?next={quote(_safe_next(next_path))}", status_code=303
    )


@router.get("/lang/{code}")
async def set_language(request: Request, code: str, next: str = "/") -> RedirectResponse:
    """Sprache setzen (Cookie) und zurück zur vorherigen Seite."""
    response = RedirectResponse(url=_safe_next(next), status_code=303)
    response.set_cookie(
        LANGUAGE_COOKIE,
        normalize_language(code),
        max_age=31536000,
        samesite="lax",
        path="/",
    )
    return response


@router.get("/theme/{code}")
async def set_theme(request: Request, code: str, next: str = "/") -> RedirectResponse:
    """Farbschema setzen (Cookie) und zurück zur vorherigen Seite."""
    response = RedirectResponse(url=_safe_next(next), status_code=303)
    response.set_cookie(
        THEME_COOKIE,
        normalize_theme(code),
        max_age=THEME_COOKIE_MAX_AGE,
        samesite="lax",
        path="/",
    )
    return response


@router.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    redirect = _login_redirect(request, "/")
    if redirect is not None:
        return redirect
    return _render(request, "index.html", "index")


@router.get("/chat", response_class=HTMLResponse)
async def chat_page(request: Request) -> HTMLResponse:
    """Chat: freie Unterhaltung mit dem Modell (verschlüsselt gespeichert)."""
    redirect = _login_redirect(request, "/chat")
    if redirect is not None:
        return redirect
    return _render(request, "chat.html", "chat")


@router.get("/skills", response_class=HTMLResponse)
async def skills_page(request: Request) -> HTMLResponse:
    """Eigene Chat-Skills verwalten (optional global durch Admins)."""
    redirect = _login_redirect(request, "/skills")
    if redirect is not None:
        return redirect
    return _render(request, "skills.html", "skills")


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request) -> HTMLResponse:
    """Einstellungen/Systemstatus – im Mehrbenutzer-Betrieb nur für Admins."""
    redirect = _login_redirect(request, "/settings")
    if redirect is not None:
        return redirect
    if context(request).settings.multi_user:
        user = _ui_user(request) or current_user(request)
        if not is_admin(user):
            return RedirectResponse(url="/", status_code=303)
    return _render(request, "settings.html", "settings")


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request) -> HTMLResponse:
    return _render(request, "login.html", "login")


@router.get("/device", response_class=HTMLResponse)
async def device_page(request: Request, code: str = "") -> HTMLResponse:
    """Geräte-Anmeldung: angemeldeter Nutzer bestätigt den Code der App."""
    next_path = "/device" + (f"?code={quote(code)}" if code else "")
    redirect = _login_redirect(request, next_path)
    if redirect is not None:
        return redirect
    return _render(request, "device.html", "device", prefill_code=code)


@router.get("/users", response_class=HTMLResponse)
async def account_page(request: Request) -> HTMLResponse:
    """Konto-Seite: Passwort ändern; für Admins zusätzlich die Benutzerverwaltung."""
    redirect = _login_redirect(request, "/users")
    if redirect is not None:
        return redirect
    return _render(request, "users.html", "users")


@router.get("/logs", response_class=HTMLResponse)
async def logs_page(request: Request) -> HTMLResponse:
    """Logdatei ansehen und filtern – nur im Web und nur für Admins."""
    redirect = _login_redirect(request, "/logs")
    if redirect is not None:
        return redirect
    if context(request).settings.multi_user:
        user = _ui_user(request) or current_user(request)
        if not is_admin(user):
            return RedirectResponse(url="/", status_code=303)
    return _render(request, "logs.html", "logs")


def _admin_only_page(request: Request, path: str, template: str, page: str) -> HTMLResponse:
    redirect = _login_redirect(request, path)
    if redirect is not None:
        return redirect
    if context(request).settings.multi_user:
        user = _ui_user(request) or current_user(request)
        if not is_admin(user):
            return RedirectResponse(url="/", status_code=303)
    return _render(request, template, page)


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard_page(request: Request) -> HTMLResponse:
    """Betriebs-Dashboard – im Mehrbenutzer-Betrieb nur für Admins."""
    return _admin_only_page(request, "/dashboard", "dashboard.html", "dashboard")


@router.get("/control", response_class=HTMLResponse)
async def control_page(request: Request) -> HTMLResponse:
    """Steuerung: TLS-Zertifikat erneuern (nur Admins)."""
    return _admin_only_page(request, "/control", "control.html", "control")


@router.get("/people", response_class=HTMLResponse)
async def people_page(request: Request) -> HTMLResponse:
    """Globale Personen verwalten (nur Admins, nie für Nutzer sichtbar)."""
    return _admin_only_page(request, "/people", "people.html", "people")


@router.get("/sessions/{session_id}", response_class=HTMLResponse)
async def session_page(request: Request, session_id: str) -> HTMLResponse:
    redirect = _login_redirect(request, f"/sessions/{session_id}")
    if redirect is not None:
        return redirect
    if not is_valid_session_id(session_id):
        raise HTTPException(status_code=404, detail="Session nicht gefunden.")
    return _render(request, "session.html", "session", session_id=session_id)
