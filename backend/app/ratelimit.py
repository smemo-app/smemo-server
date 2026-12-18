"""Kleiner In-Memory-Rate-Limiter für die Anmelde-Endpunkte.

Gezählt werden **Fehlversuche je Client-IP und Zeitfenster** (Standard:
10 Versuche in 5 Minuten). Er ist bewusst pro Prozess und ohne Persistenz:
Smemo läuft als Einzelprozess; nach einem Neustart ist das Fenster leer.
Das ergänzt die Kontosperre (``SMEMO_LOGIN_MAX_FAILED_ATTEMPTS``) um einen
Schutz gegen Rate-Versuche über viele Benutzernamen/IPs.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field


@dataclass
class RateLimiter:
    """Sliding-Window-Limiter (thread-sicher, ohne externe Abhängigkeiten)."""

    attempts: int = 10
    window_seconds: float = 300.0
    _hits: dict[str, deque[float]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _last_cleanup: float = 0.0

    def check(self, key: str, *, now: float | None = None) -> tuple[bool, float]:
        """Erlaubt? Rückgabe: ``(True, 0.0)`` oder ``(False, Sekunden bis frei)``."""
        moment = time.monotonic() if now is None else now
        with self._lock:
            self._cleanup(moment)
            hits = self._hits.setdefault(key, deque())
            horizon = moment - self.window_seconds
            while hits and hits[0] <= horizon:
                hits.popleft()
            if len(hits) >= self.attempts:
                return False, max(1.0, self.window_seconds - (moment - hits[0]))
            return True, 0.0

    def register(self, key: str, *, now: float | None = None) -> None:
        """Einen Fehlversuch zählen."""
        moment = time.monotonic() if now is None else now
        with self._lock:
            self._hits.setdefault(key, deque()).append(moment)

    def reset(self, key: str) -> None:
        """Nach erfolgreicher Anmeldung den Zähler leeren."""
        with self._lock:
            self._hits.pop(key, None)

    def _cleanup(self, now: float) -> None:
        """Alle ``window`` verstrichenen Einträge gelegentlich entfernen."""
        if now - self._last_cleanup < max(30.0, self.window_seconds):
            return
        self._last_cleanup = now
        horizon = now - self.window_seconds
        for key in list(self._hits):
            hits = self._hits[key]
            while hits and hits[0] <= horizon:
                hits.popleft()
            if not hits:
                self._hits.pop(key, None)


__all__ = ["RateLimiter"]
