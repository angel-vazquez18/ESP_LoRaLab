"""Exercise the idle baseline projection independently of physical telemetry."""

from copy import deepcopy

from lora_testbed.memory_matrix import summary

START = 1_000_000
OBSERVER = "idle-fixture"


def observation(duration_ms):
    end = START + duration_ms * 1000
    events = []
    for index in range(duration_ms // 100 + 1):
        terminal = index == duration_ms // 100
        taken = START + index * 100_000 + (275 if index and not terminal else 0)
        heap = {"free_bytes": 1_000 - index, "minimum_free_bytes": 600, "largest_free_bytes": 400}
        events.append(
            {
                "device_id": "fixture-A",
                "boot_id": "boot-1",
                "node_role": "A",
                "event_seq": 1100 + index,
                "data": {
                    "observation_id": OBSERVER,
                    "sample_index": index,
                    "taken_us": taken,
                    "finished_us": taken + 20,
                    "reason": "deadline" if terminal else "periodic" if index else "start",
                    "stage": "idle",
                    "workload_id": None,
                    "memory": {
                        "internal": heap,
                        "psram": None if index == 0 else heap.copy(),
                        "allocation_failures": 0,
                        "buffers": {},
                    },
                    "known_buffers": [],
                    "samples_dropped": 0,
                    "missed_periods": 0,
                },
            }
        )
    return {
        "id": "fixture",
        "origin": "fixture",
        "evidence_sha256": "fixture-evidence",
        "provenance": {"binding": {"device_id": "fixture-A", "boot_id": "boot-1", "role": "A"}},
        "assessments": {
            "memory": {
                "assessment": "consistent",
                "reasons": [],
                "stages": [{"stage": "idle"}],
                "observed": {"sample_count": len(events)},
            }
        },
        "evidence": {
            "memory": {
                "events": events,
                "status": {
                    "observation_id": OBSERVER,
                    "active": False,
                    "started_us": START,
                    "deadline_us": end,
                    "stopped_us": end + 20,
                    "stop_reason": "deadline",
                    "samples_taken": len(events),
                    "samples_dropped": 0,
                    "missed_periods": 0,
                },
            }
        },
    }


def test_prescribed_baseline_selects_existing_samples_and_keeps_raw():
    record = observation(30_000)
    original = deepcopy(record)
    report = summary(record, 30_000, idle_baseline=True)
    baseline = report["idle_baseline_1hz"]
    assert report["passed"] and baseline["complete"] and baseline["prescribed_30_second_window"]
    assert not baseline["hardware_qualified"]
    assert baseline["origin"] == "fixture"
    assert baseline["raw_period_us"] == 100_000 and baseline["raw_sample_count"] == 301
    assert baseline["expected_sample_count"] == baseline["selected_sample_count"] == 30
    assert baseline["nominal_end_us"] == START + 30_000_000
    assert baseline["last_sample_us"] == START + 29_000_275
    assert baseline["first_to_last_sample_us"] == 29_000_275
    assert baseline["observed_terminal_us"] == START + 30_000_020
    assert baseline["heap_sample_counts"] == {"internal": 30, "psram": 29}
    assert baseline["slots"][0]["sample"]["memory"]["psram"] is None
    for slot in baseline["slots"]:
        selected = slot["sample"]
        source = original["evidence"]["memory"]["events"][slot["index"] * 10]
        assert selected["taken_us"] == source["data"]["taken_us"]
        assert selected["event_seq"] == source["event_seq"]
        assert selected["boot_id"] == source["boot_id"]
        assert selected["memory"] == source["data"]["memory"]
    assert record == original


def test_interval_gaps_and_cross_boot_rows_do_not_become_samples():
    record = observation(3000)
    memory = record["evidence"]["memory"]
    memory["events"] = memory["events"][:10] + memory["events"][20:]
    memory["events"][10]["boot_id"] = "other-boot"
    memory["status"]["missed_periods"] = 10
    memory["events"][11]["data"]["stage"] = "receiving"
    report = summary(record, 3000, idle_baseline=True)
    baseline = report["idle_baseline_1hz"]
    assert not report["passed"] and not baseline["complete"]
    assert baseline["raw_status_counters"]["missed_periods"] == 10
    assert baseline["missing_intervals"] == [1]
    assert baseline["slots"][1]["sample"] is None
    assert baseline["slots"][1]["missing_reason"]
    assert baseline["slots"][2]["sample"]["sample_index"] == 22
    assert any("another device, boot" in reason for reason in report["reasons"])
    assert any("non-idle work" in reason for reason in report["reasons"])


def test_short_smoke_retains_coverage_without_claiming_procedure_duration():
    record = observation(1000)
    report = summary(record, 1000, idle_baseline=True)
    baseline = report["idle_baseline_1hz"]
    assert report["passed"] and baseline["complete"]
    assert not baseline["prescribed_30_second_window"]
    assert baseline["selected_sample_count"] == 1
    assert baseline["first_to_last_sample_us"] == 0
    assert "idle_baseline_1hz" not in summary(record, 1000)
