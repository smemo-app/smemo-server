"""Client- und Netzwerk-Infos für das Login-Protokoll (ohne GeoIP-Dienst).

``ip_scope`` ordnet eine IP grob ein (Loopback / privates LAN / öffentlich).
``describe_client`` macht aus einem User-Agent eine kurze, lesbare Bezeichnung
(Browser · Betriebssystem). Beides sind Heuristiken – keine externen Aufrufe.
"""

from __future__ import annotations

import ipaddress


def ip_scope(ip: str) -> str:
    """Grobe Netzwerk-Einordnung einer Client-IP."""
    text = str(ip or "").strip()
    if not text:
        return "unbekannt"
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return "unbekannt"
    if address.is_loopback:
        return "lokal (Loopback)"
    if address.is_private:
        return "LAN (privat)"
    if address.is_link_local:
        return "Link-Local"
    return "öffentlich (Internet)"


def describe_client(user_agent: str) -> str:
    """Kurze Client-Beschreibung aus dem User-Agent."""
    ua = str(user_agent or "")
    lowered = ua.lower()
    if not ua:
        return "unbekannt"
    if "smemo" in lowered or "python-httpx" in lowered or "python-requests" in lowered:
        return "Smemo-Client/CLI"
    if "curl/" in lowered:
        return "curl"
    if "wget" in lowered:
        return "wget"
    if "testclient" in lowered:
        return "Test-Client"

    browser = "Browser"
    for marker, name in (
        ("edg/", "Edge"),
        ("opr/", "Opera"),
        ("chrome/", "Chrome"),
        ("crios/", "Chrome (iOS)"),
        ("fxios/", "Firefox (iOS)"),
        ("firefox/", "Firefox"),
        ("safari/", "Safari"),
    ):
        if marker in lowered:
            browser = name
            break

    system = ""
    for marker, name in (
        ("windows", "Windows"),
        ("android", "Android"),
        ("iphone", "iPhone"),
        ("ipad", "iPad"),
        ("mac os x", "macOS"),
        ("macintosh", "macOS"),
        ("linux", "Linux"),
        ("freebsd", "FreeBSD"),
    ):
        if marker in lowered:
            system = name
            break
    return f"{browser} · {system}" if system else browser


__all__ = ["describe_client", "ip_scope"]
