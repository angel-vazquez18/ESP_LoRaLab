"""Immutable operator records for a saved RF sweep C3 before/after comparison."""

import json
import os
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal

from pydantic import Field, field_validator

from . import control_v2, rf_sweeps
from .campaign_plans import digest
from .models import StrictModel
from .session_keys import require_public_metadata
from .storage import utc_now

PROFILE_MATCHED_CATALOGS = frozenset(("RF-02", "RF-03", "RF-04"))
SUPPORTED_CATALOGS = PROFILE_MATCHED_CATALOGS | {"RF-01"}
MAX_REVISIONS = 16
# Four baseline controls may each retain 100 DATA and 100 matched RTT child IDs.
MAX_RECORD_BYTES = 64 * 1024
MAX_POWER_RECORD_BYTES = 128 * 1024
SHA256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Change = Literal["unchanged", "changed", "unknown"]


class Changes(StrictModel):
    placement: Change
    environment: Change
    antenna: Change
    supply: Change
    control: Change


PowerSetting = Literal[2, 5, 8, 11, 14, 17, 20]
BoundedText = Annotated[str, Field(min_length=1, max_length=160)]


def _operator_text(value):
    if isinstance(value, str):
        if not value.isprintable():
            raise ValueError("Use bounded printable operator text")
        return value.strip()
    return value


class BoardPowerObservation(StrictModel):
    mapping_status: Literal["confirmed", "mismatch", "unavailable"]
    supported_driver_dbm: Annotated[list[PowerSetting], Field(max_length=7)]
    mapping_basis: BoundedText | None = None

    _plain = field_validator("mapping_basis", mode="before")(_operator_text)


class BenchPowerObservation(StrictModel):
    board_a: BoardPowerObservation
    board_b: BoardPowerObservation
    fixture: BoundedText | None = None
    antennas: BoundedText | None = None
    placement: BoundedText | None = None
    supply: BoundedText | None = None
    pa_or_switch_controls: BoundedText | None = None
    receiver_operating_range: BoundedText | None = None
    receiver_saturation: Literal["observed_unsaturated", "suspected_saturation", "unavailable"]
    receiver_basis: BoundedText | None = None

    _plain = field_validator(
        "fixture",
        "antennas",
        "placement",
        "supply",
        "pa_or_switch_controls",
        "receiver_operating_range",
        "receiver_basis",
        mode="before",
    )(_operator_text)


class Declaration(StrictModel):
    expected_scope_sha256: SHA256
    previous_record_sha256: SHA256 | None = None
    operator_label: Annotated[str, Field(min_length=1, max_length=80)]
    declaration: Literal["stable", "material_change", "inconclusive"]
    changes: Changes
    reason_code: (
        Literal[
            "observed_change",
            "unexplained_drift",
            "missing_comparison",
            "settings_unmatched",
            "insufficient_observations",
        ]
        | None
    ) = None
    note: Annotated[str, Field(min_length=1, max_length=500)] | None = None
    rerun_id: control_v2.UUID | None = None
    rf04_observation: BenchPowerObservation | None = None
    rf04_rerun_observation: BenchPowerObservation | None = None

    @field_validator("operator_label", "note", mode="before")
    @classmethod
    def plain_text(cls, value):
        return _operator_text(value)


def supports_case(run, case):
    return run["catalog_id"] in SUPPORTED_CATALOGS and case["group"] == "C3"


def _controls(run, case):
    before = [
        row
        for row in run["cases"]
        if row["group"] == "C1"
        and (row["direction"], row["repetition"]) == (case["direction"], case["repetition"])
    ]
    [first] = before if len(before) == 1 else [None]
    catalog = run["catalog_id"]
    if catalog in PROFILE_MATCHED_CATALOGS:
        factor, _, baseline = rf_sweeps.FACTORS[catalog]
        if not first or any(
            row.get("factor") != factor
            or row.get("value") != baseline
            or _verified_profile(run, row) is None
            for row in (first, case)
        ):
            return (
                first,
                "unavailable",
                f"The authored {catalog} baseline controls are unavailable",
                None,
            )
    saved = (run.get("sweep_comparison") or {}).get("baselines") or []
    matches = [item for item in saved if item.get("after_case_id") == case["id"]]
    [comparison] = matches if len(matches) == 1 else [None]
    if not first or not comparison:
        return first, "unavailable", "The exact saved before/after comparison is unavailable", None
    if (
        comparison.get("before_case_id") != first["id"]
        or comparison.get("direction") != case["direction"]
        or comparison.get("repetition") != case["repetition"]
    ):
        return first, "unavailable", "The saved comparison belongs to different control cases", None
    current = rf_sweeps.compare_saved_cases(run)["baselines"]
    checked = next((item for item in current if item["after_case_id"] == case["id"]), None)
    fields = ("settings_matched", "settings_match_status", "settings_match_reason", "changes")
    if checked is None or any(checked[key] != comparison.get(key) for key in fields):
        return (
            first,
            "unavailable",
            "The saved comparison does not match the retained observations",
            None,
        )
    return (
        first,
        checked["settings_match_status"],
        checked["settings_match_reason"],
        checked["changes"],
    )


def _control(case):
    if not case:
        return None
    stored = (case.get("measurements") or {}).get("readback_cohort") or {}
    return {
        "case_id": case["id"],
        "case_sha256": digest(case),
        "status": case["status"],
        "assessment": case.get("assessment"),
        "child_run_ids": case.get("run_ids", []),
        "requested_settings": case.get("requested_settings"),
        "observed_readback_status": stored.get("status"),
        "observed_readbacks": [entry["applied_context"] for entry in stored.get("cohorts", ())],
    }


def scope_for(run, case):
    if not supports_case(run, case) or not run.get("finished_at"):
        raise ValueError("Select a finished RF-01 through RF-04 C3 baseline case")
    sender, receiver = case["direction"].split("_TO_")
    first, status, reason, changes = _controls(run, case)
    catalog = run["catalog_id"]
    return {
        "procedure_id": run["id"],
        "procedure_sha256": digest(run),
        "case_id": case["id"],
        "direction": case["direction"],
        "repetition": case["repetition"],
        "roles": {"sender": sender, "receiver": receiver},
        "security": run["request"]["rf_security"],
        "before": _control(first),
        "after": _control(case),
        "settings_match_status": status,
        "settings_match_reason": reason,
        "comparison_metrics": changes,
        # Preserve the exact digests of existing RF-01 operator histories.
        **(
            {"catalog_id": catalog, "factor": rf_sweeps.FACTORS[catalog][0]}
            if catalog in PROFILE_MATCHED_CATALOGS
            else {}
        ),
        **({"acquisition": _acquisition_times(run)} if catalog in ("RF-03", "RF-04") else {}),
        **({"power": _power_scope(run, case)} if catalog == "RF-04" else {}),
    }


def _block(run, case):
    return [
        row
        for row in run["cases"]
        if (row["direction"], row["repetition"]) == (case["direction"], case["repetition"])
    ]


def _verified_profile(run, row):
    catalog = run["catalog_id"]
    factor, _, _ = rf_sweeps.FACTORS[catalog]
    _, context, _ = rf_sweeps._case_context(row)
    if context is None or context["security"] != run["request"]["rf_security"]:
        return None
    if catalog in ("RF-03", "RF-04") and context["physical_bindings"] != run["physical_bindings"]:
        return None
    requested = row.get("requested_settings")
    if requested != rf_sweeps.Radio(**{factor: row["value"]}).model_dump():
        return None
    pair = context["applied_settings"]
    for role, applied in pair.items():
        desired = requested
        if catalog == "RF-04":
            if (
                row.get("receiver_requested_power_dbm") != 2
                or applied["link"] != rf_sweeps.Link().model_dump()
            ):
                return None
            if role == context["receiver"]:
                desired = requested | {"tx_power_dbm": 2}
        if {key: applied["radio"].get(key) for key in desired} != desired:
            return None
    return pair


def _power_scope(run, case):
    members = _block(run, case)
    factor, values, baseline = rf_sweeps.FACTORS["RF-04"]
    sender, receiver = case["direction"].split("_TO_")
    expected = Counter([("C1", baseline), *(("C2", value) for value in values), ("C3", baseline)])
    scoped = []
    boards = {}
    after_control_idle = None
    complete = (
        bool(members)
        and members[0]["group"] == "C1"
        and members[-1]["group"] == "C3"
        and Counter((row["group"], row["value"]) for row in members) == expected
    )
    for row in members:
        observations = row.get("measurements") or {}
        power = observations.get("power_setting") or {}
        requested = {sender: row["value"], receiver: baseline}
        profile = _verified_profile(run, row)
        applied = (
            {role: profile[role]["radio"]["tx_power_dbm"] for role in "AB"} if profile else None
        )
        front_ends = power.get("declared_board_front_ends") or {}
        well_bound = set(front_ends) == {"A", "B"} and all(
            front_ends[role].get("selected_board_variant")
            and re.fullmatch(r"[0-9a-f]{64}", front_ends[role].get("board_reference_sha256") or "")
            for role in "AB"
        )
        if well_bound and not boards:
            boards = front_ends
        complete = complete and (
            row["status"] == "completed"
            and row.get("cleanup_verified") is True
            and row.get("factor") == factor
            and observations.get("complete_observation_cohort") is True
            and power.get("matched_driver_settings") is True
            and power.get("requested_driver_dbm") == requested
            and power.get("applied_driver_dbm") == applied == requested
            and well_bound
            and front_ends == boards
        )
        if row["group"] == "C3":
            after_control_idle = power.get("after_control_idle")
            idle = after_control_idle or {}
            nodes = idle.get("nodes") or {}
            complete = (
                complete
                and idle.get("status") == "observed"
                and set(nodes) == {"A", "B"}
                and all(
                    nodes[role].get("binding") == run["physical_bindings"][role]
                    and all(nodes[role].get(key) == profile[role][key] for key in ("radio", "link"))
                    for role in "AB"
                )
            )
        scoped.append(
            {
                "case_id": row["id"],
                "case_sha256": digest(row),
                "group": row["group"],
                "status": row["status"],
                "requested_driver_dbm": requested,
                "applied_driver_dbm": applied,
                "receiver_signal_samples": (
                    (power.get("receiver_saturation") or {}).get("rssi_samples")
                ),
                "receiver_snr_samples": (
                    (power.get("receiver_saturation") or {}).get("snr_samples")
                ),
            }
        )
    bindings = run.get("physical_bindings") or {}
    return {
        "status": "matched" if complete else "unavailable",
        "cases": scoped,
        "boards": {
            role: {"binding": bindings.get(role), "declared_front_end": boards.get(role)}
            for role in "AB"
        },
        "after_control_idle": after_control_idle,
        "runtime_physical_mapping": "unavailable",
        "runtime_receiver_saturation": "unavailable",
        "calibrated_radiated_power_dbm": None,
    }


def _power_observation_complete(power, direction, observation):
    if observation is None or power["status"] != "matched":
        return False
    sender, _ = direction.split("_TO_")
    for role, board in (("A", observation.board_a), ("B", observation.board_b)):
        declared = board.supported_driver_dbm
        required = (
            set(rf_sweeps.FACTORS["RF-04"][1])
            if role == sender
            else {rf_sweeps.FACTORS["RF-04"][2]}
        )
        if (
            not board.mapping_basis
            or board.mapping_status != "confirmed"
            or len(declared) != len(set(declared))
            or not required <= set(declared)
        ):
            return False
    return observation.receiver_saturation == "observed_unsaturated" and all(
        getattr(observation, field)
        for field in (
            "fixture",
            "antennas",
            "placement",
            "supply",
            "pa_or_switch_controls",
            "receiver_operating_range",
            "receiver_basis",
        )
    )


def _acquisition_times(run):
    return {field: run.get(field) for field in ("created_at", "finished_at")}


def _recorded_at(value):
    moment = datetime.fromisoformat(value) if isinstance(value, str) else None
    if moment is None or moment.utcoffset() is None:
        raise ValueError("RF acquisition timestamp is unavailable")
    return moment


def _checked_acquisition(run, cases, evidence):
    if evidence is None:
        raise ValueError("The RF case acquisition ledger is unavailable")
    began, ended = map(_recorded_at, _acquisition_times(run).values())
    if not began < ended:
        raise ValueError("RF acquisition timestamps are unavailable or out of order")
    previous = began
    for case in cases:
        count = case["message_count"] + case["echo_count"]
        maximum = rf_sweeps.PRESCRIBED_MESSAGES * 2
        # Numbered runs can retain both the ordinary child row and an accounting observation.
        limit = maximum * 4 + 16
        rows = evidence(run["id"], limit=limit + 1, case_id=case["id"])
        if not 1 <= count <= maximum or len(rows) > limit:
            raise ValueError("The RF case acquisition exceeds its evidence bound")
        acquired = []
        for row in rows:
            if row["run_id"] != run["id"] or row["case_id"] != case["id"]:
                raise ValueError("The RF child evidence belongs to a different case")
            document = row["document"]
            if document.get("purpose") not in ("known_data", "matched_rtt"):
                continue
            at = _recorded_at(row.get("received_at"))
            if (
                not previous <= at <= ended
                or document.get("ordinal") != len(acquired) + 1
                or document["purpose"]
                != ("known_data" if len(acquired) < case["message_count"] else "matched_rtt")
                or not document.get("cleanup_confirmed")
            ):
                raise ValueError("RF child acquisition is out of time, order, or scope")
            previous = at
            acquired.append(document["child_run_id"])
        if len(acquired) != count or acquired != case["run_ids"]:
            raise ValueError("The RF case has incomplete or foreign acquisition links")
    return began, ended


def _match_rerun(run, case, rerun, evidence):
    catalog = run["catalog_id"]
    if (
        rerun is None
        or rerun.get("catalog_id") != catalog
        or rerun["id"] == run["id"]
        or rerun.get("status") != "completed"
        or not rerun.get("finished_at")
        or (
            catalog not in ("RF-03", "RF-04")
            and datetime.fromisoformat(rerun["created_at"])
            < datetime.fromisoformat(run["finished_at"])
        )
        or rerun["request"]["rf_security"] != run["request"]["rf_security"]
    ):
        raise ValueError(f"The rerun must be a different, completed later {catalog} procedure")
    original, observed = _block(run, case), _block(rerun, case)
    factor, values, baseline = rf_sweeps.FACTORS[catalog]
    expected = Counter([("C1", baseline), *(("C2", value) for value in values), ("C3", baseline)])

    def identities(board):
        return {role: value.get("device_id") for role, value in board.items()}

    recorded = {(row["group"], row["value"]): row for row in original}
    if (
        Counter((row["group"], row["value"]) for row in observed) != expected
        or observed[0]["group"] != "C1"
        or observed[-1]["group"] != "C3"
        or Counter((row["group"], row["value"]) for row in original) != expected
        or not run["physical_bindings"]
        or identities(run["physical_bindings"]) != identities(rerun["physical_bindings"])
    ):
        raise ValueError(
            "The rerun needs the exact complete C1/C2/C3 block and role device identities"
        )
    if catalog in PROFILE_MATCHED_CATALOGS and (
        original[0]["group"] != "C1"
        or original[-1]["group"] != "C3"
        or run["request"].get("seed") != rerun["request"].get("seed")
    ):
        raise ValueError(
            f"The {catalog} rerun must repeat the original seeded before/sweep/after block"
        )
    for row in observed:
        previous = recorded[(row["group"], row["value"])]
        if (
            row["status"] != "completed"
            or not row.get("cleanup_verified")
            or not (row.get("measurements") or {}).get("complete_observation_cohort")
            or any(
                row.get(field) != previous.get(field)
                for field in (
                    "requested_settings",
                    "data_source_seed",
                    "message_count",
                    "message_bytes",
                    "echo_count",
                )
            )
        ):
            raise ValueError(
                "The rerun does not reproduce the authored workload and matched profile"
            )
        if catalog in PROFILE_MATCHED_CATALOGS:
            actual = _verified_profile(rerun, row)
            if (
                row.get("factor") != factor
                or previous.get("factor") != factor
                or actual is None
                or actual != _verified_profile(run, previous)
                or not row["run_ids"]
            ):
                label = factor.replace("_", " ")
                raise ValueError(
                    f"The {catalog} rerun needs matched applied profiles for every {label}"
                )
    if catalog in ("RF-03", "RF-04"):
        _, original_ended = _checked_acquisition(run, original, evidence)
        rerun_began, _ = _checked_acquisition(rerun, observed, evidence)
        if not original_ended < rerun_began:
            raise ValueError(
                f"The {catalog} rerun must start after the original acquisition has finished"
            )
    prior_cases = run["cases"] if catalog in ("RF-03", "RF-04") else original
    previous_children = {identifier for row in prior_cases for identifier in row["run_ids"]}
    children = [identifier for row in observed for identifier in row["run_ids"]]
    if (
        not children
        or len(set(children)) != len(children)
        or previous_children.intersection(children)
        or _controls(rerun, observed[-1])[1] != "matched"
    ):
        raise ValueError(
            "The rerun requires independent child provenance and matched baseline readback"
        )
    old_before = _control(next(row for row in original if row["group"] == "C1"))
    new_before = _control(observed[0])
    # A fresh enrollment may have a different boot and connection. Compare the applied pair only.
    old_readbacks, new_readbacks = (
        old_before["observed_readbacks"],
        new_before["observed_readbacks"],
    )
    if (
        len(old_readbacks) != 1
        or len(new_readbacks) != 1
        or (old_readbacks[0]["applied_settings"] != new_readbacks[0]["applied_settings"])
    ):
        raise ValueError("The rerun baseline applied settings do not match the original readback")
    power = None
    if catalog == "RF-04":
        if [(row["group"], row["value"]) for row in original] != [
            (row["group"], row["value"]) for row in observed
        ]:
            raise ValueError("The RF-04 rerun requires the same seeded case order")
        power = _power_scope(rerun, observed[-1])
        original_boards = _power_scope(run, case)["boards"]
        if any(
            power["boards"][role]["declared_front_end"]
            != original_boards[role]["declared_front_end"]
            for role in "AB"
        ):
            raise ValueError("The RF-04 rerun declares a different board/front-end mapping")
    return {
        "status": "verified",
        "procedure_id": rerun["id"],
        "procedure_sha256": digest(rerun),
        "case_ids": [row["id"] for row in observed],
        "before_case": _control(observed[0]),
        "after_case": _control(observed[-1]),
        **({"acquisition": _acquisition_times(rerun)} if catalog in ("RF-03", "RF-04") else {}),
        **({"power": power} if power is not None else {}),
    }


def _directory(root: Path, scope):
    key = digest([scope["procedure_id"], scope["case_id"]])
    target = root / "private_rf_controlled_evidence" / key
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("The RF evidence directory is outside the private data store")
    return target


def _history(directory, scope_sha256, max_bytes):
    records = []
    paths = sorted(directory.glob("*.json"))
    if len(paths) > MAX_REVISIONS:
        return records, "The retained history exceeds its revision bound"
    for position, path in enumerate(paths, 1):
        try:
            if path.is_symlink() or path.stat().st_size > max_bytes:
                raise ValueError("Invalid revision file")
            record = json.loads(path.read_bytes())
            core = {key: value for key, value in record.items() if key != "record_sha256"}
            previous = records[-1]["record_sha256"] if records else None
            if (
                path.name != f"{position:02d}.json"
                or record["revision"] != position
                or digest(core) != record["record_sha256"]
                or record["scope_sha256"] != scope_sha256
                or digest(record["scope"]) != scope_sha256
                or record["previous_record_sha256"] != previous
            ):
                raise ValueError("Revision does not bind to this record and scope")
            require_public_metadata(record)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return records, "A retained RF operator revision or its scope could not be verified"
        records.append(record)
    return records, None


def _record_limit(scope):
    return MAX_POWER_RECORD_BYTES if scope.get("catalog_id") == "RF-04" else MAX_RECORD_BYTES


def view(root, run, case):
    scope = scope_for(run, case)
    scope_sha256 = digest(scope)
    revisions, error = _history(_directory(root, scope), scope_sha256, _record_limit(scope))
    return {
        "scope": scope,
        "scope_sha256": scope_sha256,
        "latest_record_sha256": revisions[-1]["record_sha256"] if revisions else None,
        "availability": "unavailable" if error else "available" if revisions else "missing",
        "reason": error
        or (None if revisions else "No operator declaration retained for this comparison"),
        "revisions": revisions,
    }


def save(root, run, case, declaration, rerun=None, evidence=None):
    current = view(root, run, case)
    if (
        current["availability"] == "unavailable"
        or declaration.expected_scope_sha256 != current["scope_sha256"]
        or declaration.previous_record_sha256 != current["latest_record_sha256"]
    ):
        raise RuntimeError("RF operator history or comparison changed; reload before recording")
    if len(current["revisions"]) >= MAX_REVISIONS:
        raise ValueError("This RF case has reached its retained revision limit")
    scope = current["scope"]
    changed = set(declaration.changes.model_dump().values())
    kind = declaration.declaration
    if kind == "stable" and (
        scope["settings_match_status"] != "matched"
        or changed != {"unchanged"}
        or declaration.reason_code is not None
    ):
        raise ValueError("A stable declaration requires matched settings and unchanged controls")
    if kind == "material_change" and (
        declaration.reason_code not in ("observed_change", "unexplained_drift")
        or not declaration.note
        or (declaration.reason_code == "observed_change" and "changed" not in changed)
    ):
        raise ValueError("Document the material change or unexplained drift")
    if kind == "inconclusive" and (
        declaration.reason_code
        not in ("missing_comparison", "settings_unmatched", "insufficient_observations")
        or not declaration.note
    ):
        raise ValueError("Record the inconclusive reason and supporting explanation")
    if declaration.rerun_id is not None:
        if rerun is None or rerun.get("id") != declaration.rerun_id:
            raise ValueError("The requested controlled rerun is unavailable")
        if kind != "material_change":
            raise ValueError("Only a material-change declaration can attach a controlled rerun")
        rerun_status = _match_rerun(run, case, rerun, evidence)
    elif kind == "material_change":
        rerun_status = {
            "status": "missing",
            "reason": "A separate controlled rerun has not been linked",
        }
    else:
        rerun_status = {"status": "not_required" if kind == "stable" else "unresolved"}
    initial_power = declaration.rf04_observation
    repeated_power = declaration.rf04_rerun_observation
    if run.get("catalog_id") != "RF-04" and (initial_power or repeated_power):
        raise ValueError("Power observations belong to an RF-04 baseline case")
    if repeated_power is not None and declaration.rerun_id is None:
        raise ValueError("A repeat power observation requires a separately acquired run")
    if run.get("catalog_id") == "RF-04":
        if kind == "stable" and not _power_observation_complete(
            scope["power"], scope["direction"], initial_power
        ):
            raise ValueError(
                "A stable RF-04 statement needs mapped boards and an observed receiver basis"
            )
        if declaration.rerun_id is not None and not _power_observation_complete(
            rerun_status["power"], scope["direction"], repeated_power
        ):
            raise ValueError(
                "A controlled RF-04 rerun needs its own restored board and receiver observations"
            )
    number = len(current["revisions"]) + 1
    record = {
        "record_version": 1,
        "revision": number,
        "source": "operator_declaration",
        "recorded_at": utc_now(),
        "scope": scope,
        "scope_sha256": current["scope_sha256"],
        "previous_record_sha256": current["latest_record_sha256"],
        "declaration": declaration.model_dump(
            exclude={
                "expected_scope_sha256",
                "previous_record_sha256",
                "rf04_observation",
                "rf04_rerun_observation",
            }
        )
        | {
            key: observation.model_dump() if observation is not None else None
            for key, observation in (
                ("rf04_observation", initial_power),
                ("rf04_rerun_observation", repeated_power),
            )
            if run.get("catalog_id") == "RF-04"
        },
        "controlled_rerun": rerun_status,
        "hardware_qualified": False,
    }
    record["record_sha256"] = digest(record)
    require_public_metadata(record)
    data = json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
    if len(data) > _record_limit(scope):
        raise ValueError("RF operator record exceeds its bounded size")
    directory = _directory(root, scope)
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    with NamedTemporaryFile(dir=directory, delete=False) as staged:
        location = Path(staged.name)
        try:
            staged.write(data)
            staged.flush()
            os.fsync(staged.fileno())
            try:
                os.link(location, directory / f"{number:02d}.json")
            except FileExistsError:
                raise RuntimeError(
                    "A newer RF operator revision was retained; reload first"
                ) from None
        finally:
            location.unlink()
    return view(root, run, case)
