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
BOARD_PROFILES = {
    firmware.LEGACY_BOARD: json.dumps({"profile_id": "heltec_wifi_lora32_v4"}),
    firmware.C5_BOARD: json.dumps({"profile_id": "heltec_wifi_lora32_v43_homar_c5"}),
}


def image(version, build=CANDIDATE, *, board_manifest=None, clock_preset=None):
    segment = bytearray(256)
    struct.pack_into("<I", segment, 0, 0xABCD5432)
    segment[16 : 16 + len(version)] = version.encode()
    segment[48:57] = b"lora_node"
    segment[112:118] = b"v6.0.2"
    segment[144:176] = bytes.fromhex(build)
    for fingerprint in (board_manifest, clock_preset):
        if fingerprint is not None:
            segment.extend(b"\0" + fingerprint.encode("ascii") + b"\0")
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
    if profile in ("v42-audio", "v42-lab"):
        lines.extend(
            ("CONFIG_LORALAB_RADIO_HELTEC_V42=y", "CONFIG_LORALAB_AUDIO_CAPTURE=y")
        )
    else:
        lines.append("CONFIG_LORALAB_RADIO_HELTEC_V43=y")
    if profile in ("homar-c5-usb", "homar-c5-lab"):
        lines += ["CONFIG_LORALAB_BOARD_HOMAR_C5=y", "CONFIG_LORALAB_AUDIO_CAPTURE=y"]
    if profile == "homar-c5-lab":
        lines.extend(
            ("CONFIG_LORALAB_LAB_PRODUCERS=y", "CONFIG_LORALAB_VOICE03_CONSUMER=y")
        )
    if profile in ("v42-lab", "v43-lab", "homar-c5-lab"):
        lines.append("CONFIG_LORALAB_LAB_FAULTS=y")
    return "\n".join(lines) + "\n"


def clock_fields(board, **updates):
    return {
        "profile_version": 1,
        "board_manifest_sha256": hashlib.sha256(
            BOARD_PROFILES[board].encode()
        ).hexdigest(),
        "input_gpio": 15,
        "source_gpio": 16,
        "pulse_interval_tolerance_us": 49999,
        **updates,
    }


def fake_build(
    tmp_path,
    monkeypatch,
    profile="v43-playback",
    *,
    dirty=False,
    preset_bytes=None,
    historical_consumer=False,
):
    tmp_path = tmp_path.resolve()
    tmp_path.mkdir(parents=True, exist_ok=True)
    checkout = tmp_path / "work"
    checkout.mkdir()
    idf = tmp_path / "idf"
    idf.mkdir()
    (idf / "export.sh").touch()
    out = tmp_path / "out"
    preset = tmp_path / "caller clock.json" if preset_bytes is not None else None
    if preset is not None:
        preset.write_bytes(preset_bytes)

    def snapshot(source, destination, _deadline):
        assert source == checkout
        files = {
            firmware.CONTRACT_HEADER: f'#define CONTRACT_SCHEMA_SHA256 "{CONTRACT}"\n',
            firmware.FIRMWARE / "sdkconfig.defaults": "",
            firmware.FIRMWARE / "sdkconfig.heltec-v42.defaults": "",
            firmware.FIRMWARE / "sdkconfig.heltec-v43.defaults": "",
            firmware.FIRMWARE / "sdkconfig.playback.defaults": "",
            firmware.FIRMWARE / "sdkconfig.audio.defaults": "",
            firmware.FIRMWARE / "sdkconfig.homar-c5-usb-bench.defaults": "",
            firmware.FIRMWARE / "main/Kconfig.projbuild": (
                ""
                if historical_consumer
                else "config LORALAB_VOICE03_CONSUMER\n    bool\n"
            ),
            **BOARD_PROFILES,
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
            if preset is not None:
                preset.unlink()
            return 0
        assert arguments[-1] == "build"
        defaults = next(
            value.split("=", 1)[1]
            for value in arguments
            if value.startswith("-DSDKCONFIG_DEFAULTS=")
        )
        if profile == "v42-lab":
            assert [Path(path).name for path in defaults.split(";")] == [
                "sdkconfig.defaults",
                "sdkconfig.heltec-v42.defaults",
                "sdkconfig.audio.defaults",
                "lab.defaults",
            ]
            assert (out / "lab.defaults").read_text() == "CONFIG_LORALAB_LAB_FAULTS=y\n"
        if profile == "homar-c5-lab":
            assert (out / "lab.defaults").read_text().splitlines() == [
                "CONFIG_LORALAB_LAB_FAULTS=y",
                "CONFIG_LORALAB_LAB_PRODUCERS=y",
                "CONFIG_LORALAB_VOICE03_CONSUMER=y",
            ]
        preset_args = [
            arg
            for arg in arguments
            if arg.startswith("-DLORALAB_REVIEWED_CLOCK_PRESET=")
        ]
        preset_hash = None
        if preset is None:
            assert preset_args == []
        else:
            copied = out / "source" / firmware.CLOCK_PRESET
            assert preset_args == [f"-DLORALAB_REVIEWED_CLOCK_PRESET={copied}"]
            assert copied.read_bytes() == preset_bytes
            assert not preset.exists()
            preset_hash = hashlib.sha256(preset_bytes).hexdigest()
        version = next(
            value.split("=", 1)[1]
            for value in arguments
            if value.startswith("-DPROJECT_VER=")
        )
        log.write_text("Project build complete.\n")
        configuration = config(profile)
        if historical_consumer:
            configuration = configuration.replace(
                "CONFIG_LORALAB_VOICE03_CONSUMER=y\n", ""
            )
        (out / "sdkconfig").write_text(configuration)
        partition = out / "build/partition_table/partition-table.bin"
        partition.parent.mkdir(parents=True)
        partition.write_bytes(table())
        selected_board = (
            firmware._sha(out / "source" / firmware.C5_BOARD)
            if profile in ("homar-c5-usb", "homar-c5-lab")
            else None
        )
        (out / "build/lora_node.bin").write_bytes(
            image(version, board_manifest=selected_board, clock_preset=preset_hash)
        )
        return 0

    monkeypatch.setattr(firmware, "_snapshot", snapshot)
    monkeypatch.setattr(firmware, "_run", idf_run)
    result = firmware.build_firmware(
        checkout, out, profile, idf, 15, reviewed_clock_preset=preset
    )
    return out / "manifest.json", result


@pytest.mark.parametrize("profile", list(firmware.PROFILES))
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
    assert "clock_preset" not in result
    assert not (manifest.parent / "source" / firmware.CLOCK_PRESET).exists()


@pytest.mark.parametrize(
    "profile,board,dirty,version_tag",
    [
        ("v42-lab", firmware.LEGACY_BOARD, False, "clock"),
        ("homar-c5-lab", firmware.C5_BOARD, True, "dirty"),
    ],
)
def test_build_binds_exact_preset_bytes(
    tmp_path, monkeypatch, profile, board, dirty, version_tag
):
    preset = json.dumps(clock_fields(board), indent=2).encode() + b"\n"
    path, result = fake_build(
        tmp_path / "first", monkeypatch, profile, dirty=dirty, preset_bytes=preset
    )
    record = {
        "path": firmware.CLOCK_PRESET.as_posix(),
        "bytes": len(preset),
        "sha256": hashlib.sha256(preset).hexdigest(),
    }
    inputs = json.loads((path.parent / "inputs.json").read_text())
    assert inputs[record["path"]] == result["clock_preset"] == record
    assert result == firmware.verify_build(path)
    assert result["dirty"] is dirty
    assert result["firmware_version"] == (
        f"{REVISION[:12]}-{version_tag}-{result['source_digest'][:8]}"
    )
    _, whitespace_variant = fake_build(
        tmp_path / "second",
        monkeypatch,
        profile,
        dirty=dirty,
        preset_bytes=preset + b" ",
    )
    assert whitespace_variant["source_digest"] != result["source_digest"]
    assert whitespace_variant["firmware_version"] != result["firmware_version"]


@pytest.mark.parametrize(
    "updates,message",
    [
        ({"board_manifest_sha256": "0" * 64}, "selected board"),
        ({"profile_version": True}, "selected board"),
        ({"input_gpio": True}, "invalid pins"),
        ({"input_gpio": 15.0}, "invalid pins"),
        ({"input_gpio": "15"}, "invalid pins"),
        ({"input_gpio": -1}, "invalid pins"),
        ({"source_gpio": 49}, "invalid pins"),
        ({"source_gpio": 15}, "invalid pins"),
        ({"input_gpio": 19}, "carrier pin"),
        ({"input_gpio": 41}, "carrier pin"),
        ({"source_gpio": 48}, "carrier pin"),
        ({"pulse_interval_tolerance_us": 0}, "timing tolerance"),
        ({"pulse_interval_tolerance_us": 50000}, "timing tolerance"),
        ({"extra": 1}, "exactly five"),
    ],
)
def test_build_rejects_invalid_preset_before_idf(
    tmp_path, monkeypatch, updates, message
):
    preset = json.dumps(clock_fields(firmware.C5_BOARD, **updates)).encode()
    with pytest.raises(firmware.FirmwareError, match=message):
        fake_build(tmp_path, monkeypatch, "homar-c5-lab", preset_bytes=preset)
    assert not (tmp_path / "out/toolchain.log").exists()


@pytest.mark.parametrize(
    "encode,message",
    [
        (lambda data: data[:-1] + b', "input_gpio": 15}', "clock preset JSON"),
        (lambda data: data + b" " * 4096, "size limit"),
        (lambda data: data + b"\xff", "clock preset JSON"),
    ],
)
def test_build_rejects_unusable_preset_json(tmp_path, monkeypatch, encode, message):
    data = json.dumps(clock_fields(firmware.C5_BOARD)).encode()
    with pytest.raises(firmware.FirmwareError, match=message):
        fake_build(tmp_path, monkeypatch, "homar-c5-lab", preset_bytes=encode(data))
    assert not (tmp_path / "out/toolchain.log").exists()


def test_verify_build_checks_preset_copy_manifest_and_app(tmp_path, monkeypatch):
    data = json.dumps(clock_fields(firmware.LEGACY_BOARD)).encode()
    manifest, result = fake_build(tmp_path, monkeypatch, preset_bytes=data)
    path = manifest.parent / "source" / firmware.CLOCK_PRESET
    path.write_bytes(data + b" ")
    with pytest.raises(firmware.FirmwareError, match="Firmware build input changed"):
        firmware.verify_build(manifest)
    path.write_bytes(data)
    with pytest.raises(firmware.FirmwareError, match="disagree on the clock preset"):
        firmware._verify(
            manifest.parent, {k: v for k, v in result.items() if k != "clock_preset"}
        )
    with pytest.raises(firmware.FirmwareError, match="Clock preset manifest"):
        firmware._verify(
            manifest.parent, {**result, "clock_preset": {"sha256": "0" * 64}}
        )
    relative = firmware.BUILD_FILES["app"]
    app = manifest.parent / relative
    app.write_bytes(
        image(
            result["firmware_version"],
            clock_preset=result["clock_preset"]["sha256"] + "a",
        )
    )
    result["artifacts"]["app"] = firmware._record(app, relative)
    manifest.write_text(json.dumps(result))
    with pytest.raises(
        firmware.FirmwareError, match="does not contain its selected clock preset"
    ):
        firmware.verify_build(manifest)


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


@pytest.mark.parametrize(
    "error", ["manifest", "full-backup", "backup-approval", "profile"]
)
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


def test_legacy_label_rejects_c5_playback_only_sdkconfig(tmp_path):
    path = tmp_path / "sdkconfig"
    path.write_text(config("v43-playback") + "CONFIG_LORALAB_BOARD_HOMAR_C5=y\n")
    with pytest.raises(firmware.FirmwareError, match="CONFIG_LORALAB_BOARD_HOMAR_C5"):
        firmware._config(path, "v43-playback")


def test_c5_manifest_requires_matching_profile_and_embedded_image(
    tmp_path, monkeypatch
):
    manifest, result = fake_build(tmp_path, monkeypatch, "homar-c5-usb")
    assert result["board_profile_id"] == "heltec_wifi_lora32_v43_homar_c5"
    with pytest.raises(firmware.FirmwareError, match="electrical profile"):
        firmware._verify(manifest.parent, {**result, "board_manifest_sha256": "0" * 64})
    app = manifest.parent / firmware.BUILD_FILES["app"]
    app.write_bytes(image(result["firmware_version"]))
    result["artifacts"]["app"] = firmware._record(app, firmware.BUILD_FILES["app"])
    with pytest.raises(firmware.FirmwareError, match="does not contain"):
        firmware._verify(manifest.parent, result)


def test_legacy_manifest_rejects_c5_metadata_and_embedded_image(tmp_path, monkeypatch):
    manifest, result = fake_build(tmp_path, monkeypatch)
    board_hash = firmware._sha(manifest.parent / "source" / firmware.C5_BOARD)
    with pytest.raises(firmware.FirmwareError, match="cannot claim C5 carrier fields"):
        firmware._verify(
            manifest.parent, {**result, "board_manifest_sha256": board_hash}
        )
    relative = firmware.BUILD_FILES["app"]
    app = manifest.parent / relative
    app.write_bytes(image(result["firmware_version"], board_manifest=board_hash))
    result["artifacts"]["app"] = firmware._record(app, relative)
    with pytest.raises(firmware.FirmwareError, match="contains the C5 board manifest"):
        firmware._verify(manifest.parent, result)


@pytest.mark.parametrize(
    "profile,config_profile",
    [("homar-c5-lab", "homar-c5-usb"), ("homar-c5-usb", "homar-c5-lab")],
)
def test_voice03_consumer_requires_exact_c5_lab_config(
    tmp_path, profile, config_profile
):
    path = tmp_path / "sdkconfig"
    other_config = config(config_profile)
    consumer = "CONFIG_LORALAB_VOICE03_CONSUMER=y\n"
    expected = config(profile).replace(consumer, "")
    path.write_text(expected + (consumer if consumer in other_config else ""))
    with pytest.raises(firmware.FirmwareError, match="CONFIG_LORALAB_VOICE03_CONSUMER"):
        firmware._config(path, profile)


@pytest.mark.parametrize("approved", [None, "0" * 64])
def test_c5_carrier_requires_separate_approval_before_any_port_access(
    deployment, monkeypatch, approved
):
    commands = fake_rom(monkeypatch)
    real_verify = firmware._verify

    def candidate(*args, **kwargs):
        result = real_verify(*args, **kwargs)
        return result | {
            "board_profile_id": "heltec_wifi_lora32_v43_homar_c5",
            "board_manifest_sha256": "c" * 64,
        }

    monkeypatch.setattr(firmware, "_verify", candidate)
    deployment["authorized_board_manifest_sha256"] = approved
    with pytest.raises(firmware.FirmwareError, match="carrier manifest"):
        firmware.install_app(**deployment)
    assert commands == []


def test_historical_c5_lab_build_verifies_against_its_own_feature_generation(
    tmp_path, monkeypatch
):
    manifest, result = fake_build(
        tmp_path, monkeypatch, "homar-c5-lab", historical_consumer=True
    )
    assert firmware.verify_build(manifest) == result
    assert (
        "CONFIG_LORALAB_VOICE03_CONSUMER"
        not in (manifest.parent / "sdkconfig").read_text()
    )


def test_new_c5_lab_generation_cannot_omit_its_required_consumer(tmp_path, monkeypatch):
    original = config
    monkeypatch.setitem(
        fake_build.__globals__,
        "config",
        lambda profile: original(profile).replace(
            "CONFIG_LORALAB_VOICE03_CONSUMER=y\n", ""
        ),
    )
    with pytest.raises(firmware.FirmwareError, match="CONFIG_LORALAB_VOICE03_CONSUMER"):
        fake_build(tmp_path, monkeypatch, "homar-c5-lab")
