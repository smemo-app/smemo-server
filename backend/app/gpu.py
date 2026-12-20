"""GPU-Auslastung und -Speicher (NVIDIA) für das Dashboard.

Läuft nur sinnvoll, wenn der Container die GPU sieht (NVIDIA Container Toolkit
mountet die Treiberbibliotheken). Bevorzugt wird **NVML** (``pynvml`` aus dem
Paket ``nvidia-ml-py``), ersatzweise ``nvidia-smi``. Ist beides nicht
verfügbar, meldet die Funktion ``available: False`` – das ist kein Fehler,
sondern der Normalfall auf CPU-only-Systemen.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from typing import Any

logger = logging.getLogger(__name__)

#: NVML-Modul nach dem ersten erfolgreichen Import (sonst ``None``).
_NVML: Any = None
_NVML_TRIED = False

_EMPTY: dict[str, Any] = {
    "available": False,
    "source": "",
    "name": "",
    "count": 0,
    "utilization_percent": None,
    "memory_used_mb": None,
    "memory_total_mb": None,
    "temperature_c": None,
}


def _load_nvml() -> Any:
    """``pynvml`` einmalig laden und initialisieren (oder ``None``)."""
    global _NVML, _NVML_TRIED
    if _NVML_TRIED:
        return _NVML
    _NVML_TRIED = True
    try:
        import pynvml

        pynvml.nvmlInit()
        _NVML = pynvml
    except Exception as exc:  # noqa: BLE001 - fehlende GPU/Bibliothek ist ok
        logger.debug("NVML nicht verfügbar: %s", exc)
        _NVML = None
    return _NVML


def _int(value: object) -> int | None:
    try:
        return int(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _nvml_stats() -> dict[str, Any] | None:
    """Werte über NVML lesen (zuverlässig, ohne ``nvidia-smi``)."""
    nvml = _load_nvml()
    if nvml is None:
        return None
    try:
        count = int(nvml.nvmlDeviceGetCount())
        if count <= 0:
            return None
        handle = nvml.nvmlDeviceGetHandleByIndex(0)
        name = nvml.nvmlDeviceGetName(handle)
        if isinstance(name, bytes):
            name = name.decode("utf-8", "ignore")
        utilization = nvml.nvmlDeviceGetUtilizationRates(handle)
        memory = nvml.nvmlDeviceGetMemoryInfo(handle)
        try:
            temperature = _int(
                nvml.nvmlDeviceGetTemperature(handle, nvml.NVML_TEMPERATURE_GPU)
            )
        except Exception:  # noqa: BLE001 - Temperatur ist optional
            temperature = None
        return {
            "available": True,
            "source": "nvml",
            "name": str(name or ""),
            "count": count,
            "utilization_percent": _int(utilization.gpu),
            "memory_used_mb": _int(int(memory.used) // (1024 * 1024)),
            "memory_total_mb": _int(int(memory.total) // (1024 * 1024)),
            "temperature_c": temperature,
        }
    except Exception as exc:  # noqa: BLE001 - Abfrage darf nie stören
        logger.debug("NVML-Abfrage fehlgeschlagen: %s", exc)
        return None


def _nvidia_smi_stats() -> dict[str, Any] | None:
    """Ersatzweg über ``nvidia-smi`` (falls NVML fehlt, aber die CLI da ist)."""
    exe = shutil.which("nvidia-smi")
    if exe is None:
        return None
    try:
        result = subprocess.run(
            [
                exe,
                "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("nvidia-smi fehlgeschlagen: %s", exc)
        return None
    if result.returncode != 0:
        return None
    lines = [line for line in (result.stdout or "").splitlines() if line.strip()]
    if not lines:
        return None
    parts = [part.strip() for part in lines[0].split(",")]
    return {
        "available": True,
        "source": "nvidia-smi",
        "name": parts[0] if parts else "",
        "count": len(lines),
        "utilization_percent": _int(parts[1]) if len(parts) > 1 else None,
        "memory_used_mb": _int(parts[2]) if len(parts) > 2 else None,
        "memory_total_mb": _int(parts[3]) if len(parts) > 3 else None,
        "temperature_c": _int(parts[4]) if len(parts) > 4 else None,
    }


def gpu_stats() -> dict[str, Any]:
    """Auslastung/Speicher der ersten NVIDIA-GPU (oder ``available: False``)."""
    stats = _nvml_stats() or _nvidia_smi_stats()
    return stats if stats is not None else dict(_EMPTY)


__all__ = ["gpu_stats"]
