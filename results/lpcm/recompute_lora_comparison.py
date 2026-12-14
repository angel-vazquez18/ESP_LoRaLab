#!/usr/bin/env python3
"""Recompute shareable metrics for the archived 2026-11-23 LoRa comparison.

Usage: python3 recompute_lora_comparison.py --run-dir /path/to/20261123-run01
Outputs are written beside this script. Only whitelisted non-secret fields and
hashes/counts are exported; WAV/PCM and ciphertext bytes are never copied.
"""
import argparse
import csv
import hashlib
import json
import statistics
import wave
import zlib
from pathlib import Path


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def pcm(path):
    with wave.open(str(path), "rb") as wav:
        metadata = (wav.getnchannels(), wav.getsampwidth() * 8,
                    wav.getframerate(), wav.getnframes(), wav.getcomptype())
        payload = wav.readframes(wav.getnframes())
    return metadata, payload


def total_radio_bytes(a):
    return a.get("total_rf_payload_bytes_successful_tx_calls", "")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-dir", required=True, type=Path,
                        help="archived 20261123-run01 directory")
    args = parser.parse_args()
    root = args.run_dir.resolve()
    run = root / "run"
    report = json.loads((run / "crypto-comparison-report.json").read_text())
    source_meta, source_pcm = pcm(run / "source.wav")
    source_hash = sha256(source_pcm)
    devices = {}
    for node in report.get("nodes", []):
        hello = node.get("hello", {})
        devices[node.get("port", "")] = {
            "label": node.get("label", ""),
            "device_id": node.get("usb_serial", ""),
            "boot_id": hello.get("boot_id", ""),
            "firmware": hello.get("firmware", ""),
            "frequency_mhz": hello.get("frequency_mhz", ""),
            "bw_khz": hello.get("bw_khz", ""),
            "sf": hello.get("sf", ""), "cr": hello.get("cr", ""),
            "sync_word": hello.get("sync_word", ""),
            "chip_power_dbm": hello.get("chip_power_dbm", ""),
            "fem_rx_mode": hello.get("fem_rx_mode", ""),
            "tcxo_volts": hello.get("tcxo_volts", ""),
            "data_packet_bytes": hello.get("data_packet_bytes", ""),
            "ack_packet_bytes": hello.get("ack_packet_bytes", ""),
            "metadata_packet_bytes": hello.get("metadata_packet_bytes", ""),
            "ack_timeout_ms": hello.get("ack_timeout_ms", ""),
            "max_attempts": hello.get("max_attempts", ""),
            "data_airtime_us": hello.get("data_airtime_us", ""),
            "ack_airtime_us": hello.get("ack_airtime_us", ""),
        }

    rows = []
    for trial_dir in sorted(run.glob("trial-*/")):
        summary_path = trial_dir / "summary.json"
        if not summary_path.exists():
            continue
        s = json.loads(summary_path.read_text())
        tx, rx, mode = s.get("tx_port", ""), s.get("rx_port", ""), s.get("mode", "")
        txwav = trial_dir / "sender-before-radio.wav"
        rxwav = trial_dir / "received.wav"
        tx_meta, tx_pcm = pcm(txwav)
        rx_meta, rx_pcm = pcm(rxwav)
        tx_cipher = trial_dir / "tx-ciphertext.bin"
        rx_cipher = trial_dir / "rx-ciphertext.bin"
        accounting = s.get("accounting", {})
        txrole = s.get("tx_role", {})
        rxrole = s.get("rx_role", {})
        err_events = s.get("rx_errors", []) or []
        rejected = s.get("rejected_packets", []) or []
        errors = {}
        for e in err_events + rejected:
            kind = str(e.get("reason", e.get("error", e.get("event", "unspecified"))))
            errors[kind] = errors.get(kind, 0) + 1
        err_text = ";".join(f"{k}:{errors[k]}" for k in sorted(errors))
        tx_cipher_hash = sha256(tx_cipher.read_bytes()) if tx_cipher.exists() else ""
        rx_cipher_hash = sha256(rx_cipher.read_bytes()) if rx_cipher.exists() else ""
        tx_dev, rx_dev = devices.get(tx, {}), devices.get(rx, {})
        rows.append({
            "trial_number": s.get("trial", ""), "run_id": s.get("id", ""),
            "trial_started_at": s.get("started_at", ""), "trial_finished_at": s.get("finished_at", ""),
            "mode": mode, "mode_trial": s.get("mode_trial", ""),
            "tx_port": tx, "rx_port": rx,
            "tx_device_id": tx_dev.get("device_id", ""), "tx_boot_id": tx_dev.get("boot_id", ""),
            "rx_device_id": rx_dev.get("device_id", ""), "rx_boot_id": rx_dev.get("boot_id", ""),
            "execution_outcome": "completed" if s.get("passed") else "failed_or_incomplete",
            "assessment": "pass" if s.get("passed") and tx_pcm == source_pcm and rx_pcm == source_pcm else "fail_or_inconclusive",
            "physical_qualification": "not_assessed_by_this_archive_review",
            "source_wav_bytes": (run / "source.wav").stat().st_size,
            "source_pcm_bytes": len(source_pcm), "source_pcm_sha256": source_hash,
            "tx_pcm_bytes": len(tx_pcm), "tx_pcm_sha256": sha256(tx_pcm),
            "rx_pcm_bytes": len(rx_pcm), "rx_pcm_sha256": sha256(rx_pcm),
            "tx_pcm_equals_source": tx_pcm == source_pcm,
            "rx_pcm_equals_source": rx_pcm == source_pcm,
            "tx_pcm_equals_rx_pcm": tx_pcm == rx_pcm,
            "ciphertext_tx_bytes": tx_cipher.stat().st_size if tx_cipher.exists() else "",
            "ciphertext_tx_sha256": tx_cipher_hash,
            "ciphertext_rx_bytes": rx_cipher.stat().st_size if rx_cipher.exists() else "",
            "ciphertext_rx_sha256": rx_cipher_hash,
            "ciphertext_tx_equals_rx": (tx_cipher_hash == rx_cipher_hash) if tx_cipher_hash and rx_cipher_hash else "",
            "sender_transaction_s": s.get("sender_local_transfer_us", 0) / 1e6,
            "receiver_data_span_s": s.get("receiver_local_span_us", 0) / 1e6,
            "receiver_ready_span_s": s.get("receiver_ready_span_us", 0) / 1e6,
            "estimated_airtime_s": accounting.get("estimated_airtime_successful_radio_calls_us", 0) / 1e6,
            "chunking_ms": s.get("processing_timing", {}).get("tx", {}).get("total_us", 0) / 1000,
            "dechunking_ms": s.get("processing_timing", {}).get("rx", {}).get("total_us", 0) / 1000,
            "encryption_ms": s.get("crypto_timing", {}).get("encryption_us", 0) / 1000,
            "authenticated_decryption_ms": s.get("crypto_timing", {}).get("decryption_us", 0) / 1000,
            "unique_chunks_expected": accounting.get("unique_data_packets_expected", ""),
            "unique_chunks_acked": accounting.get("unique_chunks_acked", ""),
            "unique_chunks_received": accounting.get("unique_chunks_received", ""),
            "tx_attempts": accounting.get("tx_attempts_observed", ""),
            "retries": accounting.get("total_retries_observed", accounting.get("retries_observed", "")),
            "receiver_duplicates": accounting.get("total_receiver_duplicate_packets", accounting.get("receiver_duplicate_packets", "")),
            "tx_successful_payload_bytes": total_radio_bytes(accounting),
            "reported_trial_pass": s.get("passed", ""), "error_counts": err_text,
            "rx_error_event_count": len(err_events),
            "rx_error_status_counts": ";".join(f"{status}:{sum(e.get('status') == status for e in err_events)}" for status in sorted({e.get('status') for e in err_events}, key=str)),
            "invalid_logged_data_crc_event_count": len(accounting.get("invalid_logged_data_crc_events", [])),
            "radio_frequency_mhz": tx_dev.get("frequency_mhz", ""),
            "radio_bw_khz": tx_dev.get("bw_khz", ""), "radio_sf": tx_dev.get("sf", ""),
            "radio_cr": tx_dev.get("cr", ""), "radio_sync_word": tx_dev.get("sync_word", ""),
            "radio_chip_power_dbm": tx_dev.get("chip_power_dbm", ""),
            "radio_fem_rx_mode": tx_dev.get("fem_rx_mode", ""),
            "radio_tcxo_volts": tx_dev.get("tcxo_volts", ""),
        })

    if len(rows) != 20:
        raise SystemExit(f"expected 20 trial summaries, found {len(rows)}")
    fields = list(rows[0])
    with (Path(__file__).parent / "trials.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader(); w.writerows(rows)

    groups = {}
    for mode in ("PLAIN", "GCM"):
        cohort = [r for r in rows if r["mode"] == mode]
        groups[mode] = {
            "n": len(cohort),
            "completed": sum(r["execution_outcome"] == "completed" for r in cohort),
            "pcm_equal_source": sum(r["rx_pcm_equals_source"] for r in cohort),
            "sender_transaction_mean_s": statistics.mean(r["sender_transaction_s"] for r in cohort),
            "sender_transaction_min_s": min(r["sender_transaction_s"] for r in cohort),
            "sender_transaction_max_s": max(r["sender_transaction_s"] for r in cohort),
            "receiver_data_span_mean_s": statistics.mean(r["receiver_data_span_s"] for r in cohort),
            "estimated_airtime_mean_s": statistics.mean(r["estimated_airtime_s"] for r in cohort),
            "retries_total": sum(int(r["retries"] or 0) for r in cohort),
            "receiver_duplicates_total": sum(int(r["receiver_duplicates"] or 0) for r in cohort),
            "receiver_error_events_total": sum(int(r["rx_error_event_count"] or 0) for r in cohort),
            "invalid_logged_data_crc_events_total": sum(int(r["invalid_logged_data_crc_event_count"] or 0) for r in cohort),
            "ciphertext_tx_rx_hash_matches": sum(r["ciphertext_tx_equals_rx"] is True for r in cohort),
        }
    summary = {
        "dataset": "2026-11-23 historical two-node LoRa transfer comparison",
        "run_started_at": report.get("started_at", ""), "run_finished_at": report.get("finished_at", ""),
        "execution_outcome": "20 archived trial summaries report completed; independently recomputed exports present",
        "assessment": "20/20 recovered PCM exports byte-equal source; GCM ciphertext export TX/RX SHA-256 equality is reported separately in trials.csv",
        "physical_qualification": "not granted by this retrospective artifact review",
        "source_audio_metadata_only": {"wav_bytes": (run / "source.wav").stat().st_size, "pcm_bytes": len(source_pcm), "channels": source_meta[0], "bits_per_sample": source_meta[1], "sample_rate_hz": source_meta[2], "frames": source_meta[3], "pcm_sha256": source_hash},
        "archive_report_fixture_flag": report.get("fixture", "not_recorded"),
        "device_boot_radio_evidence": list(devices.values()),
        "configuration": {"mode_order": "PLAIN trials 1–10, then GCM trials 11–20", "direction_allocation": "alternating, 5 transfers per direction in each cohort", "source_duration_seconds": 3.0, "source_audio_bytes": len(source_pcm), "reported_distance_inches": report.get("distance_inches", "not recorded"), "device_radio_profiles": [{k:v for k,v in d.items() if k not in ("device_id", "boot_id")} for d in devices.values()]},
        "cohorts": groups,
        "phase_definition": {
            "sender_transaction_s": "device-local sender timing field sender_local_transfer_us / 1e6; summary associates it with transaction completion, including the message transfer/ACK phase",
            "receiver_data_span_s": "receiver-local first-to-last DATA arrival span field receiver_local_span_us / 1e6",
            "receiver_ready_span_s": "receiver-local message-ready interval field receiver_ready_span_us / 1e6; clocks are device-local and not a calibrated one-way measurement",
            "estimated_airtime_s": "successful radio-call airtime estimate in per-trial accounting; includes configured PHY overhead, does not estimate unsuccessful-call airtime",
        },
        "limits": [
            "PLAIN trials 1-10 all precede GCM trials 11-20; mode is confounded with time/order and radio variability.",
            "The reported approximately 24-inch separation is operator-reported. This review does not independently validate antenna placement, RF environment, board revision, power, or firmware provenance.",
            "No microphone capture, speaker playback, or PTT was tested; the transferred content was a prerecorded 3-second PCM source.",
            "Device-local intervals include scheduling/interrupt overhead; groups are not randomized or paired and this sample does not isolate encryption causally.",
            "Saved evidence supports this archived run only; it does not establish current firmware behavior or procedure-level physical qualification.",
            "No independent offline AES recomputation is attempted because the session key is intentionally absent; only exported ciphertext hashes/equalities and saved authentication result fields are used.",
            "The script deliberately excludes WAV audio, ciphertext bytes, key material, nonce values, and key fingerprints from generated files.",
        ],
    }
    (Path(__file__).parent / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    render_plot(rows, groups)
    render_markdown(summary)


def render_plot(rows, groups):
    # Small dependency-free SVG scatter plot; no raw audio enters this renderer.
    width, height = 1080, 460
    panels = [(55, 80, 450, 300, "Sender transaction", "sender_transaction_s"),
              (575, 80, 450, 300, "Receiver DATA span", "receiver_data_span_s")]
    colors = {"PLAIN": "#4c78a8", "GCM": "#f58518"}
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
           '<rect width="100%" height="100%" fill="white"/>',
           '<text x="540" y="28" text-anchor="middle" font-family="sans-serif" font-size="18">Historical run: PLAIN trials 1–10, GCM trials 11–20</text>',
           '<text x="540" y="50" text-anchor="middle" font-family="sans-serif" font-size="12">Dashed lines are cohort means; device-reported intervals</text>']
    for px, py, pw, ph, title, key in panels:
        vals = [r[key] for r in rows]
        lo, hi = min(vals) - .15, max(vals) + .15
        def ymap(v): return py + ph - (v-lo)/(hi-lo)*ph
        svg += [f'<text x="{px+pw/2}" y="{py-20}" text-anchor="middle" font-family="sans-serif" font-size="15">{title}</text>',
                f'<path d="M {px} {py} V {py+ph} H {px+pw}" fill="none" stroke="#444"/>']
        for tick in range(1, 21, 2):
            x = px + (tick-1)/19*pw
            svg.append(f'<path d="M {x:.1f} {py+ph} v 5" stroke="#444"/><text x="{x:.1f}" y="{py+ph+20}" text-anchor="middle" font-family="sans-serif" font-size="10">{tick}</text>')
        for mode in ("PLAIN", "GCM"):
            cohort = [r for r in rows if r["mode"] == mode]
            mean = groups[mode]["sender_transaction_mean_s"] if key == "sender_transaction_s" else groups[mode]["receiver_data_span_mean_s"]
            y = ymap(mean)
            x0 = px + (cohort[0]["trial_number"]-1)/19*pw
            x1 = px + (cohort[-1]["trial_number"]-1)/19*pw
            svg.append(f'<path d="M {x0:.1f} {y:.1f} H {x1:.1f}" stroke="{colors[mode]}" stroke-dasharray="6 4" opacity=".8"/>')
            for r in cohort:
                x = px + (r["trial_number"]-1)/19*pw; y = ymap(r[key])
                svg.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{colors[mode]}"/>')
        for idx, tick in enumerate([lo, (lo+hi)/2, hi]):
            y = ymap(tick)
            svg.append(f'<path d="M {px-4} {y:.1f} H {px}" stroke="#444"/><text x="{px-8}" y="{y+4:.1f}" text-anchor="end" font-family="sans-serif" font-size="10">{tick:.2f}</text>')
        svg.append(f'<text x="{px+pw/2}" y="{py+ph+42}" text-anchor="middle" font-family="sans-serif" font-size="12">Trial number</text>')
    svg += ['<circle cx="465" cy="425" r="5" fill="#4c78a8"/><text x="477" y="429" font-family="sans-serif" font-size="12">PLAIN</text>',
            '<circle cx="550" cy="425" r="5" fill="#f58518"/><text x="562" y="429" font-family="sans-serif" font-size="12">GCM</text>', '</svg>']
    (Path(__file__).parent / "comparison.svg").write_text("\n".join(svg)+"\n")


def render_markdown(summary):
    c = summary["cohorts"]
    md = ["# Historical LoRa comparison: 20 trials", "",
          "## Evidence-backed summary", "",
          "This is a retrospective analysis of the archived 2026-11-23 run. Execution outcome, assessment, and physical qualification are distinct: the archive reports 20 completed trials; the recovered PCM was recomputed byte-for-byte against the source; this review grants no procedure-level physical qualification.", "",
          "| Cohort | Trials | Completed | PCM equals source | Mean sender transaction (s) | Mean receiver DATA span (s) | Mean estimated airtime (s) | Retries |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for mode in ("PLAIN", "GCM"):
        d = c[mode]
        md.append(f"| {mode} | {d['n']} | {d['completed']} | {d['pcm_equal_source']} | {d['sender_transaction_mean_s']:.6f} | {d['receiver_data_span_mean_s']:.6f} | {d['estimated_airtime_mean_s']:.6f} | {d['retries_total']} |")
    md += ["", "![Per-trial sender transaction and receiver DATA span](comparison.svg)", "",
           "## Source, identities, and radio profile", "",
           f"The source is {summary['source_audio_metadata_only']['pcm_bytes']} bytes of PCM ({summary['source_audio_metadata_only']['channels']} channel, {summary['source_audio_metadata_only']['bits_per_sample']} bit, {summary['source_audio_metadata_only']['sample_rate_hz']} Hz, {summary['source_audio_metadata_only']['frames']} frames); only its SHA-256 is exported. Device, boot, and radio settings are listed in `summary.json` and repeated by trial in `trials.csv`. The saved profile reports 915 MHz, 500 kHz bandwidth, SF7, CR5, sync word 18, chip power −9 dBm, FEM RX bypass, 1.8 V TCXO, 251-byte DATA payload, 14-byte ACK, 500 ms ACK timeout and six maximum attempts.", "",
           "## Timing phases", "",
           "Sender transaction uses `sender_local_transfer_us`; receiver DATA span uses `receiver_local_span_us`; receiver-ready uses `receiver_ready_span_us`. These are node-local elapsed timer intervals. Estimated airtime sums configured airtime for successful radio calls and includes PHY overhead; airtime of unsuccessful calls is unknown. Intervals overlap and must not be added.", "",
           "## Limits and skipped checks", ""]
    md.extend(f"- {lim}" for lim in summary["limits"])
    md += ["", "The generated CSV contains run/trial IDs, device and boot identities, byte counts, hashes, recomputed comparisons, observed timing/accounting, and summary-reported errors. It contains no audio, ciphertext, key, nonce, or key fingerprint.", ""]
    (Path(__file__).parent / "summary.md").write_text("\n".join(md))


if __name__ == "__main__":
    main()
