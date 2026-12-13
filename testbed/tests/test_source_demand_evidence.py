import pytest

from lora_testbed.source_demand_evidence import assess_sender_demand

UNKNOWN = 2**32 - 1


def _pages(*tuples, size=2):
    rows = [
        dict(
            index=index,
            kind=kind,
            message_id=message_id,
            earliest_elapsed_us=earliest,
            latest_elapsed_us=latest,
        )
        for index, (kind, message_id, earliest, latest) in enumerate(tuples)
    ]
    return [
        {"offset": offset, "total": len(rows), "rows": rows[offset : offset + size]}
        for offset in range(0, max(1, len(rows)), size)
    ]


def _assess(pages, takes=0, drain=30_000_000, complete=True):
    return assess_sender_demand(
        pages, taken_messages=takes, drain_us=drain, trace_complete=complete
    )


# Rows from the retained ASan/UBSan and TSan firmware scenarios. The bounds
# straddle genuine policy transitions, including unresolved cancellation.
def test_retained_boundary_and_open_stop():
    result = _assess(
        _pages(
            (0, 0, 0, 110),
            (1, 1, 2_980_000, 2_980_200),
            (0, 0, 2_999_999, 3_000_010),
            (2, 0, 3_000_000, 3_000_020),
            (1, 2, 6_010_000, 6_010_020),
            (0, 0, 6_010_020, UNKNOWN),
        ),
        takes=2,
    )
    assert result["trace_complete"]
    startup, assessment, drain = result["windows"].values()
    assert startup["confirmed_onsets"] == 1
    assert startup["possible_additional_onsets"] == 1
    assert startup["reason"] == "onset_crosses_window_boundary"
    assert assessment["direct_witness_ordinals"] == [3, 4]
    assert assessment["continued_empty_witness_ordinals"] == [3]
    assert assessment["possible_additional_onsets"] == 2
    assert assessment["reason"] == drain["reason"] == "unresolved_pull_interval"
    assert all(window["observed_episode_starts"] is None for window in result["windows"].values())
    assert result["episodes"][1] == {
        "onset": 2,
        "continued_empty": [3],
        "successful_take": 4,
        "message_id": 2,
        "recovery": "observed",
    }
    assert result["episodes"][-1]["recovery"] == "terminal_open"


def test_retained_cross_phase_recovery_uses_half_open_windows():
    result = _assess(
        _pages(
            (1, 1, 3_000_000, 3_020_000),
            (0, 0, 3_000_000, 3_020_000),
            (1, 2, 60_000_000, 60_000_010),
        ),
        takes=2,
    )
    startup, assessment, drain = result["windows"].values()
    assert startup["reason"] == "no_observed_pull_opportunity"
    assert assessment["elapsed_us_half_open"] == [3_000_000, 60_000_000]
    assert assessment["observed_episode_starts"] == 1
    assert drain["observed_episode_starts"] == 0
    assert result["episodes"][0]["successful_take"] == 2


def test_continuation_counts_as_opportunity_without_inventing_a_second_onset():
    result = _assess(
        _pages((0, 0, 10, 100), (2, 0, 3_000_000, 3_000_200), (1, 4, 3_100_000, 3_100_200)),
        takes=1,
    )
    assessment = result["windows"]["assessment"]
    assert assessment["observed_episode_starts"] == 0
    assert assessment["continued_empty_witness_ordinals"] == [1]
    assert result["episodes"][0]["message_id"] == 4


def test_no_demand_or_zero_length_window_has_no_measured_count():
    result = _assess(_pages(), drain=0)
    assert result["trace_complete"]
    assert result["observed_successful_takes"] == 0
    assert result["episodes"] == []
    for phase in ("startup", "assessment"):
        assert result["windows"][phase]["reason"] == "no_observed_pull_opportunity"
        assert result["windows"][phase]["observed_episode_starts"] is None
    assert result["windows"]["drain"]["reason"] == "empty_window"


@pytest.mark.parametrize(
    ("changes", "issue"),
    [
        ({"offset": 3}, "invalid_pagination"),
        ({"offset": 0}, "invalid_pagination"),
        ({"total": 44}, "invalid_pagination"),
        ({"total": 4}, "invalid_pagination"),
        ({"total": True}, "invalid_pagination"),
        ({"rows": []}, "invalid_pagination"),
        ({"rows": [{"index": 1}]}, "invalid_row"),
    ],
)
def test_invalid_pagination_never_converts_the_prefix_to_a_passing_count(changes, issue):
    pages = _pages((0, 0, 20, 30), (1, 1, 60, 90), size=1)
    pages[1].update(changes)
    result = _assess(pages, takes=1)
    assert result["trace_issue"] == issue
    assert result["validated_rows"] == 1
    assert result["windows"]["startup"]["confirmed_onsets"] == 1
    assert result["windows"]["startup"]["observed_episode_starts"] is None
    assert result["episodes"][0]["recovery"] == "unconfirmed"


@pytest.mark.parametrize(
    ("row", "issue"),
    [
        ((0, 0, 90, 100), "empty_onset_while_open"),
        ((2, 0, 90, 100), "invalid_empty_continuation"),
        ((1, 0, 90, 100), "invalid_row"),
        ((1, 21, 90, 100), "invalid_row"),
        ((1, True, 90, 100), "invalid_row"),
        ((1, 2, 90, 80), "invalid_row"),
        ((1, 2, 10, 100), "invalid_row"),
        ((1, 2, 90, 100), "invalid_row"),
        ((1, 2, UNKNOWN, UNKNOWN), "invalid_row"),
    ],
)
def test_rejects_invalid_episode_and_interval_rows(row, issue):
    pages = _pages((0, 0, 20, 110 if row == (1, 2, 90, 100) else 30), row)
    result = _assess(pages, takes=1)
    assert result["trace_issue"] == issue
    assert result["windows"]["startup"]["observed_episode_starts"] is None


def test_takes_allow_skipped_ids_and_reject_duplicate_or_backwards_ids():
    for message_id in (3, 7):
        result = _assess(_pages((1, 7, 10, 20), (1, message_id, 20, 30)), takes=2)
        assert result["trace_issue"] == "nonincreasing_taken_message_id"
        assert result["observed_successful_takes"] == 1
    good = _assess(_pages((1, 3, 10, 20), (1, 7, 20, 30)), takes=2)
    assert good["trace_complete"]
    assert good["windows"]["startup"]["observed_episode_starts"] == 0


def test_incomplete_or_mismatched_journal_keeps_explicit_unknowns():
    rows = _pages((1, 1, 10, 20), (1, 2, 20, 30), size=1)
    assert _assess(None)["trace_issue"] == "missing_pages"
    assert _assess(rows[:-1], takes=2)["trace_issue"] == "missing_rows"
    assert _assess(rows, takes=2, complete=False)["trace_issue"] == "trace_not_final"
    assert _assess(rows, takes=1)["trace_issue"] == "sender_take_count_mismatch"
    assert _assess(rows, takes=True)["trace_issue"] == "invalid_sender_take_count"
    assert _assess(rows, takes=2, drain=-1)["windows"]["drain"]["reason"] == "invalid_drain_us"


def test_unresolved_page_does_not_replace_a_later_direct_observation():
    result = _assess(
        _pages((1, 1, 20, UNKNOWN), (1, 2, 3_000_000, 3_000_010), size=1),
        takes=2,
    )
    assert result["trace_complete"]
    assert result["windows"]["assessment"]["direct_witness_ordinals"] == [1]
    assert result["windows"]["assessment"]["reason"] == "unresolved_pull_interval"
    assert result["windows"]["assessment"]["observed_episode_starts"] is None


def test_full_43_row_trace_and_finite_excess_rejection():
    rows = [(0, 0, 1, 1), (2, 0, 3_000_000, 3_000_000)]
    for message_id in range(1, 21):
        time = 3_000_000 + message_id * 1_000_000
        rows.extend(((1, message_id, time, time), (0, 0, time, time)))
    rows.append((2, 0, 60_000_000, 60_000_000))
    result = _assess(_pages(*rows, size=8), takes=20)
    assert result["validated_rows"] == 43
    assert result["trace_complete"]
    assert result["windows"]["assessment"]["observed_episode_starts"] == 20
    assert result["windows"]["drain"]["continued_empty_witness_ordinals"] == [42]
    assert result["windows"]["drain"]["observed_episode_starts"] == 0
    excess = _assess(_pages(*rows, rows[-1], size=8), takes=20)
    assert excess["trace_issue"] == "invalid_pagination"


def test_outside_declared_window_observation_is_retained_without_drain_credit():
    result = _assess(
        _pages((1, 1, 59_999_900, 59_999_999), (0, 0, 60_000_000, 60_000_100)),
        takes=1,
        drain=0,
    )
    assert result["trace_complete"]
    assert result["outside_declared_windows_ordinals"] == [1]
    assert result["windows"]["drain"]["observed_episode_starts"] is None
    assert result["episodes"][0]["recovery"] == "terminal_open"
