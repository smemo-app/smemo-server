"""Chat-Skills: eingebaute Dateien (``*.md``) + benutzerdefinierte aus der DB.

Bewusst **getrennt** von den Auswertungs-Prompts (``app/prompts``): Skills sind
zusätzliche, optionale Anweisungen, die man in einem Chat ein- und ausschalten
kann. Sie werden dem Modell als zusätzlicher Systemkontext vorangestellt.

Format einer Builtin-Datei::

    ---
    title: Kurz & knapp
    description: Antworte möglichst knapp
    ---
    Instruktionstext, der als Systemanweisung dient.

Neue Skill ergänzen = neue ``.md``-Datei in diesen Ordner legen (wird beim
nächsten Start automatisch erkannt). Benutzerdefinierte Skills liegen in der
Tabelle ``custom_chat_skills`` und überlagern Builtins mit gleichem ``key``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..db import Database

SKILL_DIR = Path(__file__).parent


@dataclass(slots=True, frozen=True)
class ChatSkill:
    key: str
    title: str
    description: str
    instruction: str
    source: str = "builtin"


def _parse_skill_file(path: Path) -> ChatSkill | None:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    title = path.stem
    description = ""
    body = text
    if text.lstrip().startswith("---"):
        lines = text.splitlines()
        header_end = None
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                header_end = index
                break
        if header_end is not None:
            for line in lines[1:header_end]:
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                key = key.strip().lower()
                value = value.strip()
                if key == "title":
                    title = value or title
                elif key == "description":
                    description = value
            body = "\n".join(lines[header_end + 1 :]).strip()
    if not body.strip():
        return None
    return ChatSkill(
        key=path.stem,
        title=title,
        description=description,
        instruction=body.strip(),
        source="builtin",
    )


def load_builtin_chat_skills(directory: Path | None = None) -> dict[str, ChatSkill]:
    base = directory or SKILL_DIR
    skills: dict[str, ChatSkill] = {}
    for path in sorted(base.glob("*.md")):
        skill = _parse_skill_file(path)
        if skill is not None:
            skills[skill.key] = skill
    return skills


def load_custom_chat_skills(db: Database) -> dict[str, ChatSkill]:
    from .. import repository

    skills: dict[str, ChatSkill] = {}
    for row in repository.list_custom_chat_skills(db):
        instruction = (row.get("instruction") or "").strip()
        if not instruction:
            continue
        skills[str(row["key"])] = ChatSkill(
            key=str(row["key"]),
            title=str(row["title"]),
            description=str(row.get("description") or ""),
            instruction=instruction,
            source="custom",
        )
    return skills


def load_chat_skills(db: Database | None = None) -> dict[str, ChatSkill]:
    """Alle Skills; benutzerdefinierte überschreiben Builtins mit gleichem Key."""
    skills = load_builtin_chat_skills()
    if db is not None:
        skills.update(load_custom_chat_skills(db))
    return skills


def resolve_skills(db: Database | None, keys: list[str] | tuple[str, ...]) -> list[ChatSkill]:
    """Aktive Skills in der übergebenen Reihenfolge (unbekannte Keys werden ignoriert)."""
    available = load_chat_skills(db)
    resolved: list[ChatSkill] = []
    for key in keys:
        skill = available.get(str(key).strip())
        if skill is not None:
            resolved.append(skill)
    return resolved


def render_skill_instructions(skills: list[ChatSkill]) -> str:
    """Aktive Skills zu einem Systemprompt-Block zusammenfassen."""
    if not skills:
        return ""
    blocks = [f"### {skill.title}\n{skill.instruction}" for skill in skills]
    return (
        "Zusätzliche Anweisungen (aktive Skills):\n\n" + "\n\n".join(blocks)
    )


__all__ = [
    "SKILL_DIR",
    "ChatSkill",
    "load_builtin_chat_skills",
    "load_chat_skills",
    "load_custom_chat_skills",
    "render_skill_instructions",
    "resolve_skills",
]
