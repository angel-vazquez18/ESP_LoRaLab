"""Compare four bench WAVs. Usage: python analyze.py DIRECTORY (stdlib only)."""

import argparse
import hashlib
import json
import math
import struct
import wave
from pathlib import Path


RATE = 8000
FRAME = 160  # 20 ms observation every 10 ms
HOP = 80
NAMES = ("reference", "capture", "decoded", "return")
BANDS = [(150, 450), (450, 650), (650, 900), (900, 1100),
         (1100, 1450), (1450, 2000), (2000, 2650), (2650, 3550)]
HANN = [0.5 - 0.5 * math.cos(2 * math.pi * i / (FRAME - 1)) for i in range(FRAME)]
COEFFICIENTS = [[2 * math.cos(2 * math.pi * hz / RATE) for hz in range(lo, hi, 50)]
                for lo, hi in BANDS]


def read_clip(path):
    with wave.open(str(path), "rb") as w:
        if w.getparams()[:5] != (1, 2, RATE, 3 * RATE, "NONE"):
            raise ValueError(f"{path}: require exactly 3 s, mono PCM16, 8000 Hz, got {w.getparams()}")
        data = w.readframes(3 * RATE)
    return struct.unpack("<24000h", data), hashlib.sha256(data).hexdigest()


def dbfs(x):
    return round(20 * math.log10(x / 32768), 2) if x > 0 else None


def levels(x):
    mean = sum(x) / len(x)
    rms = math.sqrt(sum((s - mean) ** 2 for s in x) / len(x))
    peak = max(map(abs, x))
    return {"ac_rms": round(rms, 3), "ac_dbfs": dbfs(rms), "dc": round(mean, 3),
            "peak": peak, "peak_dbfs": dbfs(peak),
            "rail_samples": sum(s in (-32768, 32767) for s in x)}


def goertzel(x, coeff):
    a = b = 0.0
    for sample in x:
        a, b = sample + coeff * a - b, a
    return max(0.0, a * a + b * b - coeff * a * b)


def features(x):
    energy = []
    for start in range(0, len(x) - FRAME + 1, HOP):
        frame = x[start:start + FRAME]
        mean = sum(frame) / FRAME
        y = [(s - mean) * w for s, w in zip(frame, HANN)]
        energy.append([sum(goertzel(y, c) for c in band) for band in COEFFICIENTS])
    # Fourth roots of power compress loud transients while preserving pauses.
    tracks = [[sum(row) ** 0.25 for row in energy]]
    tracks.extend([[p ** 0.25 for p in powers] for powers in zip(*energy)])
    return tracks


def corr(a, b):
    n = len(a)
    sa, sb = sum(a), sum(b)
    va = sum(x * x for x in a) - sa * sa / n
    vb = sum(x * x for x in b) - sb * sb / n
    if va <= 1e-8 or vb <= 1e-8:
        return 0.0
    return (sum(x * y for x, y in zip(a, b)) - sa * sb / n) / math.sqrt(va * vb)


def compare(a, b, lo, hi):
    # Weight bands by reference modulation so a stationary hum has little influence.
    weights = []
    for t in a[1:]:
        m = sum(t) / len(t)
        weights.append(sum((v - m) ** 2 for v in t))
    total = sum(weights) or 1.0
    candidates = []
    for lag in range(lo, hi + 1):
        start_a, start_b = max(-lag, 0), max(lag, 0)
        n = min(len(a[0]) - start_a, len(b[0]) - start_b)
        scores = [corr(x[start_a:start_a+n], y[start_b:start_b+n]) for x, y in zip(a, b)]
        env = scores[0]
        bands = sum(w * c for w, c in zip(weights, scores[1:])) / total
        score = 0.35 * env + 0.65 * bands
        candidates.append((score, lag, n, env, bands, scores[1:]))
    score, lag, n, env, bands, band_corr = max(candidates, key=lambda r: (r[0], -abs(r[1])))
    background = sorted(r[0] for r in candidates if abs(r[1] - lag) >= 15)
    baseline = background[len(background) // 2] if background else None
    return {"lag_ms": lag * 10, "overlap_ms": (n - 1) * 10 + 20, "score": round(score, 3),
            "envelope_r": round(env, 3), "band_r": round(bands, 3),
            "per_band_r": [round(c, 3) for c in band_corr],
            "median_other_lag_score": round(baseline, 3) if baseline is not None else None,
            "search_boundary": lag in (lo, hi)}


def tone_bursts(tracks, offset_ms):
    """Compare energy in alternating tone bands through the observed part of the clip."""
    bursts = []
    for k in range(6):
        start_ms = 160 + k * 400 + offset_ms
        # Exclude the ramps and transition edges. Time is the FFT frame center.
        first = max(0, (start_ms + 40) // 10 - 1)
        last = min(len(tracks[0]), (start_ms + 360) // 10 - 1)
        if last - first < 10:
            continue
        low, high = [sum(t ** 4 for t in tracks[i][first:last]) for i in (3, 5)]
        wanted, other = (low, high) if k % 2 == 0 else (high, low)
        margin = 10 * math.log10((wanted + 1e-12) / (other + 1e-12))
        bursts.append({"index": k + 1, "expected_hz": 750 if k % 2 == 0 else 1250,
                       "margin_db": round(margin, 1), "observed_ms": (last - first) * 10})
    return {"observed": len(bursts), "dominant_by_3db": sum(b["margin_db"] >= 3 for b in bursts),
            "bursts": bursts}


def analyze(clips):
    tracks = {key: features(value) for key, value in clips.items()}
    stats = {key: levels(value) for key, value in clips.items()}
    ref_tones = tone_bursts(tracks["reference"], 0)
    is_tone = all(b["margin_db"] > 12 for b in ref_tones["bursts"])
    output = {"format": "8000 Hz mono signed PCM16, 24000 samples",
              "stimulus": "alternating tones" if is_tone else "speech or other audio",
              "levels": stats, "pairs": {}, "bands_hz": BANDS,
              "method": "20 ms Hann windows every 10 ms. Pearson correlation of fourth-root power, 35% speech-band envelope and 65% modulation-weighted bands. Positive lag means the second clip is later. Only overlapping audio is scored.",
              "interpretation": "Heuristic similarity only. A score >=0.55 with band correlation >=0.45 suggests strong tracking. 0.30-0.55 is tentative. Inspect levels, clipping, lag and the observed overlap. Similarity alone cannot establish speech intelligibility, radio transport, cryptographic integrity or mechanical switch operation."}
    if is_tone:
        output["tone_pattern"] = {"reference": ref_tones}
    offset = 0
    chain = []
    if "capture" in clips:
        chain.append(("reference", "capture", -60, 110))
    if "decoded" in clips:
        chain.append(("capture" if "capture" in clips else "reference", "decoded", -20, 20))
    if "return" in clips:
        chain.append(("decoded", "return", -20, 120))
    for a, b, lo, hi in chain:
        pair = compare(tracks[a], tracks[b], lo, hi)
        offset += pair["lag_ms"]
        if min(stats[a]["ac_rms"], stats[b]["ac_rms"]) < 1:
            verdict = "insufficient AC level"
        elif pair["score"] >= 0.55 and pair["band_r"] >= 0.45:
            verdict = "strong tracking"
        elif pair["score"] >= 0.30:
            verdict = "tentative tracking"
        else:
            verdict = "weak or absent tracking"
        pair["assessment"] = verdict
        output["pairs"][f"{a}_to_{b}"] = pair
        if is_tone:
            output["tone_pattern"][b] = tone_bursts(tracks[b], offset)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    directory = parser.parse_args().directory
    clips, digests = {}, {}
    for key in NAMES:
        if key != "reference" and not (directory / f"{key}.wav").exists():
            continue
        clips[key], digests[key] = read_clip(directory / f"{key}.wav")
    if len(clips) < 2 or ("return" in clips and "decoded" not in clips):
        parser.error("Need a capture or decoded recording alongside reference.wav")
    result = analyze(clips)
    result["pcm_sha256"] = digests
    (directory / "analysis.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n",
                                             encoding="utf-8")
    print(result["stimulus"])
    for name, s in result["levels"].items():
        print(f"{name:10s} AC {s['ac_dbfs']} dBFS, peak {s['peak']}, DC {s['dc']}, rail samples {s['rail_samples']}")
    for name, p in result["pairs"].items():
        print(f"{name:22s} score {p['score']:.3f}, bands {p['band_r']:.3f}, envelope {p['envelope_r']:.3f}, "
              f"lag {p['lag_ms']:+d} ms, overlap {p['overlap_ms']} ms, {p['assessment']}"
              + (" (lag at search boundary)" if p["search_boundary"] else ""))
    for name, t in result.get("tone_pattern", {}).items():
        print(f"{name:10s} expected tone dominant by >=3 dB in {t['dominant_by_3db']}/{t['observed']} observable bursts")
    print(result["interpretation"])


if __name__ == "__main__":
    main()
