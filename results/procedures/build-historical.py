"""Project saved bench metadata into publication-safe observations."""
import csv
import hashlib
import json
from pathlib import Path

output = Path(__file__).parent
hil = Path("local/hil")
v42 = "Heltec V4.2 GC1109"
c5 = "Homar C5 / Heltec V4.3 R2"
build = "cb18b0f4e9c1382901fa6326766bc7d7ce63f39659773a33dc0ba3df1cf9f887"
rows = []


def source(pattern, filename):
    path, = hil.glob(f"{pattern}/{filename}")
    return path, json.loads(path.read_text())


def add(group, procedure, date, profile, path, outcome, assessment, finding, limits, **fields):
    reference = fields.pop("reference_sha256", None)
    rows.append({
        "study": group,
        "related_procedure_ids": procedure,
        "bench_date": date,
        "board_profile": profile,
        "provenance": fields.pop("provenance", "retained_physical_observation"),
        "run_id": fields.pop("run_id", None),
        "direction_or_role": fields.pop("direction_or_role", None),
        "execution_outcome": outcome,
        "assessment": assessment,
        "full_procedure_qualification": False,
        "finding": finding,
        "limits": limits,
        "metrics": fields,
        "source_metadata_path": str(path),
        "source_metadata_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "retained_archive_sha256": reference,
    })


path, data = source("usb-pilot-*", "summary.json")
add("Attended USB diagnostic pilot", ["IF-01"], "2026-12-09", v42, path, "completed", "pass_partial",
    "Both nodes completed three serial health cycles with advancing uptime and stable ownership. Four export members verified and both ports were released.",
    "Diagnostic scope only. USB reset each node on enrollment. Full C1–C6 and separate transport coverage remain open.",
    run_id="ea9a4f3d-7a02-42a3-aeb5-e633cc65ecb7", firmware_build="30717ed",
    nodes=2, cycles_per_node=3, verified_export_members=4)

path, data = source("v42-deploy-radio-*", "summary.json")
for reading in data["radio_results"].values():
    signal = reading["rx_observations"][0]
    add("V4.2 deployment radio smoke", ["IF-02"], "2026-12-09", v42, path, reading["status"], "pass_partial",
        "Exact bytes and matching settings verified. Runner cleanup confirmed.",
        "Single positive control per direction/size. Full baseline workload and negative control remain open.",
        run_id=reading["run_id"], direction_or_role=reading["direction"], reference_sha256=reading["zip_sha256"],
        firmware_build=build, payload_bytes=reading["message_bytes"], data_attempts=reading["data_attempts"],
        rssi_dbm=signal["rssi_dbm"], snr_db=signal["snr_db"])

path, data = source("v42-radio-audio-session-*", "session-summary.json")
for condition, reading in data["radio"].items():
    add(f"V4.2 detachable antenna contrast ({condition})", ["IF-02", "RF-04"], "2026-12-09", v42, path,
        "completed", "exploratory_partial", "All four 64-byte cases recovered exact bytes on the first attempt.",
        "Receiver-reported RSSI from fixed +2 dBm setup. No independently calibrated attenuation or transmit-power sweep.",
        firmware_build=build, payload_bytes=64, exact_frames=reading["frames_received_exact"],
        rssi_observations_dbm=reading["rssi_dbm"], direction_gap_db=reading["direction_gap_db"])
for role, reading in data["audio"].items():
    add("V4.2 local capture, reference tone and codec smoke", ["VOICE-01"], "2026-12-09", v42, path,
        "completed", "pass_partial", "Operator heard the reference tone. Microphone capture contained nonzero signal. Local codec round trip and readback verified.",
        "One bounded local smoke per node. Repetitions, formal acoustic validation and negative controls remain open.",
        run_id=reading["capture_id"], direction_or_role=role, firmware_build=build, captured_samples=reading["capture_samples"],
        clipped_samples=reading["capture_clipped_samples"], rms_pcm16=reading["capture_rms"],
        codec_bytes=reading["codec_stage_bytes"])

path, data = source("v42-protected-*", "bench-summary.json")
for reading in data["case_results"]:
    signal = reading["receiver_signal"][0]
    add("Protected 64-byte directional control", ["IF-02", "SEC-01"], "2026-12-11", v42, path,
        "completed", "pass_partial", "First DATA attempt delivered exact source bytes. Archive and cleanup verified.",
        "One protected positive control per direction. Qualification needs matched unprotected controls and the authored coverage.",
        run_id=reading["run_id"], direction_or_role=reading["direction"], reference_sha256=reading["archive_sha256"],
        firmware_build=data["installed_firmware_build_id"], payload_bytes=data["payload_bytes_per_direction"],
        settings=data["settings"], data_attempts=reading["data_attempts"], rssi_dbm=signal["rssi_dbm"], snr_db=signal["snr_db"])

path, data = source("v42-managed-repeat-20261211.BxS8Qp", "protected-readings.json")
for reading in data:
    add("Protected 64-byte fixed-pair crossover", ["IF-02", "SEC-01", "RF-04"], "2026-12-11", v42, path,
        "completed", "pass_partial", "First attempt delivered exact bytes. Both paired receiver RSSI differences were 86 dB.",
        "Receiver RSSI difference uses the forward and reverse link observations. Cause and calibrated input power remain unresolved.",
        run_id=reading["run_id"], direction_or_role=reading["direction"], reference_sha256=reading["archive_sha256"],
        firmware_build=build, payload_bytes=64, data_attempts=1, rssi_dbm=reading["rssi_dbm"], snr_db=reading["snr_db"])

for task, label, date, procedure, metrics, finding, limits in [
    ("v42-sec04-managed-*", "Managed crypto timing", "2026-12-11", "SEC-04",
     {"timed_operations": 96000, "distributions": 96, "internal_heap_final_delta_bytes_A": -976, "internal_heap_final_delta_bytes_B": -972},
     "All 24 diagnostic cases passed timing and cleanup checks on the installed build.",
     "Full memory recovery remains unverified. The retained data do not identify the allocator."),
    ("v42-mem01-c1-managed-*", "Managed idle memory C1", "2026-12-11", "MEM-01",
     {"samples_per_case": 301, "covered_one_second_slots": 180, "dropped_samples": 0, "missed_samples": 0, "duration_s_per_case": 30},
     "Six 30-second idle observations completed, three per node. Observers cleaned up and USB ports were released.",
     "C1 coverage leaves active data, audio/codec, oversize and recovery case families open."),
]:
    path, data = source(task, "acquisition-index.json")
    add(label, [procedure], date, v42, path, data["outcome"], "pass_partial", finding, limits,
        run_id=data["run_id"], reference_sha256=data["archive_sha256"], firmware_build=build,
        planned_cases=data["planned_cases"], passed_cases=data["passed_cases"], **metrics)

path, data = source("v42-sec04-matched-managed-*", "independent-assessment.json")
add("Matched crypto active-memory recovery", ["SEC-04"], "2026-12-12", v42, path, "failed", "inconclusive",
    "Stopped during B active recovery for a 16-byte second repetition. Telemetry drops increased from 0 to 1. A stayed below the sealed pre-active heap envelope.",
    "13 cases completed and 14 diagnostic exports retained. USB and listener released. Bench closeout was quarantined.",
    run_id=data["run_id"], reference_sha256="fb59fc1fbf5b583d7a76c08db82c8cdd8b6a543673972857c5633887096f0e8c",
    firmware_build=build, completed_cases=13, diagnostic_exports=14, telemetry_drop_before=0, telemetry_drop_after=1)

path, data = source("v42-mem01-codec-managed-20261212-final", "acquisition-index.json")
add("Attended memory C3 local codec subset", ["MEM-01"], "2026-12-12", v42, path, "completed", "pass_partial",
    "All 12 encode/decode procedure cases passed, including idle cleanup and USB release. Independent review verified 79 indexed files.",
    "Fixed silent PCM fixture on real boards. RF, physical audio I/O, listening and remaining memory stages were outside this subset.",
    run_id=data["run_id"], reference_sha256="3b48a364aa21a6b5c98f9b879956c8d38763155a5143c93adf7686f210f60602",
    firmware_build=build, planned_cases=12, passed_cases=12, encode_operations=12, decode_operations=6, memory_samples=7953,
    allocation_failures=0, verified_index_files=79)

for pattern, finding, assessment, limits, metrics in [
    ("v42-voice-attended-*final", "Receiver completed playback and the operator heard it but found it unintelligible.", "fail_intelligibility",
     "One A→B microphone case. Cross-node one-way latency unavailable without valid clock calibration.",
     {"accepted_fragments": 8, "data_retries": 0, "modeled_airtime_us": 5257216, "host_radio_transaction_ns": 7114510542, "heard": True, "intelligible": False}),
    ("v42-voice-single-capture-*final", "Protected transport and receiver playback completed. Listening gate expired without a rating.", "inconclusive_listening",
     "One A→B microphone case. Listening and calibrated delay remain unavailable.",
     {"heard": None, "intelligible": None}),
]:
    path, data = source(pattern, "VOICE-AB/voice.json")
    assert data["delivery_verified"] and data["playback_completed"] and not data["hardware_qualified"]
    add("Attended V4.2 microphone over protected RF", ["VOICE-02", "VOICE-04"], "2026-12-12", v42, path,
        data["status"], assessment, finding, limits, run_id=data["id"], direction_or_role="A_TO_B",
        firmware_build=build, recorded_samples=data["sample_count"], delivery_verified=True, playback_completed=True, **metrics)

path, heard = source("homar-c5-deploy-m9q1t87l", "gain-v3-listening/webcam-wav-norm-r1/operator-listening.json")
assert heard["heard"] == "speech_understandable"
add("C5 normalized speech playback", ["VOICE-01"], "2026-12-13", c5, path, "completed", "pass_listening_partial",
    "Operator reported intelligible speech from one host-source playback after normalization. Earlier lower-level playback was inaudible.",
    "Single local playback. Source was a host microphone recording. RF and C5 microphone capture were outside this observation.",
    firmware_build_prefix="38d44651", playback_count=heard["plays"], peak_pcm16=heard["source_peak"],
    rms_pcm16=heard["source_rms"], amplifier_peak_dbfs=heard["amplifier_level_dbfs_peak"])

status = Path("docs/status.md")
add("Operator C5 microphone and speaker report", ["VOICE-01", "VOICE-02"], "2026-12-13", c5, status,
    "operator_observation", "not_formally_assessed",
    "Operator reported both microphones and speakers working on host and on non-host USB power after microphone resoldering.",
    "No new host capture or walkie log was collected for the report. Batteries disconnected under the USB-power-only profile.",
    provenance="retained_operator_observation", firmware_build="5f6ea63694816d09eaf31892c221d937f6de900cd08e8dd445c826cb1372690c",
    reported_working_nodes=2)

(out := output / "historical-physical-observations.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
csv_rows = [{
    **row,
    "related_procedure_ids": ", ".join(row["related_procedure_ids"]),
    "metrics": json.dumps(row["metrics"], ensure_ascii=False, sort_keys=True),
} for row in rows]
with (output / "historical-physical-observations.csv").open("w", newline="") as stream:
    writer = csv.DictWriter(stream, fieldnames=csv_rows[0])
    writer.writeheader()
    writer.writerows(csv_rows)
print(f"{len(rows)} historical observation rows")

sec04_source, = hil.glob("v42-sec04-managed-*/crypto-timing.csv")
with sec04_source.open(newline="") as stream:
    source_rows = list(csv.DictReader(stream))
assert len(source_rows) == 96
assert {row["operation"] for row in source_rows} == {"encrypt", "decrypt", "invalid_tag", "copy"}
assert sum(int(row["n"]) for row in source_rows) == 96000
assert all(row["timer_resolution_us"] == "1" for row in source_rows)
for row in source_rows:
    row["evidence_class"] = "retained_physical_timing_subset"
    row["full_procedure_qualification"] = "false"
    row["source_csv_sha256"] = hashlib.sha256(sec04_source.read_bytes()).hexdigest()
with (output / "historical-sec04-timing-distributions.csv").open("w", newline="") as stream:
    writer = csv.DictWriter(stream, fieldnames=source_rows[0])
    writer.writeheader()
    writer.writerows(source_rows)
