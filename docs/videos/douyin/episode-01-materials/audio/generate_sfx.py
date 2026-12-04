#!/usr/bin/env python3
"""Generate the original, sparse EP01 sound effects using only Python stdlib.

No downloaded samples, music, or voice audio are used. Edit EVENTS and DURATION
if the narration timing changes, then rerun this file from any directory.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import random
import struct
import wave

RATE = 48_000
DURATION = 46.7
OUTPUT = Path(__file__).resolve().parent
EVENTS = [
    {"time": 4.9, "length": 0.12, "kind": "pop", "peak_dbfs": -29.0,
     "pan": 0.0, "label": "需求数量出现：轻柔低音提示"},
    {"time": 10.4, "length": 0.085, "kind": "tick", "peak_dbfs": -30.0,
     "pan": -0.06, "label": "四步流程开始点亮：短促圆润轻点"},
    {"time": 14.9, "length": 0.24, "kind": "paper", "peak_dbfs": -28.5,
     "pan": 0.06, "label": "开始切换任务：柔和翻页声"},
    {"time": 23.0, "length": 0.29, "kind": "reveal", "peak_dbfs": -28.0,
     "pan": 0.0, "label": "产品界面入场：轻微空气转场"},
    {"time": 39.4, "length": 0.14, "kind": "pop", "peak_dbfs": -29.0,
     "pan": 0.0, "label": "关注页出现：轻柔短提示"},
    {"time": 46.05, "length": 0.5, "kind": "end", "peak_dbfs": -27.0,
     "pan": 0.0, "label": "预留尾停：温和单次收尾提示"},
]


def synthesize(kind: str, duration: float, seed: int) -> list[float]:
    """Smooth envelopes and limited harmonics avoid clicky/sharp transients."""
    rng = random.Random(seed)
    samples = []
    low = slow = 0.0
    count = round(duration * RATE)
    for i in range(count):
        t = i / RATE
        x = i / max(1, count - 1)
        env = math.sin(math.pi * x) ** 2  # Zero-valued start/end; no abrupt cut.
        noise = rng.uniform(-1, 1)
        low += 0.12 * (noise - low)
        slow += 0.012 * (low - slow)
        band = low - slow
        if kind == "pop":
            phase = 2 * math.pi * (420 * t - 110 * t * t / (2 * duration))
            sample = env * math.exp(-2.5 * x) * (math.sin(phase) + 0.06 * band)
        elif kind == "tick":
            sample = env * math.exp(-3 * x) * (
                math.sin(2 * math.pi * 690 * t)
                + 0.16 * math.sin(2 * math.pi * 1035 * t)
            )
        elif kind == "paper":
            flutter = 0.82 + 0.18 * math.sin(2 * math.pi * 19 * t)
            sample = env * flutter * band
        elif kind == "reveal":
            phase = 2 * math.pi * (290 * t + 170 * t * t / (2 * duration))
            sample = env * (0.75 * band + 0.12 * math.sin(phase))
        elif kind == "end":
            sample = env * math.exp(-2.4 * x) * (
                math.sin(2 * math.pi * 440 * t)
                + 0.20 * math.sin(2 * math.pi * 660 * t)
            )
        else:
            raise ValueError(kind)
        samples.append(sample)
    return samples


def db(value: float) -> float:
    return round(20 * math.log10(max(value, 1e-12)), 2)


def main() -> None:
    frame_count = round(DURATION * RATE)
    # Sparse, non-overlapping effects; untouched samples remain exact silence.
    pcm = bytearray(frame_count * 4)
    report = []
    previous_end = 0.0
    overall_peak = 0
    for index, event in enumerate(EVENTS):
        start = round(event["time"] * RATE)
        mono = synthesize(event["kind"], event["length"], 20261031 + index)
        assert event["time"] >= previous_end, "Overlapping effects need a mixer."
        assert start + len(mono) <= frame_count
        previous_end = event["time"] + event["length"]
        peak = max(map(abs, mono))
        gain = 10 ** (event["peak_dbfs"] / 20) / peak
        left = 1.0 - max(0.0, event["pan"])
        right = 1.0 + min(0.0, event["pan"])
        event_peak = 0
        energy = 0.0
        for offset, sample in enumerate(mono):
            a = round(sample * gain * left * 32767)
            b = round(sample * gain * right * 32767)
            assert abs(a) < 32767 and abs(b) < 32767
            struct.pack_into("<hh", pcm, (start + offset) * 4, a, b)
            event_peak = max(event_peak, abs(a), abs(b))
            energy += (a / 32768) ** 2 + (b / 32768) ** 2
        overall_peak = max(overall_peak, event_peak)
        report.append({
            **event,
            "end": round(event["time"] + event["length"], 3),
            "measured_peak_dbfs": db(event_peak / 32768),
            "active_rms_dbfs": db(math.sqrt(energy / (2 * len(mono)))),
        })
    target = OUTPUT / "episode-01-sfx-natural-v2.wav"
    with wave.open(str(target), "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        wav.writeframes(pcm)
    details = {
        "file": target.name,
        "source": "Original local mathematical synthesis; no external samples",
        "alignment": "natural-v2 estimated timeline; narration mix not yet auditioned",
        "duration_seconds": DURATION,
        "sample_rate": RATE,
        "channels": 2,
        "bit_depth": 16,
        "frames": frame_count,
        "peak_dbfs": db(overall_peak / 32768),
        "events": report,
    }
    (OUTPUT / "sfx-manifest.json").write_text(
        json.dumps(details, ensure_ascii=False, indent=2) + "\n"
    )
    print(json.dumps({k: v for k, v in details.items() if k != "events"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
