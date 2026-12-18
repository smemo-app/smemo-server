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
