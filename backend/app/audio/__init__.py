"""Audio-Helfer: WAV/Format-Dekodierung, PCM-Konvertierung."""

from .decode import DecodeError, decode_to_wav16k, ffmpeg_available
from .wav import (
    SAMPLE_RATE,
    build_wav_from_pcm,
    load_mono_16k,
    mix_audio_files,
    pcm16_duration_ms,
    read_audio,
    resample_best,
    resample_linear,
    write_wav,
)

__all__ = [
    "SAMPLE_RATE",
    "DecodeError",
    "build_wav_from_pcm",
    "decode_to_wav16k",
    "ffmpeg_available",
    "load_mono_16k",
    "mix_audio_files",
    "pcm16_duration_ms",
    "read_audio",
    "resample_best",
    "resample_linear",
    "write_wav",
]
