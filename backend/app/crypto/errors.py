"""Gemeinsame Fehlerklasse der Krypto-Schicht (ohne Abhängigkeiten)."""

from __future__ import annotations


class CryptoError(RuntimeError):
    """Schlüssel fehlt, ist beschädigt oder passt nicht."""


__all__ = ["CryptoError"]
