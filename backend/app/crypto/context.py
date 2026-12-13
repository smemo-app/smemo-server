"""Aktueller Akteur für Krypto-Zugriffe (Admin-Audit, Begründung, Dedupe).

FastAPI setzt den Akteur in ``require_token``. Der Kontext wird von
``asyncio.to_thread`` in die DB-/Storage-Threads übernommen. Hintergrund-Jobs
(Pipeline, Wartung) laufen ohne Akteur – sie gelten als Systemzugriff.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator


@dataclass(frozen=True, slots=True)
class Actor:
    """Wer greift zu – und mit welcher Begründung?"""

    user_id: str | None = None
    username: str = ""
    role: str = "user"
    reason: str = ""
    request_id: str = ""

    @property
    def is_admin(self) -> bool:
        return str(self.role or "") == "admin"


_actor: ContextVar[Actor | None] = ContextVar("smemo_crypto_actor", default=None)
_seen: ContextVar[set[str] | None] = ContextVar("smemo_crypto_audit_seen", default=None)


def set_actor(actor: Actor | None) -> None:
    """Akteur für den aktuellen Request/Task setzen."""
    _actor.set(actor)
    _seen.set(set())


def current_actor() -> Actor | None:
    return _actor.get()


@contextmanager
def actor_scope(actor: Actor | None) -> Iterator[None]:
    """Akteur temporär setzen (Tests, Skripte, Administrative Jobs)."""
    token_actor = _actor.set(actor)
    token_seen = _seen.set(set())
    try:
        yield
    finally:
        _actor.reset(token_actor)
        _seen.reset(token_seen)


def audit_once(key: str) -> bool:
    """True, wenn dieses Ziel im aktuellen Request noch nicht protokolliert wurde."""
    seen = _seen.get()
    if seen is None:
        return True
    if key in seen:
        return False
    seen.add(key)
    return True


__all__ = [
    "Actor",
    "actor_scope",
    "audit_once",
    "current_actor",
    "set_actor",
]
