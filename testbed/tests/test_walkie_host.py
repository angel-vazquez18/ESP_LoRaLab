"""Walkie pairing, status and traffic log through the shared backend API and CLI."""

import json

from fastapi.testclient import TestClient
from test_node_audio_native import AudioFixture
from test_node_control_native import NativeSerial
from test_node_control_native import native_library as native_library
from test_walkie_native import Store

from lora_testbed import walkie_contract_v2
from lora_testbed.app import create_app


def bench(lib, tmp_path, walkie=True):
    serials, stores = {}, {}
    client = TestClient(create_app(data_dir=tmp_path))
    client.__enter__()
    host = client.app.state.host
    for role, device in (("A", "esp-001122334455"), ("B", "esp-66778899aabb")):
        stores[role] = Store()
        audio = AudioFixture()
        serials[role] = NativeSerial(
            lib,
            radio=lib.native_radio_create(),
            device=device,
            audio=audio.port,
            ptt=lambda _: False,
            walkie_store=stores[role].port if walkie else None,
        )
        serials[role].audio_fixture = audio
        host.physical[role].opener = lambda _, s=serials[role]: s
        client.portal.call(host.physical[role].connect, "isolated-walkie-" + role)
    return client, host, stores


def test_pair_gives_both_nodes_one_fresh_key_without_recording_it(native_library, tmp_path):
    client, host, stores = bench(native_library, tmp_path)
    try:
        before = client.get("/api/walkie").json()
        assert before["refreshed"] and not before["paired_together"]
        assert all(node["marker"]["state"] == "unpaired" for node in before["nodes"].values())
        response = client.post("/api/walkie/pair")
        assert response.status_code == 200, response.text
        pairing = response.json()
        key = stores["A"].key
        assert key and key == stores["B"].key and len(key) == 16
        assert stores["A"].pair.decode() == pairing["pair_id"]
        status = client.get("/api/walkie").json()
        assert status["paired_together"]
        reported = {node["report"]["pair_id"] for node in status["nodes"].values()}
        assert reported == {pairing["pair_id"]}
        hex_key = key.hex()
        assert hex_key not in response.text and hex_key not in json.dumps(status)
        host.store.db.commit()
        for path in tmp_path.rglob("*"):
            if path.is_file():
                saved = path.read_bytes()
                assert hex_key.encode() not in saved and key not in saved, path
        again = client.post("/api/walkie/pair").json()
        assert again["pair_id"] != pairing["pair_id"] and stores["A"].key != key
        cleared = client.post("/api/walkie/clear", json={"roles": "A"}).json()
        assert cleared["nodes"]["A"] == {"state": "unpaired", "pair_id": None}
        assert stores["A"].key is None and stores["B"].key is not None
        assert not client.get("/api/walkie").json()["paired_together"]
    finally:
        client.__exit__(None, None, None)


def test_pairing_requires_walkie_firmware_on_both_nodes(native_library, tmp_path):
    client, _, _ = bench(native_library, tmp_path, walkie=False)
    try:
        status = client.get("/api/walkie").json()
        assert not status["nodes"]["A"]["available"]
        assert "no walkie mode" in status["nodes"]["A"]["blocked"]
        response = client.post("/api/walkie/pair")
        assert response.status_code == 400 and "no walkie mode" in response.text
    finally:
        client.__exit__(None, None, None)


def test_walkie_cli_routes_through_the_shared_api(monkeypatch):
    from typer.testing import CliRunner

    from lora_testbed import cli

    calls = []
    monkeypatch.setattr(cli, "request", lambda *args, **kwargs: calls.append(args))
    runner = CliRunner()
    assert runner.invoke(cli.app, ["walkie-pair"]).exit_code == 0
    assert runner.invoke(cli.app, ["walkie-status"]).exit_code == 0
    assert runner.invoke(cli.app, ["walkie-clear", "--roles", "b"]).exit_code == 0
    assert runner.invoke(cli.app, ["walkie-clear", "--roles", "C"]).exit_code != 0
    assert calls == [
        ("/api/walkie/pair", {}),
        ("/api/walkie",),
        ("/api/walkie/clear", {"roles": "B"}),
    ]
    assert walkie_contract_v2.COMMANDS == ("walkie.pair", "walkie.clear", "walkie.status")
