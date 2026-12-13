"""Read surviving original receiver journals even after clock or sender loss."""

import asyncio
from types import SimpleNamespace

from lora_testbed import sustained_voice
from lora_testbed.radio_runs import RadioRuns
from lora_testbed.voice03_clock_owner import Voice03ClockOwner


def test_receiver_journal_does_not_require_a_surviving_clock_or_sender(monkeypatch):
    owner = Voice03ClockOwner.__new__(Voice03ClockOwner)
    owner.radio_id = "original-radio"
    owner.context = object()
    owner.bindings = {"A": {"role": "A"}, "B": {"role": "B"}}
    owner._check_radio = lambda _: owner.context
    receiver = SimpleNamespace(rf_run_id=owner.radio_id)
    requested = []

    def current(binding):
        requested.append(binding["role"])
        assert binding["role"] == "B"
        return receiver

    owner.host = SimpleNamespace(adapter=SimpleNamespace(current=current))
    retained = []

    async def read(service, record, *, cleanup):
        retained.append((service, record, cleanup))

    monkeypatch.setattr(sustained_voice, "read_receiver_demand", read)
    record = {"id": owner.radio_id, "receiver": "B", "receiver_demand": {"pages": []}}
    asyncio.run(owner.read_receiver_demand("original-service", record, cleanup=True))
    assert requested == ["B"]
    assert retained == [("original-service", record, True)]


def test_sender_stop_failure_preserves_receiver_stop_and_terminal_readback():
    service = RadioRuns.__new__(RadioRuns)
    operations = []

    async def command(record, role, name, args, *, cleanup):
        operations.append((role, name))
        assert cleanup
        if role == "A":
            raise OSError("original sender disconnected")
        return {"state": "idle"}

    async def read(instance, record, *, cleanup):
        assert instance is service and cleanup
        assert record["receiver_demand"]["stop_errors"] == {"A": "original sender disconnected"}
        operations.append(("B", "journal"))
        record["receiver_demand"]["pages"] = ["original surviving page"]

    async def fence():
        operations.append(("clock", "fence"))
        return False

    service.command = command
    owner = SimpleNamespace(read_receiver_demand=read, fence=fence)
    record = {"status": "failed", "sender": "A", "receiver": "B", "receiver_demand": {"pages": []}}
    asyncio.run(service._finish_fixed_clock(record, owner))
    assert operations == [
        ("A", "run.stop"),
        ("B", "run.stop"),
        ("B", "journal"),
        ("clock", "fence"),
    ]
    assert record["receiver_demand"]["pages"] == ["original surviving page"]
    assert not record["clock_fence"]["confirmed"]
