"""Native speaker inference must not retain the HTTP process's GIL."""

import ctypes
import os
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import numpy as np
import pytest

from app.config import Settings
from app.engines import diar_sherpa
from app.engines.base import DiarizationTurn


def _blocking_native_step(*_args):
    # PyDLL deliberately retains the GIL, as sherpa's native process() does.
    pause = ctypes.PyDLL(None).sleep
    pause.argtypes = [ctypes.c_uint]
    pause(2)
    return [DiarizationTurn(0.0, 0.1, "S1")]


class _NativePipeline:
    sample_rate = 16000

    def process(self, _audio):
        _blocking_native_step()
        return SimpleNamespace(sort_by_start_time=lambda: [
            SimpleNamespace(start=0.0, end=0.1, speaker=0),
        ])


@pytest.mark.skipif(os.name != "posix", reason="uses POSIX native sleep")
def test_native_diarization_keeps_parent_responsive(monkeypatch):
    engine = diar_sherpa.SherpaDiarization(Settings())
    monkeypatch.setattr(engine, "_build_pipeline", lambda _count: _NativePipeline())
    monkeypatch.setattr(diar_sherpa, "_process_diarization", _blocking_native_step)
    ticks = [time.monotonic()]
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            job = executor.submit(engine.diarize, np.zeros(1600, dtype=np.float32), 16000)
            while not job.done():
                ticks.append(time.monotonic())
                time.sleep(0.02)
            turns = job.result(timeout=5)
        ticks.append(time.monotonic())
    finally:
        if diar_sherpa._diarization_pool.cache_info().currsize:
            diar_sherpa._diarization_pool().shutdown(wait=True, cancel_futures=True)
            diar_sherpa._diarization_pool.cache_clear()
    assert turns[0].speaker == "S1"
    assert max(b - a for a, b in zip(ticks, ticks[1:])) < 1.0
