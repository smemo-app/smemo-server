"""Darstellungs-Einstellungen der Web-UI (Theme).

Das Farbschema wird – wie die Sprache – als **Cookie** gespeichert, damit der
Server es beim Rendern schon kennt (kein kurzes Aufblitzen der falschen
Variante). ``system`` (Standard) folgt der Betriebssystem-Einstellung über
``prefers-color-scheme`` und ist deshalb auch der Wert ohne gesetztes Cookie.
"""

from __future__ import annotations

THEME_COOKIE = "smemo_theme"
THEME_COOKIE_MAX_AGE = 31536000  # 1 Jahr
#: Reihenfolge = Reihenfolge im Umschalter.
SUPPORTED_THEMES = ("system", "light", "dark")
DEFAULT_THEME = "system"

#: Ein-/Ausklapp-Zustand (ein JSON-Objekt, siehe ``app.js``).
COLLAPSE_COOKIE = "smemo_collapse"


def normalize_theme(value: object) -> str:
    """Theme-Code prüfen (``system``/``light``/``dark``), sonst Standard."""
    code = str(value or "").strip().lower()
    return code if code in SUPPORTED_THEMES else DEFAULT_THEME


__all__ = [
    "COLLAPSE_COOKIE",
    "DEFAULT_THEME",
    "SUPPORTED_THEMES",
    "THEME_COOKIE",
    "THEME_COOKIE_MAX_AGE",
    "normalize_theme",
]
