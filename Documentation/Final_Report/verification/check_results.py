"""Recheck the report against the saved results. No hardware or network access.

Run from any directory with Python 3.10+. For a standalone report bundle,
pass --repo PATH to a checkout with the results used in the report.
"""

import argparse
import csv
import json
from collections import Counter
from pathlib import Path
from statistics import mean, median, stdev


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def table(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def cases(folder, mode="hardware", status="completed"):
    runs = [read_json(p) for p in folder.glob("????????-*.json")]
    run, = [r for r in runs if r["mode"] == mode and r["status"] == status]
    assert not run["hardware_validated"] and not run["full_procedure_passed"]
    return run["cases"]


def campaign(folder):
    plan = read_json(folder / "IF-01/plan.json")["cases"]
    done = cases(folder / "IF-01")
    assert len(plan) == 146 and len(done) == 140
    assert all(c["assessment"] == "pass" for c in done)
    omitted = {c["id"] for c in plan} - {c["id"] for c in done}
    assert len(omitted) == 6 and all(s.endswith("-C5-stale_boot") for s in omitted)
    earlier, = (folder.parent / "procedures/if-01-c6-health-silence").glob("*/summary.json")
    before = read_json(earlier)["rows"]
    assert len(before) == 6 and all(r["detection_met"] and not r["same_boot"] for r in before)
    assert sum(c["variant"] == "health_silence" for c in done) == 6
    batch = cases(folder / "IF-02", status="cancelled")
    assert Counter(c["status"] for c in batch) == dict(completed=2, cancelled=1, skipped=27)
    assert [round(c["measurements"]["goodput_bps"], 2) for c in batch[:2]] == [127.62, 119.59]
    for c in batch[:2]:
        assert c["assessment"] == "pass" and c["direction"] == "A_TO_B"
        assert c["measurements"]["verified_messages"] == c["message_count"] == 100
        assert c["message_bytes"] == 64
    print("IF-01: 140 passed, 6 omitted. IF-02: 2 x 100 verified, then stopped.")


def quick(folder):
    rows = table(folder / "summary.csv")
    assert Counter(r["assessment"] for r in rows) == {"pass": 50, "inconclusive": 1}
    assert [r["case_id"] for r in rows if r["assessment"] != "pass"] == ["MEM-01-004-C3-decode"]
    assert [int(r["internal_min_free_bytes"]) for r in rows
            if r["metric"] == "memory" and r["assessment"] == "pass"] == [265923, 236951, 257827]
    faults = [r for r in rows if r["procedure"] == "SEC-02"]
    assert len(faults) == 2 and all("rejected at authentication" in r["result"] for r in faults)
    assert all("matched controls delivered" in r["result"] for r in faults)
    assert [float(r["goodput_bps"]) for r in rows if r["procedure"] == "PKT-01"] == [
        78.2, 3810.3, 2597.2, 2861.0, 3168.8]
    rf = [c for name in ("RF-01", "RF-02", "RF-03", "RF-04", "RF-04-4ft")
          for c in cases(folder / name)]
    assert len(rf) == 17 and all(c["direction"] == "A_TO_B" and c["message_bytes"] == 64
                                and c["measurements"]["delivered_messages"] == c["message_count"] == 5
                                for c in rf)
    echo = [c["measurements"]["requester_rtt_groups"][0] for c in cases(folder / "TIME-01")]
    assert all(g["n"] == 5 and median(g["samples_us"]) == g["median_us"] for g in echo)
    assert [g["median_us"] for g in echo] == [455767, 505843, 805094]
    assert echo[1]["median_us"] - echo[0]["median_us"] == 50076
    crypto = {}
    for c in cases(folder / "SEC-04"):
        d = c["measurements"]["distributions"]
        assert d["encrypt"]["n"] == d["decrypt"]["n"] == 100
        crypto[c["message_bytes"]] = tuple(d[k][s] for k in ("encrypt", "decrypt")
                                            for s in ("median_us", "p95_us"))
    assert crypto == {16: (146, 506, 159, 514), 64: (178, 543, 192, 553),
                      160: (278, 796, 296.5, 826), 199: (297, 816, 315, 832)}
    data = {}
    for c in cases(folder / "PKT-01"):
        m = c["measurements"]
        assert m["verified_messages"] == m["requested_messages"] == 5
        data[c["message_bytes"]] = median(m["packet_reassembly"]["receiver_duration"]["samples_us"])
    assert data == {1: 1848, 160: 2100, 161: 171892, 321: 583555, 1200: 2694086}
    keys = ("delivered_messages", "data_attempts", "data_retries", "ack_timeouts",
            "sender_decision_duration_us")
    # The published summary uses the first intact control and each targeted drop.
    members = [c["measurements"]["members"] for c in cases(folder / "PKT-03")]
    selected = [next((t for t in group if t["targeted_drop"]), group[0]) for group in members]
    assert [t["ordinal"] for t in selected] == [1, 3, 3]
    assert [tuple(t["metrics"][k] for k in keys) for t in selected] == [
        (1, 3, 0, 0, 1467705), (0, 3, 0, 0, 983008), (1, 4, 1, 1, 2104560)]
    vectors = [c["measurements"] for c in cases(folder / "MODEL-01", "numerical")]
    assert len(vectors) == 90 and all(v["reference_airtime_us"] == v["calculated_airtime_us"]
                                      and v["reference_ldro"] == v["calculated_ldro"] for v in vectors)
    measured = [c["measurements"] for c in cases(folder / "MODEL-01")]
    assert all(m["sample_count"] == 5 for m in measured)
    assert [m["residual_us_median"] for m in measured] == [14649, 28594, 10354, 19924]
    print("Quick checks: 51 summary rows, 85/85 RF deliveries. RTT, AES-GCM, packets and model verified.")


def audio(results):
    voice = results / "quick-20261214/VOICE-01"
    m = cases(voice)[0]["measurements"]
    clips = m["codec_manifests"]
    assert [clips[k]["length_bytes"] for k in ("source", "encoded", "decoded")] == [48000, 1200, 48000]
    assert clips["encoded"]["frame_count"] == 150 and m["physical_listening"] == "pending"
    operation = read_json(voice / "codec_operation.json")
    ops = operation["codec_operations"]
    assert [(ops[k]["result"]["codec_us"], ops[k]["result"]["duration_us"])
            for k in ("encode", "decode")] == [(1398446, 5029250), (1425362, 5031816)]
    play = operation["playback_observations"][0]["node_result"]["result"]
    assert play["dma_completed"] and play["samples_completed"] == 24000 and play["underflows"] == 0
    assert play["duration_us"] == 3168173
    decoded = operation["clip"]
    assert decoded["pcm_sha256"] == ops["decode"]["result"]["artifact"]["sha256"]
    assert decoded["pcm_sha256"] != clips["source"]["sha256"]
    assert len(decoded["waveform"]) == 128 and decoded["peak_abs"] == 10680
    assert round(decoded["rms"]) == 1059 and decoded["clipped_samples"] == 0
    assert read_json(next(voice.glob("a24616b8-*.json")))["status"] == "failed"
    host = table(results / "codec2/host_timing.csv")
    for action in ("encode", "decode"):
        hashes = [r["output_sha256"] for r in host if r["operation"] == action]
        assert len(hashes) == 21 and len(set(hashes)) == 1
    trials = table(results / "lpcm/trials.csv")
    assert [t["mode"] for t in trials] == ["PLAIN"] * 10 + ["GCM"] * 10
    assert all(t["source_pcm_sha256"] == t["tx_pcm_sha256"] == t["rx_pcm_sha256"]
               and t["assessment"] == "pass" and t["rx_pcm_bytes"] == "48000" for t in trials)
    assert trials[0]["source_pcm_sha256"] != clips["source"]["sha256"]
    assert trials[0]["source_pcm_sha256"] == read_json(
        results / "codec2/measurement.json")["measurements"][0]["sha256"]
    for group, expected in [(trials[:10], (29.461, 29.318, 16)), (trials[10:], (29.537, 29.295, 14))]:
        assert sorted(Counter(t["tx_device_id"] for t in group).values()) == [5, 5]
        sd = stdev(float(t['sender_transaction_s']) for t in group)
        assert round(sd, 3) == (0.749 if expected[0] == 29.461 else 0.902)
        times = [round(mean(float(t[k]) for t in group), 3)
                 for k in ("sender_transaction_s", "receiver_data_span_s")]
        assert (*times, sum(int(t["retries"]) for t in group)) == expected
    print("Local codec: 40:1, zero playback underflows, listening pending. Archived LPCM: 20/20 exact.")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O so verification assertions are enabled.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[3])
    results = parser.parse_args().repo / "results"
    ledger = table(results / "procedures/procedure-coverage.csv")
    active = [r for r in ledger if r["scope"] == "in_scope"]
    assert len(ledger) == 23 and len(active) == 22
    assert all(r["physical_qualification"] == "open" for r in active)
    old = table(results / "archived-v42/protected-rf.csv")
    assert [float(r["receiver_rssi_dbm"]) for r in old] == [-105, -19, -19, -105]
    assert all(r["source_recovered_equal"] == "True" for r in old)
    campaign(results / "campaign-20261214")
    quick(results / "quick-20261214")
    audio(results)
