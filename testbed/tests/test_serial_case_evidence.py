import pytest
from test_nodes import health

from lora_testbed.serial_case_evidence import collect_c1_health
from lora_testbed.storage import Store

BINDING = {
    "role": "A",
    "device_id": "esp-001122334455",
    "boot_id": "esp-001122334455:2",
    "connection_id": "isolated-c1-connection",
}
START = 4_000_000
END = 7_000_000


def health_row(index, uptime, *, role="A", seq=None, **changes):
    return {
        "id": index,
        "role": role,
        "received_at": "fixture timestamp; cadence uses the node clock",
        "document": {
            "v": 2,
            "kind": "event",
            "name": "health",
            "device_id": BINDING["device_id"],
            "boot_id": BINDING["boot_id"],
            "event_seq": seq if seq is not None else index * 2,
            "node_role": role,
            "run_id": None,
            "uptime_us": uptime + 10,
            "data": health() | {"uptime_us": uptime, "node_role": role} | changes,
        },
    }


def assess(rows, *, cursor=0, end=END):
    return collect_c1_health(
        rows, binding=BINDING, after_cursor=cursor, start_uptime_us=START, end_uptime_us=end
    )


def test_c1_retains_in_window_rows_from_store_and_measures_node_time(tmp_path):
    store = Store(tmp_path)
    try:
        previous = health_row(1, 4_100_000)
        store.append_node_event(previous["role"], previous["document"])
        cursor = store.node_observation_cursor()
        for row in [
            health_row(2, 3_900_000),
            health_row(3, 4_400_000, role="B"),
            health_row(4, 4_500_000),
            health_row(5, 5_500_000),
            health_row(6, 6_500_000),
            health_row(7, 7_100_000),
        ]:
            store.append_node_event(row["role"], row["document"])

        rows = store.node_health_after(cursor)
        result = assess(rows, cursor=cursor)
    finally:
        store.close()

    assert result["complete"] and result["reasons"] == []
    assert result["binding"] == BINDING and result["after_cursor"] == cursor
    assert result["window_us"] == 3_000_000
    assert result["samples"] == 3
    assert result["first_to_last_sample_us"] == 2_000_000
    assert result["max_gap_us"] == 1_000_000
    assert result["rows"] == [item for item in rows if item["id"] in (4, 5, 6)]


def test_c1_quick_case_reports_insufficient_periodic_coverage():
    outcome = assess([health_row(1, 4_100_000)], cursor=1, end=4_300_000)
    assert not outcome["complete"]
    assert outcome["samples"] == 0 and outcome["max_gap_us"] is None
    assert outcome["rows"] == []
    assert len(outcome["reasons"]) == 2
    assert not assess([], end=START - 1)["complete"]


@pytest.mark.parametrize(
    ("intervals", "end"),
    [
        ((4_500_000, 5_600_000, 7_200_001), 8_000_000),
        ((4_600_000, 4_700_000, 5_700_000, 6_700_000), END),
        ((5_600_000, 6_600_000, 7_600_000), 8_100_000),
        ((4_500_000, 5_500_000, 6_500_000), 8_100_000),
    ],
)
def test_c1_cadence_detects_missing_coverage_even_with_enough_samples(intervals, end):
    outcome = assess([health_row(i, time) for i, time in enumerate(intervals, 1)], end=end)
    assert outcome["samples"] >= 3
    assert not outcome["complete"]
    assert any("approximately 1 Hz" in reason for reason in outcome["reasons"])


@pytest.mark.parametrize("defect", ["id", "sequence", "clock", "envelope"])
def test_c1_rejects_out_of_order_or_repeated_health_even_with_valid_coverage(defect):
    first = health_row(1, 4_500_000)
    duplicate = health_row(2, 4_510_000)
    match defect:
        case "id":
            duplicate["id"] = first["id"]
        case "sequence":
            duplicate["document"]["event_seq"] = first["document"]["event_seq"]
        case "clock":
            duplicate["document"]["data"]["uptime_us"] = first["document"]["data"]["uptime_us"]
        case "envelope":
            duplicate["document"]["uptime_us"] = 4_499_999
    outcome = assess([first, duplicate, health_row(3, 5_500_000), health_row(4, 6_500_000)])
    assert outcome["samples"] == 3
    assert duplicate in outcome["rows"] and not outcome["complete"]
    assert any("out of node-local sequence" in reason for reason in outcome["reasons"])


def test_c1_excludes_other_boot_and_retains_unowned_or_dropped_health():
    wrong = health_row(2, 4_600_000)
    wrong["document"]["boot_id"] = "esp-001122334455:1"
    owned = health_row(1, 4_500_000)
    unowned = health_row(3, 4_700_000, security_ready=True)
    drops = health_row(4, 5_500_000, telemetry_drops=1)
    later = health_row(5, 6_500_000, telemetry_drops=1)
    result = assess([owned, wrong, unowned, drops, later])

    assert result["samples"] == 3
    assert result["rows"] == [owned, unowned, drops, later]
    assert not result["complete"]
    assert any("another device or boot" in reason for reason in result["reasons"])
    assert any("owned, idle and unkeyed" in reason for reason in result["reasons"])
    assert any("drop counter changed" in reason for reason in result["reasons"])
