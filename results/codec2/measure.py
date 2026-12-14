#!/usr/bin/env python3
"""Reproduce the native Codec 2 measurement for the exact Homar fixture."""

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import wave

HERE = Path(__file__).resolve().parent
SOURCE = Path("local-node-lora-test-homar/20-lora-encryption-comparison-tests/20261123-run01/run/source.wav")
EXPECTED_PCM_SHA256 = "1f658cb596716d1b0d34426dd0d0a9f3aa561f8eee385b1788d4e438b44ba2ac"
COMPONENT = Path("firmware/lora_node/components/loralab_codec2")
FIRMWARE = Path("firmware/lora_node/main")
PROBE = Path("testbed/tests/native/codec2_probe.c")
MEASURED_FILES = [
    COMPONENT / "dependency.json",
    COMPONENT / "core.cmake",
    FIRMWARE / "audio/codec_clip.c",
    FIRMWARE / "audio/codec_clip.h",
    FIRMWARE / "artifacts/artifact_store.c",
    FIRMWARE / "artifacts/artifact_store.h",
    FIRMWARE / "protocol/chunk_bytes.c",
    FIRMWARE / "protocol/chunk_bytes.h",
    FIRMWARE / "memory/buffers.h",
    FIRMWARE / "generated/memory_profile.h",
    FIRMWARE / "generated/artifact_profile.h",
    FIRMWARE / "generated/codec_profile.h",
    Path("contracts/v2/codec_io.schema.json"),
    PROBE,
]


def run(arguments, *, cwd=None, data=None):
    result = subprocess.run(arguments, input=data, capture_output=True, cwd=cwd, timeout=120)
    if result.returncode:
        detail = (result.stdout + result.stderr).decode(errors="replace")
        raise RuntimeError(f"{arguments[0]} exited with status {result.returncode}\n{detail}")
    return result.stdout


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def source_pcm(path):
    wav_bytes = path.read_bytes()
    with wave.open(io.BytesIO(wav_bytes)) as source:
        geometry = (
            source.getframerate(), source.getsampwidth(), source.getnchannels(),
            source.getnframes(), source.getcomptype(),
        )
        if geometry != (8000, 2, 1, 24000, "NONE"):
            raise ValueError(f"Unexpected WAV geometry {geometry}")
        pcm = source.readframes(source.getnframes())
    if sha256(pcm) != EXPECTED_PCM_SHA256:
        raise ValueError("Source PCM SHA-256 differs from Homar's retained reference")
    return pcm, sha256(wav_bytes)


def build_native(repo, build):
    run([sys.executable, repo / "scripts/vendor_codec2.py", "--check"], cwd=repo)
    clang = run(["xcrun", "--find", "clang"]).decode().strip()
    sdk = run(["xcrun", "--sdk", "macosx", "--show-sdk-path"]).decode().strip()
    core = repo / COMPONENT
    firmware = repo / FIRMWARE
    (build / "CMakeLists.txt").write_text(f"""
cmake_minimum_required(VERSION 3.16)
project(loralab_native_measurement C)
include([=[{core / "core.cmake"}]=])
add_library(loralab_codec2 STATIC ${{LORALAB_CODEC2_SOURCES}})
loralab_codec2_configure(loralab_codec2)
add_executable(native_clip_measure
    [=[{HERE / "native_clip_measure.c"}]=]
    [=[{firmware / "audio/codec_clip.c"}]=]
    [=[{firmware / "artifacts/artifact_store.c"}]=]
    [=[{firmware / "protocol/chunk_bytes.c"}]=])
target_include_directories(native_clip_measure PRIVATE [=[{firmware}]=])
target_compile_options(native_clip_measure PRIVATE -O2 -fno-fast-math)
target_link_libraries(native_clip_measure PRIVATE loralab_codec2 m)
target_link_options(native_clip_measure PRIVATE -Wl,-dead_strip)
add_executable(codec2_probe [=[{repo / PROBE}]=])
target_include_directories(codec2_probe PRIVATE [=[{core / "vendor/src"}]=] [=[{core / "generated"}]=])
target_link_libraries(codec2_probe PRIVATE loralab_codec2 m)
target_link_options(codec2_probe PRIVATE -Wl,-dead_strip)
""", encoding="utf-8")
    args = ["cmake", "-S", build, "-B", build / "out",
            f"-DCMAKE_C_COMPILER={clang}", f"-DCMAKE_OSX_SYSROOT={sdk}"]
    run(args)
    run(["cmake", "--build", build / "out", "--parallel", "4"])
    return build / "out", run([clang, "--version"]).decode().splitlines()[0]


def check_rows(rows, repetitions, encoded, decoded):
    if len(rows) != repetitions * 2:
        raise ValueError("The harness returned an incomplete set of repetitions")
    for repetition, (enc_row, dec_row) in enumerate(zip(rows[::2], rows[1::2]), 1):
        for row, operation, reference in ((enc_row, "encode", encoded), (dec_row, "decode", decoded)):
            expected = (str(repetition), operation, "24000", "150", str(len(reference)), sha256(reference))
            actual = tuple(row[key] for key in
                           ("repetition", "operation", "samples", "frames", "output_bytes", "output_sha256"))
            if actual != expected:
                raise ValueError(f"Repetition {repetition} {operation} differs from the independent probe")


def draw_plot(output, pcm_bytes, encoded_bytes):
    # Bar width encodes payload size on a zero-based linear scale.
    width = 530
    max_bytes = 50000
    x = 210
    ticks = []
    for amount in range(0, max_bytes + 1, 10000):
        position = x + width * amount / max_bytes
        label = str(amount // 1000) + "k" if amount else "0"
        ticks.append(
            f'<path d="M {position} 134 V 276" stroke="#e0e6ee"/>'
            f'<text x="{position}" y="299" text-anchor="middle">{label}</text>'
        )
    def bar(y, label, amount, color):
        size = width * amount / max_bytes
        return (f'<text x="182" y="{y + 22}" text-anchor="end" fill="#172d45">{label}</text>'
                f'<rect x="{x}" y="{y}" width="{size}" height="32" fill="{color}"/>'
                f'<text x="{x + size + 10}" y="{y + 22}" font-weight="700" fill="#172d45">'
                f'{amount:,} B</text>')
    plot = f"""<svg xmlns="http://www.w3.org/2000/svg" width="875" height="398" viewBox="0 0 875 398"
        role="img" aria-labelledby="title desc">
<title id="title">Measured audio payload size</title>
<desc id="desc">A linear bar chart compares {pcm_bytes:,} raw LPCM bytes with
{encoded_bytes:,} Codec 2 bytes for the same three-second recording.</desc>
<rect width="875" height="398" fill="#fff"/>
<g font-family="Helvetica, Arial, sans-serif" fill="#172d45">
  <text x="34" y="57" font-size="30" font-weight="700">Measured audio payload size</text>
  <text x="34" y="90" font-size="17" fill="#456076">Same 3.00-second recording · 8 kHz mono</text>
  <g font-size="15" fill="#456076">{''.join(ticks)}</g>
  <path d="M {x} 134 V 276 H {x + width}" fill="none" stroke="#8a9caf"/>
  <g font-size="17">{bar(151, '16-bit LPCM', pcm_bytes, '#2d557b')}
  {bar(221, 'Codec 2 mode 3200', encoded_bytes, '#087e69')}</g>
  <text x="{x + width / 2}" y="327" text-anchor="middle" font-size="16" fill="#456076">Audio payload (bytes)</text>
  <path d="M 34 346 H 841" stroke="#e0e6ee"/>
  <text x="34" y="372" font-size="14" fill="#456076">Host-native run · audio payload only · no RF transmission</text>
</g>
</svg>
"""
    svg = output / "payload_bytes.svg"
    svg.write_text(plot, encoding="utf-8")
    if shutil.which("rsvg-convert"):
        run(["rsvg-convert", "--zoom", "2", "--output", output / "payload_bytes.png", svg])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    repository = next((path for path in HERE.parents if (path / COMPONENT).is_dir()), Path.cwd())
    parser.add_argument("--repo", type=Path, default=repository, help="Integrated repository checkout")
    parser.add_argument("--source", type=Path, help="Path to the exact Homar WAV")
    parser.add_argument("--out", type=Path, default=HERE)
    parser.add_argument("--repetitions", type=int, default=21)
    args = parser.parse_args()
    if platform.system() != "Darwin" or sys.byteorder != "little":
        parser.error("This harness requires a little-endian macOS host with Xcode command-line tools")
    if not 1 <= args.repetitions <= 1000:
        parser.error("--repetitions must be in 1..1000")
    repo = args.repo.resolve()
    source = (args.source or repo / SOURCE).resolve()
    output = args.out.resolve()
    pcm, wav_hash = source_pcm(source)
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="native-build-", dir=output) as tmp:
        temporary = Path(tmp)
        binaries, compiler = build_native(repo, temporary)
        clip_measurement = run(
            [binaries / "native_clip_measure", EXPECTED_PCM_SHA256, str(args.repetitions)], data=pcm
        ).decode()
        probe = binaries / "codec2_probe"
        samples_per_frame, frame_bits, frame_bytes = map(int, run([probe]).split())
        if (samples_per_frame, frame_bits, frame_bytes) != (160, 64, 8):
            raise ValueError("Native probe reported unexpected Codec 2 frame dimensions")
        input_pcm = temporary / "source.pcm"
        output_codec = temporary / "encoded.codec2"
        output_pcm = temporary / "decoded.pcm"
        input_pcm.write_bytes(pcm)
        run([probe, input_pcm, output_codec])
        run([probe, "decode", output_codec, output_pcm, "24000"])
        encoded = output_codec.read_bytes()
        decoded = output_pcm.read_bytes()
    rows = list(csv.DictReader(io.StringIO(clip_measurement)))
    if len(decoded) != len(pcm) or len(encoded) != 150 * frame_bytes or decoded == pcm:
        raise ValueError("Native probe returned unexpected codec output")
    check_rows(rows, args.repetitions, encoded, decoded)

    duration = 24000 / 8000
    measurements = [
        dict(representation="source_lpcm", bytes=len(pcm), sha256=sha256(pcm)),
        dict(representation="codec2_3200", bytes=len(encoded), sha256=sha256(encoded)),
        dict(representation="decoded_lpcm", bytes=len(decoded), sha256=sha256(decoded)),
    ]
    for measurement in measurements:
        measurement["samples"] = 24000
        measurement["duration_s"] = duration
        measurement["payload_bit_rate_bps"] = int(8 * measurement["bytes"] / duration)
    with (output / "payload_bytes.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(measurements[0]))
        writer.writeheader()
        writer.writerows(measurements)
    (output / "host_timing.csv").write_text(clip_measurement, encoding="utf-8")

    timing = {}
    for operation in ("encode", "decode"):
        timing[operation] = {}
        for column in ("setup_us", "conversion_us", "codec_us", "finalize_us", "operation_elapsed_us"):
            values = [int(row[column]) for row in rows if row["operation"] == operation]
            timing[operation][column] = {
                "min": min(values), "median": statistics.median(values), "max": max(values)
            }
    dependency = json.loads((repo / COMPONENT / "dependency.json").read_text(encoding="utf-8"))
    summary = {
        "scope": "Integrated firmware clip worker built and executed natively on a Mac. No RF or physical device execution.",
        "source": {
            "reference_path": SOURCE.as_posix(),
            "wav_sha256": wav_hash,
            "pcm_sha256": EXPECTED_PCM_SHA256,
            "sample_format": "s16le",
            "sample_rate_hz": 8000,
            "channels": 1,
            "samples": 24000,
        },
        "build": {
            "repository_commit": run(["git", "rev-parse", "HEAD"], cwd=repo).decode().strip(),
            "compiler": compiler,
            "system": platform.system(),
            "macos_version": platform.mac_ver()[0],
            "architecture": platform.machine(),
            "codec_version": dependency["version"],
            "codec_upstream_commit": dependency["source_commit"],
            "sources_and_configuration_sha256": {
                str(path): sha256((repo / path).read_bytes()) for path in MEASURED_FILES
            },
            "harness_sha256": sha256((HERE / "native_clip_measure.c").read_bytes()),
            "measurement_script_sha256": sha256(Path(__file__).read_bytes()),
        },
        "codec": {
            "mode": 3200, "samples_per_frame": samples_per_frame, "bits_per_frame": frame_bits,
            "bytes_per_frame": frame_bytes, "frames": len(encoded) // frame_bytes, "padded_samples": 0,
        },
        "measurements": measurements,
        "source_to_encoded_payload_ratio": len(pcm) / len(encoded),
        "payload_reduction_pct": 100 * (len(pcm) - len(encoded)) / len(pcm),
        "verification": (
            "The committed native worker outputs had the same bytes by SHA-256 as the independent "
            "repository probe on every repetition. The decoder produced a full-length lossy waveform."
        ),
        "host_timing": {
            "clock": "macOS CLOCK_MONOTONIC, integer microseconds",
            "method": (
                "Sequential repetitions in one process, including first call. Fresh codec context per "
                "clip. Operation elapsed covers create through commit, including stage clock reads. "
                "It excludes input upload, output readback, file I/O and cleanup. Frame codec timing "
                "sums the integrated worker's per-frame call windows. Timing varies on replay."
            ),
            "repetitions_per_operation": args.repetitions,
            "summary": timing,
        },
    }
    (output / "measurement.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    draw_plot(output, len(pcm), len(encoded))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
