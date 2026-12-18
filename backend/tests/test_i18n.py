"""Mehrsprachigkeit (DE/EN)."""

from __future__ import annotations


def test_i18n_endpoint_and_switch(client) -> None:
    # Standard: Deutsch
    data = client.get("/api/i18n").json()
    assert data["lang"] == "de"
    assert data["t"]["nav.recordings"] == "Aufnahmen"

    # Sprache umschalten
    response = client.get("/lang/en?next=/", follow_redirects=False)
    assert response.status_code == 303
    assert "smemo_lang=en" in response.headers.get("set-cookie", "")

    client.cookies.set("smemo_lang", "en")
    english = client.get("/api/i18n").json()
    assert english["lang"] == "en"
    assert english["t"]["nav.recordings"] == "Recordings"

    page = client.get("/")
    assert "Recordings" in page.text
    login = client.get("/login")
    assert "Sign in" in login.text


def test_theme_cookie_and_route(client) -> None:
    # Standard: system (folgt prefers-color-scheme), als data-theme am <html>.
    default = client.get("/")
    assert 'data-theme="system"' in default.text
    # Cookie steuert das gerenderte Theme (kein Aufblitzen).
    client.cookies.set("smemo_theme", "light")
    assert 'data-theme="light"' in client.get("/").text
    client.cookies.clear()
    # Umschalt-Route setzt das Cookie; unbekannte Werte fallen auf system zurück.
    switched = client.get("/theme/dark?next=/", follow_redirects=False)
    assert switched.status_code == 303
    assert "smemo_theme=dark" in switched.headers.get("set-cookie", "")
    bad = client.get("/theme/neon", follow_redirects=False)
    assert "smemo_theme=system" in bad.headers.get("set-cookie", "")
