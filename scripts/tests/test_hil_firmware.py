"""ESP-IDF bundle and app-only ROM policy fixtures. No device or IDF access."""

import hashlib
import importlib.util
import json
import struct
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "hil_firmware", Path(__file__).resolve().parents[1] / "hil_firmware.py"
)
firmware = importlib.util.module_from_spec(spec)
spec.loader.exec_module(firmware)

REVISION = "abcd1234" * 5
CURRENT = "b" * 64
CANDIDATE = "f" * 64
CONTRACT = "c" * 64
DEVICE = "esp-123456789abc"
MAC = "12:34:56:78:9a:bc"
PORT = "/dev/cu.usbmodem-test"


def image(version, build=CANDIDATE):
    segment = bytearray(256)
    struct.pack_into("<I", segment, 0, 0xABCD5432)
    segment[16 : 16 + len(version)] = version.encode()
    segment[48:57] = b"lora_node"
    segment[112:118] = b"v6.0.2"
    segment[144:176] = bytes.fromhex(build)
    header = bytearray(24)
    header[:4] = b"\xe9\x01\x02\x4f"
    header[12] = 9
    header[23] = 1
    application = header + struct.pack("<II", 0x3C000020, len(segment)) + segment
    checksum = 0xEF
    for value in segment:
        checksum ^= value
    application.extend(b"\0" * (15 - len(application) % 16) + bytes([checksum]))
    return bytes(application) + hashlib.sha256(application).digest()


def table():
    entries = b"".join(
        struct.pack("<HBBII16sI", 0x50AA, *values, 0)
        for values in (
            (1, 2, 0x9000, 0x6000, b"nvs"),
            (1, 1, 0xF000, 0x1000, b"phy_init"),
            (0, 0, 0x10000, 0x100000, b"factory"),
        )
    )
    data = (
        entries
        + b"\xeb\xeb"
        + b"\xff" * 14
        + hashlib.md5(entries, usedforsecurity=False).digest()
    )
    return data.ljust(3072, b"\xff")


def config(profile):
    lines = [
        'CONFIG_IDF_TARGET="esp32s3"',
        "CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG=y",
        'CONFIG_ESPTOOLPY_FLASHSIZE="16MB"',
        "CONFIG_PARTITION_TABLE_SINGLE_APP=y",
        "CONFIG_PARTITION_TABLE_OFFSET=0x8000",
        "CONFIG_PARTITION_TABLE_MD5=y",
        "CONFIG_APP_RETRIEVE_LEN_ELF_SHA=64",
        "CONFIG_LORALAB_CODEC2=y",
        "CONFIG_LORALAB_AUDIO_PLAYBACK=y",
    ]
    if profile == "v42-audio":
        lines.extend(
            ("CONFIG_LORALAB_RADIO_HELTEC_V42=y", "CONFIG_LORALAB_AUDIO_CAPTURE=y")
        )
    else:
        lines.append("CONFIG_LORALAB_RADIO_HELTEC_V43=y")
    if profile == "v43-lab":
        lines.append("CONFIG_LORALAB_LAB_FAULTS=y")
    return "\n".join(lines) + "\n"


def fake_build(tmp_path, monkeypatch, profile="v43-playback", *, dirty=False):
    checkout = tmp_path / "work"
    checkout.mkdir()
    idf = tmp_path / "idf"
    idf.mkdir()
    (idf / "export.sh").touch()
    out = tmp_path / "out"

    def snapshot(source, destination, _deadline):
        assert source == checkout
        files = {
            firmware.CONTRACT_HEADER: f'#define CONTRACT_SCHEMA_SHA256 "{CONTRACT}"\n',
            firmware.FIRMWARE / "sdkconfig.defaults": "",
            firmware.FIRMWARE / "sdkconfig.heltec-v42.defaults": "",
            firmware.FIRMWARE / "sdkconfig.heltec-v43.defaults": "",
            firmware.FIRMWARE / "sdkconfig.playback.defaults": "",
            firmware.FIRMWARE / "sdkconfig.audio.defaults": "",
        }
        artifact_list = {}
        for relative, content in files.items():
            path = destination / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            artifact_list[str(relative)] = firmware._record(path, relative)
        return REVISION, dirty, artifact_list

    def idf_run(arguments, log, _deadline, *, cwd):
        assert cwd == out / "source" / firmware.FIRMWARE
        if arguments[-1] == "--version":
            log.write_text("ESP-IDF v6.0.2\n")
            return 0
        assert arguments[-1] == "build"
        assert any("-DSDKCONFIG_DEFAULTS=" in value for value in arguments)
        version = next(
            value.split("=", 1)[1]
            for value in arguments
            if value.startswith("-DPROJECT_VER=")
        )
        log.write_text("Project build complete.\n")
        (out / "sdkconfig").write_text(config(profile))
        partition = out / "build/partition_table/partition-table.bin"
        partition.parent.mkdir(parents=True)
        partition.write_bytes(table())
        (out / "build/lora_node.bin").write_bytes(image(version))
        return 0

    monkeypatch.setattr(firmware, "_snapshot", snapshot)
    monkeypatch.setattr(firmware, "_run", idf_run)
    result = firmware.build_firmware(checkout, out, profile, idf, 15)
    return out / "manifest.json", result


@pytest.mark.parametrize("profile", ["v43-playback", "v42-audio", "v43-lab"])
@pytest.mark.parametrize("dirty", [False, True])
def test_build_records_verified_identity(tmp_path, monkeypatch, profile, dirty):
    manifest, result = fake_build(tmp_path, monkeypatch, profile, dirty=dirty)
    assert result == firmware.verify_build(manifest)
    assert result["profile"] == profile
    assert result["source_revision"] == REVISION
    assert result["dirty"] is dirty
    assert result["contract_sha256"] == CONTRACT
    assert result["firmware_build_id"] == CANDIDATE
    assert result["firmware_version"].startswith(REVISION[:12])
    assert ("-dirty-" in result["firmware_version"]) is dirty


def test_verify_build_rejects_file_drift_and_paths_outside_bundle(
    tmp_path, monkeypatch
):
    manifest, result = fake_build(tmp_path, monkeypatch)
    app = manifest.parent / result["artifacts"]["app"]["path"]
    original = app.read_bytes()
    app.write_bytes(original + b"\0")
    with pytest.raises(firmware.FirmwareError, match="Build artifact changed"):
        firmware.verify_build(manifest)
    outside = tmp_path / "external.bin"
    outside.write_bytes(original)
    app.unlink()
    app.symlink_to(outside)
    with pytest.raises(firmware.FirmwareError, match="regular in-bundle"):
        firmware.verify_build(manifest)


@pytest.mark.parametrize(
    "key,alter,message",
    [
        (
            "sdkconfig",
            lambda value: value + b"CONFIG_LORALAB_AUDIO_CAPTURE=y\n",
            "AUDIO_CAPTURE",
        ),
        (
            "partition_table",
            lambda value: value.replace(b"factory", b"another"),
            "partition table",
        ),
        ("app", lambda value: b"\xe8" + value[1:], "ESP32-S3 lora_node"),
        ("app", lambda value: value[:-1] + bytes([value[-1] ^ 1]), "image digest"),
    ],
)
def test_verify_checks_geometry_and_profile_even_with_recomputed_hash(
    tmp_path, monkeypatch, key, alter, message
):
    manifest, result = fake_build(tmp_path, monkeypatch)
    relative = Path(result["artifacts"][key]["path"])
    artifact = manifest.parent / relative
    artifact.write_bytes(alter(artifact.read_bytes()))
    result["artifacts"][key] = firmware._record(artifact, relative)
    manifest.write_text(json.dumps(result))
    with pytest.raises(firmware.FirmwareError, match=message):
        firmware.verify_build(manifest)


def test_verify_build_checks_recorded_source(tmp_path, monkeypatch):
    manifest, _ = fake_build(tmp_path, monkeypatch)
    header = manifest.parent / "source" / firmware.CONTRACT_HEADER
    header.write_text(header.read_text().replace(CONTRACT, "d" * 64))
    with pytest.raises(firmware.FirmwareError, match="Firmware build input changed"):
        firmware.verify_build(manifest)


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    manifest, result = fake_build(tmp_path, monkeypatch)
    tool = tmp_path / "esptool"
    tool.touch(mode=0o700)
    backup = tmp_path / "full-backup"
    backup.mkdir()
    previous = backup / "previous-16mib.bin"
    with previous.open("wb") as image_file:
        image_file.truncate(firmware.FLASH_BYTES)
        image_file.seek(firmware.TABLE_OFFSET)
        image_file.write(table())
    (backup / "manifest.json").write_text(
        json.dumps(
            {
                "rom_mac": MAC,
                "verified_against_rom": True,
                "sha256": firmware._sha(previous),
            }
        )
    )
    monkeypatch.setattr(firmware, "_usb_matches", lambda _port, _device: None)
    return {
        "port": PORT,
        "device_id": DEVICE,
        "manifest": manifest,
        "backup_dir": tmp_path / "deploy",
        "hardware_profile": result["hardware_profile"],
        "timeout_s": 50,
        "verified_backup": backup,
        "approved_backup_sha256": firmware._sha(backup / "previous-16mib.bin"),
        "esptool": tool,
        "expected_current_build": CURRENT,
        "authorized_manifest_sha256": firmware._sha(manifest),
    }


def fake_rom(
    monkeypatch,
    *,
    wrong_mac=False,
    wrong_table=False,
    fail_write=False,
    fail_connect_once=False,
):
    commands = []

    def call(args, log, _deadline):
        commands.append(args)
        if args[0] == "/usr/sbin/lsof":
            log.touch()
            return 1
        if "read-flash" in args:
            offset, _, path = args[-3:]
            if offset == "0x8000":
                if fail_connect_once and log.name == "partition-1.log":
                    log.write_text("Failed to connect\n")
                    return 2
                Path(path).write_bytes(table() if not wrong_table else b"no")
            if offset == "0x10000":
                Path(path).write_bytes(
                    image("current", CURRENT).ljust(firmware.APP_SLOT_BYTES, b"\xff")
                )
            actual = "00:11:22:33:44:55" if wrong_mac else MAC
            log.write_text(f"MAC:                {actual}\n")
            return 0
        assert "write-flash" in args
        assert args[-2] == "0x10000"
        if fail_write:
            log.write_text("Failed to connect\n")
            return 2
        log.write_text(f"MAC:                {MAC}\nHash of data verified.\n")
        return 0

    monkeypatch.setattr(firmware, "_run", call)
    return commands


def test_install_records_intent_app_backup_and_verified_single_write(
    deployment, monkeypatch
):
    commands = fake_rom(monkeypatch, fail_connect_once=True)
    result = firmware.install_app(**deployment)
    assert result["verified_write"]
    assert result["reconnect_required"]
    assert result["previous_app"]["bytes"] == firmware.APP_SLOT_BYTES
    assert (deployment["backup_dir"] / "write-intent.json").exists()
    assert result == json.loads(
        (deployment["backup_dir"] / "manifest.json").read_text()
    )
    assert [cmd[-3] for cmd in commands if "read-flash" in cmd] == [
        "0x8000",
        "0x8000",
        "0x10000",
    ]
    assert sum("write-flash" in cmd for cmd in commands) == 1


@pytest.mark.parametrize(
    "options,message",
    [
        ({"wrong_mac": True}, "unexpected MAC"),
        ({"wrong_table": True}, "Live ROM partition table"),
    ],
)
def test_install_rejects_live_preflight_mismatch(
    deployment, monkeypatch, options, message
):
    commands = fake_rom(monkeypatch, **options)
    with pytest.raises(firmware.FirmwareError, match=message):
        firmware.install_app(**deployment)
    assert all("write-flash" not in cmd for cmd in commands)
    assert not (deployment["backup_dir"] / "write-intent.json").exists()


def test_install_rejects_wrong_current_application(deployment, monkeypatch):
    commands = fake_rom(monkeypatch)
    deployment["expected_current_build"] = "1" * 64
    with pytest.raises(firmware.FirmwareError, match="enrolled USB firmware identity"):
        firmware.install_app(**deployment)
    assert all("write-flash" not in cmd for cmd in commands)


def test_failed_write_stops_with_evidence_and_without_retry(deployment, monkeypatch):
    commands = fake_rom(monkeypatch, fail_write=True)
    with pytest.raises(firmware.FirmwareError, match="ROM install failed"):
        firmware.install_app(**deployment)
    assert sum("write-flash" in cmd for cmd in commands) == 1
    assert (deployment["backup_dir"] / "write-intent.json").exists()
    assert not (deployment["backup_dir"] / "manifest.json").exists()


@pytest.mark.parametrize("error", ["manifest", "full-backup", "backup-approval", "profile"])
def test_install_rejects_unauthorized_inputs_before_opening_port(
    deployment, monkeypatch, error
):
    commands = fake_rom(monkeypatch)
    if error == "manifest":
        deployment["authorized_manifest_sha256"] = "0" * 64
    if error == "full-backup":
        with (deployment["verified_backup"] / "previous-16mib.bin").open(
            "r+b"
        ) as stream:
            stream.write(b"altered")
    if error == "backup-approval":
        deployment["approved_backup_sha256"] = "0" * 64
    if error == "profile":
        deployment["hardware_profile"] = "heltec_v4_2_gc1109"
    with pytest.raises(firmware.FirmwareError):
        firmware.install_app(**deployment)
    assert not commands
