"""Hardware-Erkennung und Modellempfehlungen für das Web-Dashboard.

Ermittelt CPU-Kerne, Arbeitsspeicher und (best effort) die NVIDIA-GPU samt VRAM
und ordnet das System einer Stufe **low / medium / high** zu. Daraus werden
Empfehlungen je Aufgabe (Router, Tagging, Übersetzen, Protokoll, REG, Chat)
abgeleitet – passend zur vorhandenen Hardware.

Alles defensiv: fehlt eine Information, wird die sichere (kleinere) Stufe
gewählt. Ohne Fremdbibliotheken.
"""

from __future__ import annotations

import os
import platform
import sys
from dataclasses import asdict, dataclass, field
from typing import Any

from .gpu import gpu_stats

GIB = 1024**3

#: Reihenfolge der Stufen (klein -> gross).
TIERS = ("low", "medium", "high")

#: Empfohlene Modelle je Aufgabe und Stufe.
#: Ein Modell kann mehrere Aufgaben übernehmen.
RECOMMENDATIONS: dict[str, dict[str, str]] = {
    "low": {
        "router_eval": "qwen2.5:1.5b",
        "tagging": "llama3.2:3b",
        "translate": "qwen2.5:3b",
        "protocol": "llama3.2:3b",
        "reg": "llama3.2:3b",
        "chat": "llama3.2:3b",
    },
    "medium": {
        "router_eval": "llama3.2:3b",
        "tagging": "llama3.1:8b",
        "translate": "qwen2.5:7b",
        "protocol": "llama3.1:8b",
        "reg": "llama3.1:8b",
        "chat": "llama3.1:8b",
    },
    "high": {
        "router_eval": "llama3.2:3b",
        "tagging": "qwen2.5:14b",
        "translate": "qwen2.5:14b",
        "protocol": "qwen2.5:14b",
        "reg": "qwen2.5:14b",
        "chat": "qwen2.5:14b",
    },
}

#: Empfohlenes Embedding-Modell (RAG) je Stufe.
EMBEDDING_RECOMMENDATIONS: dict[str, str] = {
    "low": "nomic-embed-text",
    "medium": "mxbai-embed-large",
    "high": "bge-m3",
}

#: Empfohlenes Whisper-(STT-)Modell je Stufe und Gerät.
#: Auf der GPU sind grössere Modelle sinnvoll; ohne nutzbare GPU bleibt die
#: Empfehlung bewusst CPU-tauglich (RAM/Kerne statt VRAM).
STT_RECOMMENDATIONS: dict[str, dict[str, str]] = {
    "low": {"cpu": "base", "cuda": "small"},
    "medium": {"cpu": "small", "cuda": "medium"},
    "high": {"cpu": "medium", "cuda": "large-v3"},
}

#: Kurzbeschreibung je Stufe (für die Anzeige).
TIER_LABELS: dict[str, str] = {
    "low": "Niedrig (wenig RAM, keine/kleine GPU)",
    "medium": "Mittel (16–32 GB RAM oder 6–10 GB VRAM)",
    "high": "Hoch (≥ 32 GB RAM oder ≥ 10 GB VRAM)",
}


def _ram_gb() -> float:
    """Gesamter Arbeitsspeicher in GB (0.0, wenn unbekannt)."""
    try:
        if sys.platform == "win32":
            import ctypes

            class _MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = _MemoryStatus()
            status.dwLength = ctypes.sizeof(_MemoryStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return float(status.ullTotalPhys) / GIB
        else:
            with open("/proc/meminfo", encoding="utf-8") as handle:
                for line in handle:
                    if line.startswith("MemTotal:"):
                        return float(line.split()[1]) / (1024 * 1024)
    except Exception:  # noqa: BLE001 - Hardware-Abfrage ist optional
        return 0.0
    return 0.0


def _cgroup_memory_limit_gb() -> float:
    """Speicherlimit des Containers (cgroup v2/v1), 0.0 wenn unbegrenzt/unbekannt."""
    for path in (
        "/sys/fs/cgroup/memory.max",  # cgroup v2
        "/sys/fs/cgroup/memory/memory.limit_in_bytes",  # cgroup v1
    ):
        try:
            with open(path, encoding="utf-8") as handle:
                raw = handle.read().strip()
            if raw and raw != "max":
                value = int(raw)
                # Sehr grosse Werte bedeuten „unbegrenzt“.
                if 0 < value < (1 << 62):
                    return value / GIB
        except Exception:  # noqa: BLE001
            continue
    return 0.0


@dataclass(frozen=True, slots=True)
class HardwareInfo:
    platform: str
    cpu_cores: int
    ram_gb: float
    gpu_name: str
    vram_gb: float
    tier: str
    notes: tuple[str, ...] = field(default=())

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def classify(ram_gb: float, vram_gb: float, gpu_name: str = "") -> str:
    """Stufe aus RAM/VRAM ableiten (VRAM zählt stärker, wenn vorhanden)."""
    if vram_gb >= 10 or ram_gb >= 32:
        return "high"
    if vram_gb >= 6 or ram_gb >= 16:
        return "medium"
    return "low"


def detect() -> HardwareInfo:
    """Hardware ermitteln und einer Stufe zuordnen."""
    notes: list[str] = []
    stats = gpu_stats()
    gpu_name = str(stats.get("name") or "") if stats.get("available") else ""
    vram_gb = 0.0
    total_mb = stats.get("memory_total_mb")
    if total_mb:
        vram_gb = float(total_mb) / 1024.0

    ram = _ram_gb()
    limit = _cgroup_memory_limit_gb()
    if limit and (ram <= 0 or limit < ram):
        # Im Container zählt das cgroup-Limit, nicht der Host-RAM.
        notes.append(f"Container-Speicherlimit berücksichtigt ({limit:.0f} GB).")
        ram = limit
    if ram <= 0:
        notes.append("Arbeitsspeicher nicht ermittelbar – sichere Stufe gewählt.")

    tier = classify(ram, vram_gb, gpu_name)
    return HardwareInfo(
        platform=platform.system() or sys.platform,
        cpu_cores=int(os.cpu_count() or 1),
        ram_gb=round(ram, 1),
        gpu_name=gpu_name,
        vram_gb=round(vram_gb, 1),
        tier=tier,
        notes=tuple(notes),
    )


def recommendations_for(tier: str) -> dict[str, Any]:
    """Empfehlungen (Modelle je Aufgabe + Embedding + STT) für eine Stufe.

    ``stt_model`` ist die CPU-taugliche Empfehlung der Stufe. Ob mit GPU eine
    grössere Wahl sinnvoll ist, entscheidet :func:`stt_recommendation` anhand
    der tatsächlich erkannten Hardware.
    """
    key = tier if tier in RECOMMENDATIONS else "low"
    stt = STT_RECOMMENDATIONS.get(key, STT_RECOMMENDATIONS["low"])
    return {
        "tier": key,
        "label": TIER_LABELS.get(key, key),
        "tasks": dict(RECOMMENDATIONS[key]),
        "embedding": EMBEDDING_RECOMMENDATIONS.get(key, "nomic-embed-text"),
        "stt_model": stt["cpu"],
    }


def stt_recommendation(info: HardwareInfo, *, cuda: bool) -> dict[str, Any]:
    """Empfohlenes Transkriptions-(Whisper-)Modell für die erkannte Hardware.

    ``cuda`` gibt an, ob die GPU **tatsächlich** nutzbar ist (CTranslate2 plus
    CUDA-Bibliotheken). Ohne nutzbare GPU bleibt die Empfehlung CPU-tauglich –
    so entspricht sie dem, was die Hardware wirklich leisten kann (RAM/Kerne).
    """
    tier = info.tier if info.tier in STT_RECOMMENDATIONS else "low"
    device = "cuda" if cuda else "cpu"
    model = STT_RECOMMENDATIONS[tier].get(device) or STT_RECOMMENDATIONS[tier]["cpu"]
    return {"tier": tier, "device": device, "model": model}


def hardware_report(cuda: bool | None = None) -> dict[str, Any]:
    """Hardware + Empfehlungen für die aktuelle Maschine (für die Web-UI).

    ``cuda`` steuert die STT-Empfehlung (GPU vs. CPU). Ohne explizite Angabe
    gilt eine sichtbare GPU mit VRAM als nutzbar.
    """
    info = detect()
    if cuda is None:
        cuda = info.vram_gb > 0 and bool(info.gpu_name)
    return {
        "hardware": info.as_dict(),
        "tiers": {tier: recommendations_for(tier) for tier in TIERS},
        "recommended": recommendations_for(info.tier),
        "stt": stt_recommendation(info, cuda=bool(cuda)),
    }


__all__ = [
    "EMBEDDING_RECOMMENDATIONS",
    "GIB",
    "HardwareInfo",
    "RECOMMENDATIONS",
    "STT_RECOMMENDATIONS",
    "TIERS",
    "TIER_LABELS",
    "classify",
    "detect",
    "hardware_report",
    "recommendations_for",
    "stt_recommendation",
]
