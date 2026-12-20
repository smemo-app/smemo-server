"""WAV- und PCM-Grundoperationen (ohne ffmpeg-Abhängigkeit).

Alle Pipelines arbeiten intern mit **16 kHz mono float32**. Das Format ist der
kleinste gemeinsame Nenner von faster-whisper und sherpa-onnx.
"""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16_000
PCM16_BYTES_PER_SAMPLE = 2


def pcm16_duration_ms(byte_count: int, sample_rate: int = SAMPLE_RATE) -> int:
    """Dauer von 16-bit-PCM-Daten in Millisekunden."""
    samples = max(0, byte_count) // PCM16_BYTES_PER_SAMPLE
    return int(round(samples * 1000 / max(1, sample_rate)))


def pcm16_to_float32(data: bytes) -> np.ndarray:
    if not data:
        return np.zeros(0, dtype=np.float32)
    usable = len(data) - (len(data) % PCM16_BYTES_PER_SAMPLE)
    return np.frombuffer(data[:usable], dtype="<i2").astype(np.float32) / 32768.0


def float32_to_pcm16(samples: np.ndarray) -> bytes:
    clipped = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
    return (clipped * 32767.0).astype("<i2").tobytes()


def write_wav(path: Path, samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> Path:
    """Schreibt 16-bit mono WAV (kompatibel zu whisper/sherpa und Browsern)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = float32_to_pcm16(samples)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(PCM16_BYTES_PER_SAMPLE)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm)
    return path


def build_wav_from_pcm(
    pcm_path: Path,
    wav_path: Path,
    sample_rate: int = SAMPLE_RATE,
) -> Path:
    """Konvertiert appendetes 16-bit-PCM in eine abspielbare WAV-Datei."""
    data = pcm_path.read_bytes() if pcm_path.exists() else b""
    return write_wav(wav_path, pcm16_to_float32(data), sample_rate)


def _read_with_wave(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())

    if width == 1:
        data = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif width == 2:
        data = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 3:
        raw = np.frombuffer(frames, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        values = raw[:, 0] | (raw[:, 1] << 8) | (raw[:, 2] << 16)
        values = np.where(values >= 0x800000, values - 0x1000000, values)
        data = values.astype(np.float32) / 8388608.0
    elif width == 4:
        data = np.frombuffer(frames, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"Nicht unterstützte Sample-Breite: {width} Byte")

    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data.astype(np.float32), rate


def _read_with_soundfile(path: Path) -> tuple[np.ndarray, int]:
    import soundfile as sf  # lokal importiert: optionale Abhängigkeit

    data, rate = sf.read(str(path), dtype="float32", always_2d=True)
    mono = data.mean(axis=1) if data.shape[1] > 1 else data[:, 0]
    return np.ascontiguousarray(mono, dtype=np.float32), int(rate)


def read_audio(path: Path) -> tuple[np.ndarray, int]:
    """Liest Audio als mono float32; nutzt ``wave`` für WAV und ``soundfile`` sonst."""
    path = Path(path)
    if path.suffix.lower() in {".wav", ".wave"}:
        try:
            return _read_with_wave(path)
        except (wave.Error, ValueError, EOFError):
            pass
    try:
        return _read_with_soundfile(path)
    except Exception as exc:  # noqa: BLE001 - Fehler werden mit Kontext neu geworfen
        raise ValueError(f"Audiodatei konnte nicht gelesen werden: {path.name}: {exc}") from exc


def resample_linear(samples: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
    """Einfache lineare Resampling-Notlösung (nur ohne ffmpeg im Test/Fallback)."""
    if source_rate == target_rate or samples.size == 0:
        return samples.astype(np.float32)
    duration = samples.size / float(source_rate)
    target_length = max(1, int(round(duration * target_rate)))
    source_positions = np.linspace(0.0, samples.size - 1, num=samples.size, dtype=np.float64)
    target_positions = np.linspace(0.0, samples.size - 1, num=target_length, dtype=np.float64)
    return np.interp(target_positions, source_positions, samples).astype(np.float32)


def resample_best(samples: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
    """Bestes verfügbares Resampling: soxr -> scipy -> lineare Notlösung.

    Lineare Interpolation erzeugt Aliasing-Artefakte, die Whisper schlechter
    versteht. Sind ``soxr`` oder ``scipy`` installiert, wird das hochwertigere
    Verfahren genutzt; sonst bleibt die bewährte lineare Variante aktiv.
    """
    if source_rate == target_rate or samples.size == 0:
        return samples.astype(np.float32)
    data = np.asarray(samples, dtype=np.float32)
    try:
        import soxr  # optionale, hochwertige Abhängigkeit

        return np.asarray(soxr.resample(data, source_rate, target_rate), dtype=np.float32)
    except Exception:  # noqa: BLE001 - fehlendes soxr ist kein Fehler
        pass
    try:
        from math import gcd

        from scipy.signal import resample_poly

        factor = gcd(int(source_rate), int(target_rate))
        up = int(target_rate) // factor
        down = int(source_rate) // factor
        return np.asarray(resample_poly(data, up, down), dtype=np.float32)
    except Exception:  # noqa: BLE001 - fehlendes scipy ist kein Fehler
        pass
    return resample_linear(data, source_rate, target_rate)


def load_mono_16k(path: Path) -> np.ndarray:
    """Lädt beliebiges Audio als 16 kHz mono float32."""
    samples, rate = read_audio(path)
    return resample_best(samples, rate, SAMPLE_RATE)


def mix_audio_files(paths: list[Path], target: Path, sample_rate: int = SAMPLE_RATE) -> Path:
    """Mischt mehrere Spuren zu einer Wiedergabedatei (gleiche Startzeit vorausgesetzt).

    Die Spuren einer Aufnahme starten gleichzeitig; sie werden daher einfach
    sampleweise addiert. Übersteuert die Summe, wird sie auf 99 % Pegel
    herunterskaliert, damit die Wiedergabe nicht klirrt.
    """
    arrays: list[np.ndarray] = []
    for path in paths:
        try:
            samples = load_mono_16k(Path(path))
        except ValueError:
            continue
        if samples.size:
            arrays.append(samples)
    if not arrays:
        raise ValueError("Keine Audiodaten zum Mischen vorhanden.")

    length = max(array.size for array in arrays)
    mixed = np.zeros(length, dtype=np.float32)
    for array in arrays:
        mixed[: array.size] += array
    peak = float(np.max(np.abs(mixed))) if mixed.size else 0.0
    if peak > 0.99:
        mixed = mixed * (0.99 / peak)
    return write_wav(target, mixed, sample_rate)

