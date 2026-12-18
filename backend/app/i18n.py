"""Mehrsprachigkeit (i18n) für die Web-UI.

Aktuell Deutsch (Standard) und Englisch. Die Sprache kommt aus dem Cookie
``smemo_lang`` (umschaltbar über ``/lang/<code>``); ``Accept-Language`` dient als
Fallback. Neue Sprachen/Zeichenketten einfach in ``TRANSLATIONS`` ergänzen.
"""

from __future__ import annotations

SUPPORTED_LANGUAGES = ("de", "en")
DEFAULT_LANGUAGE = "de"
LANGUAGE_COOKIE = "smemo_lang"

TRANSLATIONS: dict[str, dict[str, str]] = {
    "de": {
        "nav.recordings": "Aufnahmen",
        "nav.chat": "Chat",
        "nav.skills": "Skills",
        "nav.dashboard": "Dashboard",
        "nav.people": "Personen",
        "nav.account": "Konto",
        "nav.users": "Benutzer",
        "nav.settings": "Einstellungen",
        "nav.control": "Steuerung",
        "nav.logs": "Logs",
        "nav.login": "Anmelden",
        "nav.logout": "Abmelden",
        "footer.text": "alle Daten bleiben auf diesem Rechner",
        "footer.system": "Systemstatus",
        "lang.label": "Sprache",
        "gate.title": "Zugang",
        "gate.token": "Zugangs-Token",
        "gate.next": "Weiter zur Anmeldung",
        "login.title": "Anmelden",
        "login.hint": "Bitte mit Benutzername und Passwort anmelden.",
        "login.username": "Benutzername",
        "login.password": "Passwort",
        "login.totp": "2FA-Code (falls aktiviert)",
        "login.submit": "Anmelden",
        "login.no_account": "Noch kein Konto?",
        "login.create": "Konto erstellen",
        "login.token_hint": "Alternativ der gemeinsame API-Token aus .env (Break-Glass-Zugang).",
        "login.with_token": "Mit Token anmelden",
        "common.save": "Speichern",
        "common.cancel": "Abbrechen",
        "common.delete": "Löschen",
        "common.close": "Schließen",
        "common.refresh": "Aktualisieren",
        "common.add": "Hinzufügen",
        "common.search": "Suchen",
        "common.send": "Senden",
        "status.uploaded": "hochgeladen",
        "status.capturing": "Aufnahme läuft",
        "status.queued": "Warteschlange",
        "status.preparing": "Audio vorbereiten",
        "status.transcribing": "Transkription",
        "status.diarizing": "Sprechererkennung",
        "status.analyzing": "KI-Auswertung",
        "status.completed": "fertig",
        "status.failed": "Fehler",
    },
    "en": {
        "nav.recordings": "Recordings",
        "nav.chat": "Chat",
        "nav.skills": "Skills",
        "nav.dashboard": "Dashboard",
        "nav.people": "People",
        "nav.account": "Account",
        "nav.users": "Users",
        "nav.settings": "Settings",
        "nav.control": "Control",
        "nav.logs": "Logs",
        "nav.login": "Sign in",
        "nav.logout": "Sign out",
        "footer.text": "all data stays on this computer",
        "footer.system": "System status",
        "lang.label": "Language",
        "gate.title": "Access",
        "gate.token": "Access token",
        "gate.next": "Continue to sign in",
        "login.title": "Sign in",
        "login.hint": "Please sign in with your username and password.",
        "login.username": "Username",
        "login.password": "Password",
        "login.totp": "2FA code (if enabled)",
        "login.submit": "Sign in",
        "login.no_account": "No account yet?",
        "login.create": "Create account",
        "login.token_hint": "Alternatively the shared API token from .env (break-glass access).",
        "login.with_token": "Sign in with token",
        "common.save": "Save",
        "common.cancel": "Cancel",
        "common.delete": "Delete",
        "common.close": "Close",
        "common.refresh": "Refresh",
        "common.add": "Add",
        "common.search": "Search",
        "common.send": "Send",
        "status.uploaded": "uploaded",
        "status.capturing": "recording",
        "status.queued": "queued",
        "status.preparing": "preparing audio",
        "status.transcribing": "transcribing",
        "status.diarizing": "speaker detection",
        "status.analyzing": "AI analysis",
        "status.completed": "done",
        "status.failed": "error",
    },
}


def normalize_language(value: object) -> str:
    """Sprachcode prüfen (``de``/``en``), sonst Standard."""
    code = str(value or "").strip().lower().replace("_", "-")
    if not code:
        return DEFAULT_LANGUAGE
    short = code.split("-", 1)[0]
    return short if short in SUPPORTED_LANGUAGES else DEFAULT_LANGUAGE


def language_from_header(value: str, supported: tuple[str, ...] = SUPPORTED_LANGUAGES) -> str:
    """Erste unterstützte Sprache aus ``Accept-Language`` wählen."""
    for part in str(value or "").split(","):
        code = part.split(";", 1)[0].strip().lower().split("-", 1)[0]
        if code in supported:
            return code
    return DEFAULT_LANGUAGE


def translate(lang: str, key: str, default: str | None = None) -> str:
    """Zeichenkette übersetzen (Fallback: DE, dann ``default``/``key``)."""
    code = normalize_language(lang)
    table = TRANSLATIONS.get(code, {})
    if key in table:
        return table[key]
    if key in TRANSLATIONS[DEFAULT_LANGUAGE]:
        return TRANSLATIONS[DEFAULT_LANGUAGE][key]
    return default if default is not None else key


def make_translator(lang: str):
    """Bindet eine Sprache an eine ``t(key)``-Funktion (für Templates)."""

    def t(key: str, default: str | None = None) -> str:
        return translate(lang, key, default)

    return t


def translations_for(lang: str) -> dict[str, str]:
    """Vollständiges Wörterbuch (für JavaScript): DE als Basis, Sprache darüber."""
    merged = dict(TRANSLATIONS[DEFAULT_LANGUAGE])
    merged.update(TRANSLATIONS.get(normalize_language(lang), {}))
    return merged


__all__ = [
    "DEFAULT_LANGUAGE",
    "LANGUAGE_COOKIE",
    "SUPPORTED_LANGUAGES",
    "TRANSLATIONS",
    "language_from_header",
    "make_translator",
    "normalize_language",
    "translate",
    "translations_for",
]
