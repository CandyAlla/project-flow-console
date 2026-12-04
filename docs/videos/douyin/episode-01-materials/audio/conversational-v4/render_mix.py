#!/usr/bin/env python3
"""Reposition the original EP01 effects and mix the v4 narration, locally."""

from array import array
import importlib.util
import json
import math
from pathlib import Path
import struct
import wave

ROOT = Path(__file__).resolve().parent
RATE = 48_000
DURATION = 32.3
FRAMES = 1_550_400
TIMES = [89 / 30, 7.4, 11.3, 496 / 30, 838 / 30, 31.75]

spec = importlib.util.spec_from_file_location("ep01_original_sfx", ROOT.parent / "generate_sfx.py")
sfx = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sfx)


def save(name, pcm):
    with wave.open(str(ROOT / name), "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        wav.writeframes(pcm)


def levels(pcm):
    values = array("h", pcm)
    peak = max(map(abs, values)) / 32768
    rms = math.sqrt(sum((x / 32768) ** 2 for x in values) / len(values))
    return {
        "peak_dbfs": round(20 * math.log10(max(peak, 1e-12)), 3),
        "whole_track_rms_dbfs": round(20 * math.log10(max(rms, 1e-12)), 3),
        "clipped_samples": sum(abs(x) >= 32767 for x in values),
    }


def main():
    effects = bytearray(FRAMES * 4)
    manifest = []
    for index, (template, at) in enumerate(zip(sfx.EVENTS, TIMES)):
        event = dict(template, time=at)
        mono = sfx.synthesize(event["kind"], event["length"], 20261031 + index)
        gain = 10 ** (event["peak_dbfs"] / 20) / max(map(abs, mono))
        left = 1.0 - max(0.0, event["pan"])
        right = 1.0 + min(0.0, event["pan"])
        start = round(at * RATE)
        assert start + len(mono) <= FRAMES
        for offset, sample in enumerate(mono):
            a = round(sample * gain * left * 32767)
            b = round(sample * gain * right * 32767)
            struct.pack_into("<hh", effects, (start + offset) * 4, a, b)
        manifest.append({**event, "time": start / RATE, "end": (start + len(mono)) / RATE})

    with wave.open(str(ROOT / "narration.wav"), "rb") as wav:
        assert wav.getnchannels() == 2 and wav.getsampwidth() == 2
        assert wav.getframerate() == RATE and wav.getnframes() == FRAMES
        narration = wav.readframes(FRAMES)

    voice_values = array("h", narration)
    effect_values = array("h", effects)
    mixed_values = array("h")
    for voice, effect in zip(voice_values, effect_values):
        value = voice + effect
        assert -32767 < value < 32767, "Use gain reduction if this mix clips."
        mixed_values.append(value)
    mixed = mixed_values.tobytes()
    save("sfx.wav", effects)
    save("mix.wav", mixed)
    report = {
        "duration_seconds": DURATION,
        "sample_frames": FRAMES,
        "video_frames_30fps": 969,
        "sample_rate": RATE,
        "channels": 2,
        "bit_depth": 16,
        "mix_method": "Unity-gain PCM summation; narration unchanged, no normalization or limiter needed",
        "narration": levels(narration),
        "sfx": levels(effects),
        "mix": levels(mixed),
        "events": manifest,
    }
    (ROOT / "mix-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "events"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
