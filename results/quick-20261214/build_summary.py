"""Build summary.csv from the saved quick-check runs in this folder (no ports, no network
except the codec operation detail, which is cached in codec_operation.json)."""

import csv
import json
from pathlib import Path

HERE = Path(__file__).parent
ROWS = []


def runs(name):
    for path in sorted((HERE / name).glob("*.json")):
        run = json.loads(path.read_text())
        if "cases" in run and run["status"] != "failed":
            yield run


def row(metric, procedure, run, case, condition, result, **values):
    ROWS.append({"metric": metric, "procedure": procedure, "run_id": run["id"],
                 "case_id": case["id"], "condition": condition, "assessment": case["assessment"],
                 "result": result, **values})


for run in runs("SEC-04"):
    for c in run["cases"]:
        d = c["measurements"]["distributions"]
        row("encryption", "SEC-04", run, c, f"AES-128-GCM {c['message_bytes']} B on node A",
            f"{c['iterations']} iterations",
            encrypt_median_us=d["encrypt"]["median_us"], encrypt_p95_us=d["encrypt"]["p95_us"],
            decrypt_median_us=d["decrypt"]["median_us"], decrypt_p95_us=d["decrypt"]["p95_us"])

codec = json.loads((HERE / "VOICE-01" / "codec_operation.json").read_text())["codec_operations"]
for run in runs("VOICE-01"):
    c = run["cases"][0]
    m = c["measurements"]["codec_manifests"]
    enc, dec = codec["encode"]["result"], codec["decode"]["result"]
    row("compression", "VOICE-01 C3", run, c, "Codec 2 3200 on node A, 3.000 s reference",
        f"{m['source']['length_bytes']} B PCM -> {m['encoded']['length_bytes']} B "
        f"({m['source']['length_bytes'] / m['encoded']['length_bytes']:.0f}:1), "
        f"{enc['frame_count']} frames, decoded {m['decoded']['length_bytes']} B",
        encode_codec_us=enc["codec_us"], decode_codec_us=dec["codec_us"],
        encode_operation_us=enc["duration_us"], decode_operation_us=dec["duration_us"])

for run in runs("MEM-01"):
    for c in run["cases"]:
        o = c["measurements"]["A"]["observed"]
        row("memory", "MEM-01 C3", run, c, f"voice stage {c['variant']} on node A",
            "; ".join(c["measurements"]["A"]["reasons"]) or "consistent",
            internal_min_free_bytes=o["internal"]["sampled_min_free_bytes"],
            internal_max_requested_bytes=o["internal"]["sampled_max_known_requested_bytes"],
            psram_max_requested_bytes=o["psram"]["sampled_max_known_requested_bytes"])

FACTOR = {"spreading_factor": "SF{}", "bandwidth_hz": "{} Hz", "coding_rate_denominator": "CR 4/{}",
          "tx_power_dbm": "{} dBm"}
for name in ("RF-01", "RF-02", "RF-03", "RF-04", "RF-04-4ft"):
    for run in runs(name):
        for c in run["cases"]:
            m = c["measurements"]
            s = m["sampled_distributions"]
            spacing = ", nodes 4 ft apart" if name.endswith("4ft") else ", original close spacing"
            row("rf", name, run, c, FACTOR[c["factor"]].format(c["value"]) + ", 64 B, A->B" + spacing,
                f"{m['delivered_messages']}/{m['requested_messages']} delivered",
                rssi_dbm_median=s["rssi_dbm"]["median"], rssi_dbm_min=s["rssi_dbm"]["min"],
                snr_db_median=s["snr_db"]["median"], frame_bytes=s["frame_bytes"]["median"],
                modeled_airtime_us=s["predicted_airtime_us"]["median"],
                measured_tx_us=s["tx_command_to_done_us"]["median"],
                tx_residual_us=s["tx_model_residual_us"]["median"],
                goodput_bps=round(m["goodput_bps"], 1))

for run in runs("SEC-01"):
    for c in run["cases"]:
        m = c["measurements"]
        row("encryption_rf", "SEC-01", run, c,
            f"{c['message_bytes']} B, {c['security']}, {c['fragment_count']} fragment(s), A->B",
            f"{m['verified_messages']}/{m['requested_messages']} verified")

for run in runs("SEC-02"):
    for c in run["cases"]:
        row("tamper", "SEC-02", run, c, f"{c['variant']} altered after protection, A->B",
            "rejected at authentication; matched controls delivered"
            if c["assessment"] == "pass" else c.get("reason"))

for run in runs("PKT-01"):
    for c in run["cases"]:
        p = c["measurements"]["packet_reassembly"]
        row("message_size", "PKT-01", run, c,
            f"{c['message_bytes']} B in {c['fragment_count']} fragment(s), A->B",
            f"{p['coverage']['verified_deliveries']}/{p['coverage']['planned_members']} exact",
            reassembly_median_us=p["receiver_duration"]["median_us"],
            goodput_bps=round(p.get("sender_goodput", {}).get("bits_per_second") or 0, 1) or None)

for run in runs("PKT-02"):
    for c in run["cases"]:
        row("reconstruction", "PKT-02", run, c,
            f"1200 B, 64 B fragments, {c['variant']} on message {c['target_ordinal']}, GCM",
            ", ".join(c["measurements"]["message_outcomes"]))

for run in runs("PKT-03"):
    for c in run["cases"]:
        members = c["measurements"]["members"]
        target = next((x for x in members if x["targeted_drop"]), members[0])["metrics"]
        row("ack_retry", "PKT-03", run, c, f"321 B, {c['variant']}, GCM",
            ", ".join(c["measurements"]["message_outcomes"]),
            data_attempts=target["data_attempts"], data_retries=target["data_retries"],
            ack_timeouts=target["ack_timeouts"],
            sender_decision_us=target["sender_decision_duration_us"],
            goodput_bps=round(target["goodput_bps"], 1))

for run in runs("MODEL-01"):
    if run["cases"][0]["group"] == "C1":
        cases = run["cases"]
        worst = max(abs(c["measurements"]["calculated_airtime_us"]
                        - c["measurements"]["reference_airtime_us"]) for c in cases)
        row("airtime", "MODEL-01 C1", run, cases[0], f"{len(cases)} reference vectors",
            f"{sum(c['assessment'] == 'pass' for c in cases)}/{len(cases)} pass, "
            f"max residual {worst} us")
        continue
    for c in run["cases"]:
        m = c["measurements"]
        row("airtime", "MODEL-01 C2", run, c, f"{c['variant']}, A->B",
            f"{m['sample_count']} samples", modeled_airtime_us=m["reference_airtime_us"],
            tx_residual_us=m["residual_us_median"])

for run in runs("TIME-01"):
    for c in run["cases"]:
        g = c["measurements"]["requester_rtt_groups"][0]
        row("delay", "TIME-01", run, c, f"{c['message_bytes']} B, {c['security']}, A requests",
            f"{c['measurements']['verified_echoes']}/{c['measurements']['requested_echoes']} echoes",
            rtt_median_us=g["median_us"], rtt_p95_us=g["p95_us"])

fields = []
for r in ROWS:
    fields += [k for k in r if k not in fields]
with open(HERE / "summary.csv", "w", newline="") as f:
    writer = csv.DictWriter(f, fields)
    writer.writeheader()
    writer.writerows(ROWS)
print(len(ROWS), "rows")
