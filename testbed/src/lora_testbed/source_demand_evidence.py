"""Assess paged observations of actual VOICE-03 sender queue pulls."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .source_protocol_v2 import POLICY

_STARTUP_US, _DRAIN_START_US = POLICY["assessment_interval_us"]
_MESSAGE_COUNT = (
    POLICY["source_duration_us"] // POLICY["period_us"] * POLICY["frame_bytes"]
) // POLICY["message_bytes"]
_MAX_ROWS = 2 * _MESSAGE_COUNT + 3
_UNKNOWN_UPPER = 2**32 - 1
_EMPTY, _TAKEN, _STILL_EMPTY = range(3)


@dataclass(frozen=True)
class _Pull:
    index: int
    kind: int
    message_id: int
    earliest: int
    latest: int

    @property
    def earliest_phase(self) -> int:
        return int(self.earliest >= _STARTUP_US) + int(self.earliest >= _DRAIN_START_US)


def _bounded_int(value: object, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _read_pages(pages: Sequence[Mapping[str, object]] | None) -> tuple[list[_Pull], str | None]:
    rows: list[_Pull] = []
    if pages is None or not pages:
        return rows, "missing_pages"
    if len(pages) > _MAX_ROWS:
        return rows, "too_many_pages"

    total = None
    last_bounded_upper = 0
    for page in pages:
        if not isinstance(page, Mapping):
            return rows, "invalid_page"
        offset, page_total, members = page.get("offset"), page.get("total"), page.get("rows")
        if (
            not _bounded_int(page_total, 0, _MAX_ROWS)
            or (total is not None and total != page_total)
            or not _bounded_int(offset, 0, _MAX_ROWS)
            or offset != len(rows)
            or not isinstance(members, (list, tuple))
            or len(rows) + len(members) > page_total
            or (not members and (page_total != 0 or len(pages) != 1))
        ):
            return rows, "invalid_pagination"
        total = page_total
        for member in members:
            if not isinstance(member, Mapping):
                return rows, "invalid_row"
            index, kind, message_id = (
                member.get("index"),
                member.get("kind"),
                member.get("message_id"),
            )
            earliest = member.get("earliest_elapsed_us")
            latest = member.get("latest_elapsed_us")
            if (
                not _bounded_int(index, 0, _MAX_ROWS - 1)
                or index != len(rows)
                or not _bounded_int(kind, _EMPTY, _STILL_EMPTY)
                or not _bounded_int(
                    message_id, 1 if kind == _TAKEN else 0, _MESSAGE_COUNT if kind == _TAKEN else 0
                )
                or not _bounded_int(earliest, 0, _UNKNOWN_UPPER - 1)
                or not _bounded_int(latest, earliest, _UNKNOWN_UPPER)
                or (rows and earliest < rows[-1].earliest)
                or latest < last_bounded_upper
            ):
                return rows, "invalid_row"
            rows.append(_Pull(index, kind, message_id, earliest, latest))
            if latest != _UNKNOWN_UPPER:
                last_bounded_upper = latest
    return rows, None if len(rows) == total else "missing_rows"


def _episodes(rows: list[_Pull]) -> tuple[list[dict], list[_Pull], int, str | None]:
    episodes: list[dict] = []
    open_episode = None
    last_taken = takes = 0
    for pull in rows:
        if pull.kind == _EMPTY:
            if open_episode is not None:
                return episodes, rows[: pull.index], takes, "empty_onset_while_open"
            open_episode = {
                "onset": pull.index,
                "continued_empty": [],
                "successful_take": None,
                "message_id": None,
                "recovery": "unconfirmed",
            }
            episodes.append(open_episode)
        elif pull.kind == _STILL_EMPTY:
            if open_episode is None or pull.earliest_phase <= rows[pull.index - 1].earliest_phase:
                return episodes, rows[: pull.index], takes, "invalid_empty_continuation"
            open_episode["continued_empty"].append(pull.index)
        else:
            if pull.message_id <= last_taken:
                return episodes, rows[: pull.index], takes, "nonincreasing_taken_message_id"
            last_taken = pull.message_id
            takes += 1
            if open_episode is not None:
                open_episode.update(
                    successful_take=pull.index, message_id=pull.message_id, recovery="observed"
                )
                open_episode = None
    return episodes, rows, takes, None


def _window(rows: list[_Pull], first: int, end: int, trace_issue: str | None) -> dict:
    direct, uncertain = [], []
    if first < end:
        for pull in rows:
            if pull.earliest >= end or pull.latest < first:
                continue
            if pull.earliest >= first and pull.latest < end:
                direct.append(pull)
            else:
                uncertain.append(pull)

    confirmed = sum(pull.kind == _EMPTY for pull in direct)
    possible = sum(pull.kind == _EMPTY for pull in uncertain)
    reason = trace_issue
    if reason is None:
        if first == end:
            reason = "empty_window"
        elif any(pull.latest == _UNKNOWN_UPPER for pull in uncertain):
            reason = "unresolved_pull_interval"
        elif possible:
            reason = "onset_crosses_window_boundary"
        elif not direct:
            reason = "no_observed_pull_opportunity"
    return {
        "elapsed_us_half_open": [first, end],
        "availability": "observed" if reason is None else "unavailable",
        "reason": reason,
        "confirmed_onsets": confirmed,
        "possible_additional_onsets": possible,
        "observed_episode_starts": confirmed if reason is None else None,
        "direct_witness_ordinals": [pull.index for pull in direct],
        "boundary_uncertain_ordinals": [pull.index for pull in uncertain],
        "continued_empty_witness_ordinals": [
            pull.index for pull in direct if pull.kind == _STILL_EMPTY
        ],
    }


def assess_sender_demand(
    pages: Sequence[Mapping[str, object]] | None,
    *,
    taken_messages: int,
    drain_us: int,
    trace_complete: bool,
) -> dict:
    """Return observed empty-pull episodes from one bound sender's final journal.

    The caller verifies sender custody and terminal trace completion. Normalized
    pages must repeat the final row total. Row bounds are inclusive source elapsed
    microseconds; a UINT32_MAX upper is unresolved. A continued-empty row witnesses
    an existing episode and does not start another. A take recovers an open
    episode, without establishing transmission, delivery, or playback.
    """
    rows, page_issue = _read_pages(pages)
    episodes, prefix, takes, episode_issue = _episodes(rows)
    issue = page_issue or episode_issue
    if issue is None:
        if trace_complete is not True:
            issue = "trace_not_final"
        elif not _bounded_int(taken_messages, 0, _MESSAGE_COUNT):
            issue = "invalid_sender_take_count"
        elif takes != taken_messages:
            issue = "sender_take_count_mismatch"

    if episodes and episodes[-1]["recovery"] == "unconfirmed" and issue is None:
        episodes[-1]["recovery"] = "terminal_open"

    windows = {
        "startup": _window(prefix, 0, _STARTUP_US, issue),
        "assessment": _window(prefix, _STARTUP_US, _DRAIN_START_US, issue),
    }
    outside = None
    if _bounded_int(drain_us, 0, POLICY["maximum_drain_us"]):
        drain_end = _DRAIN_START_US + drain_us
        windows["drain"] = _window(prefix, _DRAIN_START_US, drain_end, issue)
        outside = [pull.index for pull in prefix if pull.earliest >= drain_end]
    else:
        windows["drain"] = _window(prefix, _DRAIN_START_US, _DRAIN_START_US, "invalid_drain_us")
        windows["drain"]["elapsed_us_half_open"] = None

    return {
        "scope": "observed_rf_sender_queue_pulls",
        "trace_complete": issue is None,
        "trace_issue": issue,
        "validated_rows": len(prefix),
        "observed_successful_takes": takes,
        "reported_successful_takes": (
            taken_messages if _bounded_int(taken_messages, 0, _MESSAGE_COUNT) else None
        ),
        "episodes": episodes,
        "outside_declared_windows_ordinals": outside,
        "windows": windows,
    }
