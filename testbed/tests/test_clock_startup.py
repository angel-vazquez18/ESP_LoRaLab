"""Verify production clock provider wiring at the application's lifespan boundary."""

import json
from hashlib import sha256
from types import SimpleNamespace

import pytest
import serial
from fastapi.testclient import TestClient
from time02_scope import restore_time02_scope as restore_time02_scope

from lora_testbed.app import create_app
from lora_testbed.esp32_clock_provider import ESP32ClockProvider
from lora_testbed.time02_clock_bootstrap_v1 import schema_digest as bootstrap_digest
from lora_testbed.time02_clock_load_v1 import PROFILE, profile_digest
from lora_testbed.time02_clock_load_v1 import schema_digest as load_digest
from lora_testbed.time02_owned_clock_v1 import schema_digest as clock_digest
from lora_testbed.voice_study import clock_acquisition

INSTALLATION_ENV = "LORALAB_REVIEWED_CLOCK_INSTALLATION"


@pytest.fixture
def isolated_app(tmp_path, monkeypatch):
    for setting in (
        INSTALLATION_ENV,
        "LORALAB_MODEL_HOST_TIMING_MANIFEST",
        "LORALAB_MODEL_HOST_TIMING_MANIFEST_SHA256",
        "LORALAB_MODEL_HOST_TIMING_AUTHORITY_DIR",
        "LORALAB_MODEL_HOST_TIMING_AUTHORITY_PUBLIC_KEY",
    ):
        monkeypatch.delenv(setting, raising=False)

    def unexpected_serial(*args, **kwargs):
        pytest.fail("Clock startup must leave physical serial ports closed")

    monkeypatch.setattr(serial, "Serial", unexpected_serial)

    def make(**providers):
        return create_app(
            data_dir=tmp_path / "data",
            frontend_dir=tmp_path / "frontend",
            hil_state_dir=tmp_path / "hil",
            **providers,
        )

    return make


@pytest.fixture
def reviewed_installation(tmp_path):
    def source(name):
        raw = f"Original software-only fixture bytes for {name}\n".encode()
        (tmp_path / name).write_bytes(raw)
        return {"path": name, "sha256": sha256(raw).hexdigest()}

    path = tmp_path / "clock-installation.json"
    path.write_text(
        json.dumps(
            {
                "format": "esp32_reviewed_clock_installation_v1",
                "reviews": [
                    {
                        "case_sha256": "1" * 64,
                        "nodes": {
                            role: {
                                "device_id": f"isolated-clock-{role}",
                                "firmware_build_id": "2" * 64,
                                "board_manifest_hash": "3" * 64,
                                "preset_sha256": "4" * 64,
                                "input_gpio": 15,
                                "source_gpio": 16,
                            }
                            for role in "AB"
                        },
                        "wiring": source("wiring"),
                        "instrument": source("instrument"),
                        "skew_us": 8,
                        "drift_ppm": 100,
                        "pulse_interval_tolerance_us": 100,
                    }
                ],
            }
        )
    )
    return path


def test_reviewed_installation_mounts_one_provider_without_enrolling_nodes(
    isolated_app, reviewed_installation, monkeypatch
):
    monkeypatch.setenv(INSTALLATION_ENV, str(reviewed_installation))
    app = isolated_app()
    with TestClient(app):
        host = app.state.host
        matrices = host.procedures.matrices
        provider = matrices._time02_numbered_owner
        assert isinstance(provider, ESP32ClockProvider)
        assert matrices._voice03_clock_provider is host.voice._voice04_clock_provider is provider
        assert provider.adapter is host.adapter
        assert provider.radio is host.radio
        assert (
            provider.bootstrap_schema_sha256,
            provider.clock_schema_sha256,
            provider.load_schema_sha256,
        ) == (bootstrap_digest(), clock_digest(), load_digest())
        assert not host.busy
        assert not any(node.connected for node in host.physical.values())


def test_missing_installation_leaves_trusted_clock_acquisition_gated(isolated_app):
    app = isolated_app()
    with TestClient(app) as client:
        response = client.post(
            "/api/procedures/matrix/preview",
            json={
                "catalog_id": "TIME-02",
                "groups": ["C2"],
                "directions": ["A_TO_B"],
                "repetitions": 1,
                "time02_load_condition": {
                    "kind": "processing",
                    "profile_id": PROFILE,
                    "profile_sha256": profile_digest(),
                },
            },
        )
        assert response.status_code == 200, response.text
        preview = response.json()
        assert preview["ready_case_count"] == 0
        [case] = preview["cases"]
        assert any("independent clock supplement" in blocker for blocker in case["blockers"])

        host = app.state.host
        matrices = host.procedures.matrices
        assert matrices._time02_numbered_owner is None
        assert matrices._voice03_clock_provider is None
        assert clock_acquisition(host.voice, SimpleNamespace(source="microphone"), {}) == {
            "status": "unavailable",
            "reason": "No reviewed paired clock provider is mounted",
        }


@pytest.mark.parametrize(
    "corruption,reason",
    [
        ("manifest", "Expecting property name"),
        ("instrument", "Clock source differs from the reviewed digest"),
    ],
)
def test_malformed_review_prevents_startup(
    isolated_app, reviewed_installation, monkeypatch, corruption, reason
):
    if corruption == "manifest":
        reviewed_installation.write_text("{broken")
    else:
        reviewed_installation.with_name("instrument").write_bytes(b"changed source")
    monkeypatch.setenv(INSTALLATION_ENV, str(reviewed_installation))

    with pytest.raises(ValueError, match=reason), TestClient(isolated_app()):
        pytest.fail("Malformed reviewed clock installation allowed startup")


@pytest.mark.parametrize(
    "parameter",
    ["time02_numbered_owner", "voice03_clock_provider", "voice04_clock_provider"],
)
def test_reviewed_installation_conflicts_with_each_custom_mount(
    isolated_app, reviewed_installation, monkeypatch, parameter
):
    monkeypatch.setenv(INSTALLATION_ENV, str(reviewed_installation))
    preparation = SimpleNamespace(check_preparation=lambda: None, prepare=lambda: None)

    with (
        pytest.raises(ValueError, match="Clock startup requires one reviewed provider"),
        TestClient(isolated_app(**{parameter: preparation})),
    ):
        pytest.fail("A competing clock provider allowed startup")
