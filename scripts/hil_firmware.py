"""Build verified ESP-IDF bundles and install only the factory application slot."""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import struct
import subprocess
import time
from datetime import UTC, datetime
from functools import reduce
from operator import xor
from pathlib import Path

FIRMWARE = Path("firmware/lora_node")
INPUT_ROOTS = (FIRMWARE, Path("hardware/boards"), Path("contracts/v2"))
CONTRACT_HEADER = FIRMWARE / "main/generated/contract_schema.h"
TABLE_OFFSET = 0x8000
TABLE_BYTES = 0xC00
APP_OFFSET = 0x10000
APP_SLOT_BYTES = 0x100000
FLASH_BYTES = 0x1000000
SUPPORTED_IDF = "v6.0.2"
PROFILES = {
    "v43-playback": ("heltec_v4_3_kct8103l", "heltec-v43", "playback", False),
    "v42-audio": ("heltec_v4_2_gc1109", "heltec-v42", "audio", False),
    "v43-lab": ("heltec_v4_3_kct8103l", "heltec-v43", "playback", True),
    "v42-lab": ("heltec_v4_2_gc1109", "heltec-v42", "audio", True),
    "homar-c5-usb": ("heltec_v4_3_kct8103l", "heltec-v43", "homar-c5-usb-bench", False),
    "homar-c5-lab": ("heltec_v4_3_kct8103l", "heltec-v43", "homar-c5-usb-bench", True),
}
LEGACY_BOARD = Path("hardware/boards/heltec_wifi_lora32_v4.json")
C5_BOARD = Path("hardware/boards/heltec_wifi_lora32_v43_homar_c5.json")
CLOCK_PRESET = FIRMWARE / "reviewed_clock_preset.json"
MAX_CLOCK_PRESET_BYTES = 4096
CLOCK_PRESET_FIELDS = {
    "profile_version",
    "board_manifest_sha256",
    "input_gpio",
    "source_gpio",
    "pulse_interval_tolerance_us",
}
# Match the selected ESP32-S3 board predicate in main/CMakeLists.txt.
CLOCK_RESERVED = {0, *range(2, 15), *range(17, 41), *range(43, 48)}
BUILD_FILES = {
    "app": Path("build/lora_node.bin"),
    "partition_table": Path("build/partition_table/partition-table.bin"),
    "sdkconfig": Path("sdkconfig"),
    "inputs": Path("inputs.json"),
    "build_log": Path("build.log"),
    "toolchain_log": Path("toolchain.log"),
}
DIGEST = re.compile(r"[0-9a-f]{64}")
MAC_LINE = re.compile(
    r"^\s*(?:Base MAC|MAC(?: Address)?)\s*:\s*((?:[0-9a-f]{2}:){5}[0-9a-f]{2})\s*$",
    re.IGNORECASE | re.MULTILINE,
)
RETRYABLE_CONNECT_FAILURE = re.compile(
    r"Failed to connect|No serial data received", re.IGNORECASE
)


class FirmwareError(RuntimeError):
    """A build, verification, or ROM safety check failed."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _deadline(timeout_s: int, maximum: int) -> float:
    if type(timeout_s) is not int or not 1 <= timeout_s <= maximum:
        raise FirmwareError(f"Timeout must be between 1 and {maximum} seconds")
    return time.monotonic() + timeout_s


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise FirmwareError("Operation reached its time limit")
    return remaining


def _write_json(path: Path, content: dict) -> None:
    with path.open("x") as stream:
        stream.write(json.dumps(content, indent=2, sort_keys=True) + "\n")


def _read_json(path: Path) -> dict:
    try:
        content = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise FirmwareError(f"Cannot read {path}") from exc
    if not isinstance(content, dict):
        raise FirmwareError(f"Expected an object in {path}")
    return content


def _file(root: Path, relative: Path) -> Path:
    path = root / relative
    if path != path.resolve() or not path.is_relative_to(root) or not path.is_file():
        raise FirmwareError(f"Expected a regular in-bundle file: {relative}")
    return path


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _record(path: Path, relative: Path) -> dict:
    return {
        "path": relative.as_posix(),
        "bytes": path.stat().st_size,
        "sha256": _sha(path),
    }


def _run(
    command: list[str], log: Path, deadline: float, *, cwd: Path | None = None
) -> int:
    _remaining(deadline)
    with (
        log.open("xb") as output,
        subprocess.Popen(
            command,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        ) as process,
    ):
        try:
            return process.wait(timeout=_remaining(deadline))
        except (subprocess.TimeoutExpired, FirmwareError, KeyboardInterrupt):
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            raise


def _checked(command: list[str], log: Path, deadline: float, *, cwd: Path) -> None:
    try:
        status = _run(command, log, deadline, cwd=cwd)
    except subprocess.TimeoutExpired as exc:
        raise FirmwareError(f"Build operation timed out. See {log}") from exc
    if status:
        raise FirmwareError(f"Build operation exited {status}. See {log}")


def _git(checkout: Path, deadline: float, *args: str) -> bytes:
    try:
        return subprocess.run(
            ["git", "-C", str(checkout), *args],
            capture_output=True,
            check=True,
            timeout=_remaining(deadline),
        ).stdout
    except subprocess.SubprocessError as exc:
        raise FirmwareError(
            f"Cannot determine source provenance for {checkout}"
        ) from exc


def _snapshot(
    checkout: Path, destination: Path, deadline: float
) -> tuple[str, bool, dict]:
    revision_args = ("rev-parse", "--verify", "HEAD")
    revision = _git(checkout, deadline, *revision_args).decode().strip()
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise FirmwareError("Expected an exact Git commit identity")
    status_args = ("status", "--porcelain", "--untracked-files=normal", "-z")
    status = _git(checkout, deadline, *status_args)
    paths = _git(
        checkout,
        deadline,
        "ls-files",
        "--cached",
        "--others",
        "--exclude-standard",
        "-z",
        "--",
        *map(str, INPUT_ROOTS),
    )
    inputs = {}
    for entry in sorted(set(paths.split(b"\0")) - {b""}):
        _remaining(deadline)
        relative = Path(os.fsdecode(entry))
        if not (checkout / relative).exists():
            continue
        original = _file(checkout, relative)
        copied = destination / relative
        copied.parent.mkdir(parents=True, exist_ok=True)
        copied.write_bytes(original.read_bytes())
        inputs[relative.as_posix()] = _record(copied, relative)

    for name, record in inputs.items():
        _remaining(deadline)
        if _sha(_file(checkout, Path(name))) != record["sha256"]:
            raise FirmwareError(f"Source changed during the snapshot: {name}")
    if status != _git(checkout, deadline, *status_args) or revision != (
        _git(checkout, deadline, *revision_args).decode().strip()
    ):
        raise FirmwareError("Git state changed during the build snapshot")
    if not inputs:
        raise FirmwareError("No firmware source inputs were found")
    return revision, bool(status), inputs


def _profile(profile: str) -> tuple[str, str, str, bool]:
    if not isinstance(profile, str) or profile not in PROFILES:
        raise FirmwareError("Unknown firmware profile")
    return PROFILES[profile]


def _unique_json_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate clock preset field")
    return fields


def _clock_preset_bytes(path: Path, board: Path, *, c5: bool) -> bytes:
    try:
        if not path.is_file():
            raise OSError("Expected a regular file")
        with path.open("rb") as stream:
            data = stream.read(MAX_CLOCK_PRESET_BYTES + 1)
        if len(data) > MAX_CLOCK_PRESET_BYTES:
            raise FirmwareError("Clock preset exceeds the JSON size limit")
        preset = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_json_fields)
    except (OSError, ValueError, RecursionError) as exc:
        raise FirmwareError("Cannot read clock preset JSON") from exc
    if not isinstance(preset, dict) or preset.keys() != CLOCK_PRESET_FIELDS:
        raise FirmwareError("Expected exactly five clock preset fields")
    if (
        type(preset["profile_version"]) is not int
        or preset["profile_version"] != 1
        or type(preset["board_manifest_sha256"]) is not str
        or preset["board_manifest_sha256"] != _sha(board)
    ):
        raise FirmwareError("Clock preset does not match the selected board or version")
    input_gpio = preset["input_gpio"]
    source_gpio = preset["source_gpio"]
    tolerance = preset["pulse_interval_tolerance_us"]
    if (
        type(tolerance) is not int
        or not 1 <= tolerance < 50000
        or type(input_gpio) is not int
        or type(source_gpio) is not int
        or not 0 <= input_gpio <= 48
        or not 0 <= source_gpio <= 48
        or input_gpio == source_gpio
    ):
        raise FirmwareError("Clock preset has invalid pins or timing tolerance")
    reserved = CLOCK_RESERVED | {41, 48} if c5 else CLOCK_RESERVED
    if input_gpio in reserved or source_gpio in reserved:
        raise FirmwareError(
            "Clock preset collides with an existing board or carrier pin"
        )
    return data


def _version(revision: str, digest: str, *, dirty: bool, has_preset: bool) -> str:
    if dirty:
        return f"{revision[:12]}-dirty-{digest[:8]}"
    if has_preset:
        return f"{revision[:12]}-clock-{digest[:8]}"
    return revision[:12]


def _contract_hash(root: Path) -> str:
    header = _file(root, CONTRACT_HEADER).read_text()
    match = re.search(
        r'^#define CONTRACT_SCHEMA_SHA256 "([0-9a-f]{64})"$', header, re.MULTILINE
    )
    if not match:
        raise FirmwareError("Cannot identify generated control contract")
    return match[1]


def _config(path: Path, profile: str, *, consumer_in_source: bool = True) -> None:
    _, frontend, audio, lab = _profile(profile)
    c5 = audio == "homar-c5-usb-bench"
    config = dict(
        line.split("=", 1)
        for line in path.read_text().splitlines()
        if line.startswith("CONFIG_")
    )
    expected = {
        "CONFIG_IDF_TARGET": '"esp32s3"',
        "CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG": "y",
        "CONFIG_ESPTOOLPY_FLASHSIZE": '"16MB"',
        "CONFIG_PARTITION_TABLE_SINGLE_APP": "y",
        "CONFIG_PARTITION_TABLE_OFFSET": "0x8000",
        "CONFIG_PARTITION_TABLE_MD5": "y",
        "CONFIG_APP_RETRIEVE_LEN_ELF_SHA": "64",
        "CONFIG_LORALAB_CODEC2": "y",
        "CONFIG_LORALAB_AUDIO_PLAYBACK": "y",
        "CONFIG_LORALAB_AUDIO_CAPTURE": "y" if audio == "audio" or c5 else "n",
        "CONFIG_LORALAB_BOARD_HOMAR_C5": "y" if c5 else "n",
        "CONFIG_LORALAB_RADIO_HELTEC_V42": "y" if frontend == "heltec-v42" else "n",
        "CONFIG_LORALAB_RADIO_HELTEC_V43": "y" if frontend == "heltec-v43" else "n",
        "CONFIG_LORALAB_LAB_FAULTS": "y" if lab else "n",
        "CONFIG_LORALAB_LAB_PRODUCERS": "y" if c5 and lab else "n",
        "CONFIG_LORALAB_VOICE03_CONSUMER": "y"
        if c5 and lab and consumer_in_source
        else "n",
        "CONFIG_LORALAB_CONTROL_UART0": "n",
        "CONFIG_SECURE_BOOT": "n",
        "CONFIG_SECURE_FLASH_ENC_ENABLED": "n",
    }
    for symbol, value in expected.items():
        if config.get(symbol, "n") != value:
            raise FirmwareError(f"{symbol} is incompatible with the {profile} build")


def _partition(
    label: bytes, item_type: int, subtype: int, offset: int, size: int
) -> bytes:
    return struct.pack("<HBBII16sI", 0x50AA, item_type, subtype, offset, size, label, 0)


def _table(data: bytes) -> None:
    entries = b"".join(
        (
            _partition(b"nvs", 1, 2, 0x9000, 0x6000),
            _partition(b"phy_init", 1, 1, 0xF000, 0x1000),
            _partition(b"factory", 0, 0, APP_OFFSET, APP_SLOT_BYTES),
        )
    )
    data_end = (
        entries
        + b"\xeb\xeb"
        + b"\xff" * 14
        + hashlib.md5(entries, usedforsecurity=False).digest()
    )
    expected = data_end.ljust(TABLE_BYTES, b"\xff")
    if data != expected:
        raise FirmwareError("Expected the ESP-IDF single factory app partition table")


def _validate_image(data: bytes, *, padded: bool) -> None:
    segment_count = data[1]
    if not 1 <= segment_count <= 16 or data[3] >> 4 != 4 or data[23] != 1:
        raise FirmwareError(
            "Expected ESP32-S3 app segments, 16 MiB flash, and an image digest"
        )
    cursor, checksum = 24, 0xEF
    for segment in range(segment_count):
        if cursor + 8 > len(data):
            raise FirmwareError("ESP32-S3 app segment header is truncated")
        _, size = struct.unpack_from("<II", data, cursor)
        start = cursor + 8
        cursor = start + size
        if cursor > len(data) or (segment == 0 and size < 256):
            raise FirmwareError("ESP32-S3 app segment size is invalid")
        checksum = reduce(xor, memoryview(data)[start:cursor], checksum)
    checksum_pos = cursor | 15
    digest_start = checksum_pos + 1
    image_end = digest_start + 32
    if len(data) < image_end or (not padded and len(data) != image_end):
        raise FirmwareError("ESP32-S3 app length does not match the segment headers")
    if data[checksum_pos] != checksum or data[digest_start:image_end] != (
        hashlib.sha256(memoryview(data)[:digest_start]).digest()
    ):
        raise FirmwareError("ESP32-S3 app checksum or image digest is invalid")


def _app(data: bytes, *, padded: bool = False) -> dict:
    if (
        not 208 <= len(data) <= APP_SLOT_BYTES
        or data[0] != 0xE9
        or data[12:14] != b"\x09\0"
        or data[32:36] != struct.pack("<I", 0xABCD5432)
        or data[80:112].rstrip(b"\0") != b"lora_node"
    ):
        raise FirmwareError("Expected an ESP32-S3 lora_node application image")
    try:
        version = data[48:80].rstrip(b"\0").decode("ascii")
        idf = data[144:176].rstrip(b"\0").decode("ascii")
    except UnicodeDecodeError as exc:
        raise FirmwareError("Invalid lora_node application descriptor") from exc
    build = data[176:208].hex()
    if not version or idf != SUPPORTED_IDF or build == "0" * 64:
        raise FirmwareError("Invalid lora_node build identity or ESP-IDF version")
    _validate_image(data, padded=padded)
    return {"firmware_version": version, "idf_version": idf, "firmware_build_id": build}


def build_firmware(
    checkout: Path,
    output: Path,
    profile: str,
    idf_path: Path,
    timeout_s: int,
    *,
    idf_python_env: Path | None = None,
    reviewed_clock_preset: Path | None = None,
) -> dict:
    """Build an ESP32-S3 image with an optional caller-reviewed clock preset."""
    hardware, frontend, audio, lab = _profile(profile)
    c5 = audio == "homar-c5-usb-bench"
    deadline = _deadline(timeout_s, 1800)
    checkout = checkout.resolve(strict=True)
    idf_path = idf_path.resolve(strict=True)
    if not (idf_path / "export.sh").is_file():
        raise FirmwareError("ESP-IDF export.sh was not found")

    output = output.resolve()
    if output.is_relative_to(checkout):
        code = subprocess.run(
            ["git", "-C", str(checkout), "check-ignore", "--quiet", str(output)],
            check=False,
            timeout=_remaining(deadline),
        ).returncode
        if code:
            raise FirmwareError("Build output inside the checkout must be Git-ignored")
    output.mkdir(mode=0o700)
    source = output / "source"
    revision, dirty, inputs = _snapshot(checkout, source, deadline)
    if CLOCK_PRESET.as_posix() in inputs:
        raise FirmwareError(
            "Clock preset snapshot path is reserved for the build input"
        )
    preset_record = None
    preset_args = []
    if reviewed_clock_preset is not None:
        board = _file(source, C5_BOARD if c5 else LEGACY_BOARD)
        preset_path = source / CLOCK_PRESET
        data = _clock_preset_bytes(reviewed_clock_preset, board, c5=c5)
        with preset_path.open("xb") as stream:
            stream.write(data)
        preset_record = _record(preset_path, CLOCK_PRESET)
        inputs[CLOCK_PRESET.as_posix()] = preset_record
        preset_args.append(f"-DLORALAB_REVIEWED_CLOCK_PRESET={preset_path}")
    _write_json(output / BUILD_FILES["inputs"], inputs)
    source_digest = _sha(output / BUILD_FILES["inputs"])
    version = _version(
        revision, source_digest, dirty=dirty, has_preset=preset_record is not None
    )
    cli = [
        "/bin/bash",
        "-c",
        (
            'if [ -n "$2" ]; then export IDF_PYTHON_ENV_PATH="$2" PATH="$2/bin:$PATH"; fi; '
            'source "$1/export.sh" && shift 2 && exec idf.py "$@"'
        ),
        "idf",
        str(idf_path),
        str(idf_python_env.resolve(strict=True)) if idf_python_env else "",
    ]
    project = source / FIRMWARE
    _checked(
        cli + ["--version"],
        output / BUILD_FILES["toolchain_log"],
        deadline,
        cwd=project,
    )
    toolchain_log = (output / BUILD_FILES["toolchain_log"]).read_text()
    if not re.search(
        rf"^ESP-IDF {re.escape(SUPPORTED_IDF)}$", toolchain_log, re.MULTILINE
    ):
        raise FirmwareError(f"ESP-IDF {SUPPORTED_IDF} is required; see toolchain.log")

    defaults = [
        _file(project, Path(name))
        for name in (
            "sdkconfig.defaults",
            f"sdkconfig.{frontend}.defaults",
            f"sdkconfig.{audio}.defaults",
        )
    ]
    if lab:
        overlay = output / "lab.defaults"
        with overlay.open("x") as stream:
            stream.write("CONFIG_LORALAB_LAB_FAULTS=y\n")
            if c5:
                stream.write("CONFIG_LORALAB_LAB_PRODUCERS=y\n")
                stream.write("CONFIG_LORALAB_VOICE03_CONSUMER=y\n")
        defaults.append(overlay)

    _checked(
        cli
        + [
            "-B",
            str(output / "build"),
            f"-DSDKCONFIG={output / 'sdkconfig'}",
            f"-DSDKCONFIG_DEFAULTS={';'.join(map(str, defaults))}",
            f"-DPROJECT_VER={version}",
            *preset_args,
            "build",
        ],
        output / BUILD_FILES["build_log"],
        deadline,
        cwd=project,
    )
    manifest = {
        "schema": 1,
        "created_at": _now(),
        "source_revision": revision,
        "source_digest": source_digest,
        "dirty": dirty,
        "profile": profile,
        "hardware_profile": hardware,
        "contract_sha256": _contract_hash(source),
        "artifacts": {
            name: _record(_file(output, relative), relative)
            for name, relative in BUILD_FILES.items()
        },
        **_app(_file(output, BUILD_FILES["app"]).read_bytes()),
    }
    if c5:
        board_path = _file(source, C5_BOARD)
        manifest["board_manifest_sha256"] = _sha(board_path)
        manifest["board_profile_id"] = _read_json(board_path)["profile_id"]
    if preset_record is not None:
        manifest["clock_preset"] = preset_record
    _verify(output, manifest, deadline=deadline)
    _write_json(output / "manifest.json", manifest)
    return manifest


def _verify(root: Path, content: dict, *, deadline: float | None = None) -> dict:
    hardware, _, audio, _ = _profile(content.get("profile"))
    c5 = audio == "homar-c5-usb-bench"
    if content.get("schema") != 1 or hardware != content.get("hardware_profile"):
        raise FirmwareError("Unsupported build manifest or hardware profile")
    revision = content.get("source_revision")
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise FirmwareError("Build manifest has no exact source revision")
    if type(content.get("dirty")) is not bool:
        raise FirmwareError("Build manifest has no valid Git dirty flag")
    artifacts = content.get("artifacts")
    if not isinstance(artifacts, dict) or artifacts.keys() != BUILD_FILES.keys():
        raise FirmwareError("Build manifest does not identify the required artifacts")
    for name, relative in BUILD_FILES.items():
        if artifacts[name] != _record(_file(root, relative), relative):
            raise FirmwareError(f"Build artifact changed: {relative}")
    source_digest = artifacts["inputs"]["sha256"]
    if content.get("source_digest") != source_digest:
        raise FirmwareError("Source digest does not match the build input list")
    inputs = _read_json(_file(root, BUILD_FILES["inputs"]))
    if CONTRACT_HEADER.as_posix() not in inputs:
        raise FirmwareError("Build snapshot has no generated control contract")
    for entry, record in inputs.items():
        if deadline is not None:
            _remaining(deadline)
        relative = Path(entry)
        if not any(relative.is_relative_to(prefix) for prefix in INPUT_ROOTS):
            raise FirmwareError(f"Unrecognized firmware build input: {relative}")
        path = _file(root / "source", relative)
        if record != _record(path, relative):
            raise FirmwareError(f"Firmware build input changed: {relative}")
    if content.get("contract_sha256") != _contract_hash(root / "source"):
        raise FirmwareError("Control contract hash does not match the source snapshot")
    if c5:
        if C5_BOARD.as_posix() not in inputs:
            raise FirmwareError("C5 build snapshot is missing its electrical profile")
        board = _file(root / "source", C5_BOARD)
        if (
            content.get("board_manifest_sha256") != _sha(board)
            or content.get("board_profile_id") != "heltec_wifi_lora32_v43_homar_c5"
            or _read_json(board).get("profile_id") != content["board_profile_id"]
        ):
            raise FirmwareError(
                "C5 build manifest does not bind its electrical profile"
            )
    elif "board_profile_id" in content or "board_manifest_sha256" in content:
        raise FirmwareError("Legacy build manifest cannot claim C5 carrier fields")
    consumer_kconfig = FIRMWARE / "main/Kconfig.projbuild"
    consumer_in_source = consumer_kconfig.as_posix() in inputs and bool(
        re.search(
            r"^config LORALAB_VOICE03_CONSUMER$",
            _file(root / "source", consumer_kconfig).read_text(),
            re.MULTILINE,
        )
    )
    _config(
        _file(root, BUILD_FILES["sdkconfig"]),
        content["profile"],
        consumer_in_source=consumer_in_source,
    )
    _table(_file(root, BUILD_FILES["partition_table"]).read_bytes())
    app_bytes = _file(root, BUILD_FILES["app"]).read_bytes()
    if c5:
        if content["board_manifest_sha256"].encode("ascii") not in app_bytes:
            raise FirmwareError(
                "C5 application does not contain its selected board manifest"
            )
    elif C5_BOARD.as_posix() in inputs and (
        inputs[C5_BOARD.as_posix()]["sha256"].encode("ascii") in app_bytes
    ):
        raise FirmwareError("Legacy application contains the C5 board manifest")
    has_preset = CLOCK_PRESET.as_posix() in inputs
    if has_preset != ("clock_preset" in content):
        raise FirmwareError("Build manifest and source disagree on the clock preset")
    if has_preset:
        preset = inputs[CLOCK_PRESET.as_posix()]
        if content["clock_preset"] != preset:
            raise FirmwareError(
                "Clock preset manifest does not match the source snapshot"
            )
        board_relative = C5_BOARD if c5 else LEGACY_BOARD
        if board_relative.as_posix() not in inputs:
            raise FirmwareError(
                "Clock preset snapshot is missing its selected board profile"
            )
        source = root / "source"
        _clock_preset_bytes(
            _file(source, CLOCK_PRESET), _file(source, board_relative), c5=c5
        )
        if preset["sha256"].encode("ascii") + b"\0" not in app_bytes:
            raise FirmwareError(
                "Application does not contain its selected clock preset"
            )
    app = _app(app_bytes)
    version = _version(
        revision, source_digest, dirty=content["dirty"], has_preset=has_preset
    )
    if app["firmware_version"] != version or any(
        content.get(field) != value for field, value in app.items()
    ):
        raise FirmwareError(
            "Application descriptor does not match the recorded build identity"
        )
    return content


def verify_build(manifest: Path) -> dict:
    """Rehash build artifacts, validate profile and image, and return the manifest."""
    root = manifest.parent.resolve(strict=True)
    return _verify(root, _read_json(_file(root, Path(manifest.name))))


def _usb_matches(port: str, device_id: str) -> None:
    from serial.tools.list_ports import comports

    matches = [
        entry
        for entry in comports()
        if entry.device == port
        and (entry.vid, entry.pid) == (0x303A, 0x1001)
        and (entry.serial_number or "").casefold().replace(":", "") == device_id[4:]
    ]
    if len(matches) != 1:
        raise FirmwareError("USB port does not identify the enrolled ESP32-S3")


def _verify_full_backup(
    root: Path, mac: str, table: bytes, approved_sha256: str
) -> str:
    directory = root.resolve(strict=True)
    facts = _read_json(_file(directory, Path("manifest.json")))
    image = _file(directory, Path("previous-16mib.bin"))
    if (
        facts.get("rom_mac") != mac
        or facts.get("verified_against_rom") is not True
        or image.stat().st_size != FLASH_BYTES
    ):
        raise FirmwareError("Expected a verified full ROM backup for the enrolled node")
    digest = _sha(image)
    if digest != facts.get("sha256") or digest != approved_sha256:
        raise FirmwareError(
            "Full ROM backup hash does not match its verification record"
        )
    with image.open("rb") as stream:
        stream.seek(TABLE_OFFSET)
        if stream.read(TABLE_BYTES) != table:
            raise FirmwareError(
                "Candidate partition table differs from the verified full ROM backup"
            )
    return digest


def verify_backup(
    root: Path, device_id: str, manifest: Path, approved_sha256: str
) -> str:
    """Verify the enrolled device's pinned backup before releasing USB ownership."""
    mac = ":".join(device_id[index : index + 2] for index in range(4, 16, 2))
    table = _file(
        manifest.parent.resolve(strict=True), BUILD_FILES["partition_table"]
    ).read_bytes()
    return _verify_full_backup(root, mac, table, approved_sha256)


def _rom(
    common: list[str],
    logs: Path,
    deadline: float,
    mac: str,
    action: str,
    before: str,
    after: str,
    arguments: list[str],
    attempts: int = 1,
) -> str:
    for attempt in range(1, attempts + 1):
        log = logs / f"{action}-{attempt}.log"
        connect_attempts = "2" if before == "default-reset" else "1"
        command = [
            *common,
            "--connect-attempts",
            connect_attempts,
            "--before",
            before,
            "--after",
            after,
            *arguments,
        ]
        try:
            status = _run(command, log, deadline)
        except subprocess.TimeoutExpired as exc:
            raise FirmwareError(f"ROM {action} timed out. See {log}") from exc
        output = log.read_text(errors="replace")
        observed = {value.lower() for value in MAC_LINE.findall(output)}
        if status == 0:
            if observed != {mac}:
                raise FirmwareError(
                    f"ROM {action} returned an absent or unexpected MAC. See {log}"
                )
            return output
        if observed or not RETRYABLE_CONNECT_FAILURE.search(output):
            break
    raise FirmwareError(f"ROM {action} failed. See {log}")


def install_app(
    port: str,
    device_id: str,
    manifest: Path,
    backup_dir: Path,
    hardware_profile: str,
    timeout_s: int,
    *,
    verified_backup: Path,
    approved_backup_sha256: str,
    esptool: Path,
    expected_current_build: str,
    authorized_manifest_sha256: str,
    authorized_board_manifest_sha256: str | None = None,
    attempts: int = 2,
) -> dict:
    """Install a pinned app once. Caller must authorize, lock and disconnect the bench."""
    deadline = _deadline(timeout_s, 300)
    if not re.fullmatch(r"esp-[0-9a-f]{12}", device_id) or not port.startswith(
        "/dev/cu.usbmodem"
    ):
        raise FirmwareError(
            "Expected an enrolled node ID and native macOS USB serial port"
        )
    if not DIGEST.fullmatch(expected_current_build) or not DIGEST.fullmatch(
        authorized_manifest_sha256
    ):
        raise FirmwareError("Expected exact enrolled and authorized build hashes")
    if type(attempts) is not int or not 1 <= attempts <= 3:
        raise FirmwareError("ROM partition connection attempts must be between 1 and 3")

    root = manifest.parent.resolve(strict=True)
    pinned_manifest = _file(root, Path(manifest.name)).read_bytes()
    if hashlib.sha256(pinned_manifest).hexdigest() != authorized_manifest_sha256:
        raise FirmwareError("Build manifest differs from the authorized manifest hash")
    try:
        data = json.loads(pinned_manifest)
    except ValueError as exc:
        raise FirmwareError("Authorized manifest is not valid JSON") from exc
    if not isinstance(data, dict):
        raise FirmwareError("Authorized manifest is not an object")
    candidate = _verify(root, data, deadline=deadline)
    if candidate["hardware_profile"] != hardware_profile:
        raise FirmwareError(
            "Candidate build does not match the qualified node hardware profile"
        )
    if (
        candidate.get("board_profile_id") == "heltec_wifi_lora32_v43_homar_c5"
        or authorized_board_manifest_sha256 is not None
    ) and (
        authorized_board_manifest_sha256 is None
        or not DIGEST.fullmatch(authorized_board_manifest_sha256)
        or candidate.get("board_manifest_sha256") != authorized_board_manifest_sha256
    ):
        raise FirmwareError("Candidate carrier manifest is not independently approved")

    mac = ":".join(device_id[index : index + 2] for index in range(4, 16, 2))
    table = _file(root, BUILD_FILES["partition_table"]).read_bytes()
    if (
        hashlib.sha256(table).hexdigest()
        != candidate["artifacts"]["partition_table"]["sha256"]
    ):
        raise FirmwareError("Candidate partition table drifted after verification")
    backup_hash = _verify_full_backup(
        verified_backup, mac, table, approved_backup_sha256
    )
    esptool = esptool.resolve(strict=True)
    if not esptool.is_file() or not os.access(esptool, os.X_OK):
        raise FirmwareError(
            "Expected an executable esptool from the installed ESP-IDF environment"
        )

    backup_dir = backup_dir.resolve()
    backup_dir.mkdir(mode=0o700)
    app = _file(root, BUILD_FILES["app"]).read_bytes()
    app_hash = hashlib.sha256(app).hexdigest()
    if app_hash != candidate["artifacts"]["app"]["sha256"]:
        raise FirmwareError("Candidate application drifted after verification")
    staged = backup_dir / "authorized-app.bin"
    with staged.open("xb") as stream:
        stream.write(app)

    _usb_matches(port, device_id)
    port_check = backup_dir / "port-ownership.log"
    status = _run(["/usr/sbin/lsof", port], port_check, deadline)
    if status != 1 or port_check.stat().st_size:
        raise FirmwareError(
            f"Exclusive USB serial access could not be established. See {port_check}"
        )

    common = [
        str(esptool),
        "--chip",
        "esp32s3",
        "--port",
        port,
        "--no-stub",
        "--baud",
        "115200",
    ]
    partition = backup_dir / "previous-partition-table.bin"
    _rom(
        common,
        backup_dir,
        deadline,
        mac,
        "partition",
        "default-reset",
        "no-reset",
        ["read-flash", hex(TABLE_OFFSET), str(TABLE_BYTES), str(partition)],
        attempts,
    )
    if _file(backup_dir, Path(partition.name)).read_bytes() != table:
        raise FirmwareError(
            "Live ROM partition table differs from the candidate partition table"
        )

    previous = backup_dir / "previous-app.bin"
    _rom(
        common,
        backup_dir,
        deadline,
        mac,
        "backup",
        "no-reset",
        "no-reset",
        ["read-flash", hex(APP_OFFSET), str(APP_SLOT_BYTES), str(previous)],
    )
    prior = _file(backup_dir, Path(previous.name)).read_bytes()
    if (
        len(prior) != APP_SLOT_BYTES
        or _app(prior, padded=True)["firmware_build_id"] != expected_current_build
    ):
        raise FirmwareError(
            "ROM factory app does not match the enrolled USB firmware identity"
        )

    evidence = {
        "created_at": _now(),
        "device_id": device_id,
        "rom_mac": mac,
        "port": port,
        "hardware_profile": hardware_profile,
        "build_manifest_sha256": authorized_manifest_sha256,
        "verified_full_backup_sha256": backup_hash,
        "previous_app": _record(previous, Path(previous.name)),
        "partition_table": _record(partition, Path(partition.name)),
        "app_offset": APP_OFFSET,
        "new_app_sha256": app_hash,
        "firmware_version": candidate["firmware_version"],
        "firmware_build_id": candidate["firmware_build_id"],
    }
    _usb_matches(port, device_id)
    if _sha(staged) != app_hash:
        raise FirmwareError("Staged application drifted before write")
    _remaining(deadline)
    _write_json(backup_dir / "write-intent.json", evidence)
    result = _rom(
        common,
        backup_dir,
        deadline,
        mac,
        "install",
        "no-reset",
        "hard-reset",
        [
            "write-flash",
            "--flash-mode",
            "keep",
            "--flash-size",
            "keep",
            "--flash-freq",
            "keep",
            hex(APP_OFFSET),
            str(staged),
        ],
    )
    if "Hash of data verified" not in result:
        raise FirmwareError(
            f"ROM did not report a verified write. See {backup_dir / 'install-1.log'}"
        )
    evidence.update(verified_write=True, reconnect_required=True)
    _write_json(backup_dir / "manifest.json", evidence)
    return evidence
