"""Review bounded external SEC-02 bundles with original fixture archives."""

import io
import json
import stat
from hashlib import sha256
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from fastapi.testclient import TestClient
from test_sec02_saved_rejection import archived_case, packed, zip_export

from lora_testbed.app import create_app
from lora_testbed.sec02_attended import FORMAT, MAX_BUNDLE_BYTES, review_bundle

STAGES = ("before", "fault", "after")
ENDPOINT = "/api/procedures/sec-02/evaluate-saved"


def read_zip(raw):
    with ZipFile(io.BytesIO(raw)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def make_zip(files, *, extra=None):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        if extra is not None:
            archive.writestr(*extra)
    return buffer.getvalue()


def fixture_bundle(*, group="C1", direction="A_TO_B", issue=None):
    case, archives = archived_case(issue, group=group, direction=direction)
    saved = read_zip(case)
    procedure = json.loads(saved["procedure.json"])
    trial = json.loads(saved["evidence.jsonl"])["document"]
    originals = {
        "procedure.zip": case,
        **{f"{stage}.zip": archives[trial["children"][stage]] for stage in STAGES},
    }
    identity = {
        "format": FORMAT,
        "procedure_id": procedure["id"],
        "case_id": procedure["cases"][0]["id"],
        "trial_id": trial["trial_id"],
    }
    return identity, originals


def seal(identity, originals):
    return make_zip(
        {
            "manifest.json": packed(
                {
                    **identity,
                    "members_sha256": {
                        name: sha256(raw).hexdigest() for name, raw in originals.items()
                    },
                }
            ),
            **originals,
        }
    )


def update_nested(originals, name, change):
    members = read_zip(originals[name])
    manifest_name = "manifest.json" if name == "procedure.zip" else "sha256.json"
    manifest = json.loads(members.pop(manifest_name))
    change(members)
    originals[name] = zip_export(members, manifest_name, manifest.get("scope"))


@pytest.mark.parametrize(("group", "direction"), [("C1", "A_TO_B"), ("C2", "B_TO_A")])
def test_complete_attended_bundle_reassesses_and_retains_exact_originals(
    tmp_path, group, direction
):
    identity, originals = fixture_bundle(group=group, direction=direction)
    raw = seal(identity, originals)
    digest = sha256(raw).hexdigest()
    report = review_bundle(tmp_path, raw, expected_bundle_sha256=digest)
    assert report["outcome"] == "pass"
    assert report["hardware_qualified"] is False
    assert {key: report[key] for key in identity} == identity
    assert (report["group"], report["direction"]) == (group, direction)
    assert report["bundle_sha256"] == digest
    assert report["procedure_archive_sha256"] == sha256(originals["procedure.zip"]).hexdigest()
    for stage in STAGES:
        assert report["originals"][stage] == {
            "run_id": report["archives"][stage]["run_id"],
            "archive_sha256": sha256(originals[f"{stage}.zip"]).hexdigest(),
        }
    retained = tmp_path / "sec02-attended" / f"{digest}.zip"
    assert retained.read_bytes() == raw
    assert stat.S_IMODE(retained.stat().st_mode) == 0o600
    assert stat.S_IMODE(retained.parent.stat().st_mode) == 0o700
    before = retained.stat().st_ino, retained.stat().st_mtime_ns
    assert review_bundle(tmp_path, raw) == report
    assert (retained.stat().st_ino, retained.stat().st_mtime_ns) == before


def test_original_inconclusive_receiver_evidence_is_retained(tmp_path):
    identity, originals = fixture_bundle(issue="missing_decision")
    raw = seal(identity, originals)
    report = review_bundle(tmp_path, raw)
    assert report["outcome"] == "inconclusive"
    assert report["hardware_qualified"] is False
    assert report["finding"] == "retained_receiver_decision"
    assert (tmp_path / "sec02-attended" / f"{sha256(raw).hexdigest()}.zip").read_bytes() == raw


@pytest.mark.parametrize(
    "problem",
    [
        "changed_bundle",
        "changed_manifest",
        "foreign_case",
        "swapped_stage",
        "wrong_wire",
        "missing_stage",
        "extra_member",
        "duplicate_member",
        "traversal",
        "nested_hash",
        "nested_payload",
        "nested_traversal",
        "nested_metadata_secret",
        "nested_auxiliary_secret",
        "nested_late_wire_secret",
        "oversize_nested",
    ],
)
def test_rejects_unbound_unsafe_or_changed_originals(tmp_path, problem):
    identity, originals = fixture_bundle()
    raw = seal(identity, originals)
    expected = None
    match = "SEC-02"
    if problem == "changed_bundle":
        expected = "0" * 64
        match = "expected SHA-256"
    elif problem in ("changed_manifest", "extra_member", "duplicate_member", "traversal"):
        files = read_zip(raw)
        if problem == "changed_manifest":
            files["before.zip"] = b"changed"
        elif problem == "extra_member":
            files["other.zip"] = b"extra"
        elif problem == "duplicate_member":
            with pytest.warns(UserWarning, match="Duplicate name"):
                raw = make_zip(files, extra=("after.zip", files["after.zip"]))
        else:
            files["../after.zip"] = files.pop("after.zip")
        if problem != "duplicate_member":
            raw = make_zip(files)
    else:
        if problem == "foreign_case":
            identity["case_id"] = "SEC-02-999-C1-ciphertext_bit"
        elif problem == "swapped_stage":
            originals["before.zip"], originals["fault.zip"] = (
                originals["fault.zip"],
                originals["before.zip"],
            )
        elif problem == "missing_stage":
            del originals["after.zip"]
        elif problem == "wrong_wire":
            identity, originals = fixture_bundle(issue="wire_substitution")
        elif problem == "nested_hash":
            identity, originals = fixture_bundle(issue="bad_child_manifest")
        elif problem == "nested_payload":
            update_nested(originals, "after.zip", lambda files: files.update({"payload.bin": b"x"}))
        elif problem == "nested_traversal":
            update_nested(originals, "before.zip", lambda files: files.update({"../p": b"x"}))
        elif problem == "nested_metadata_secret":
            update_nested(
                originals,
                "procedure.zip",
                lambda files: files.update(
                    {
                        "provenance.json": packed({"session_keys": ["secret-fixture"]}),
                    }
                ),
            )
        elif problem == "nested_auxiliary_secret":
            update_nested(
                originals,
                "after.zip",
                lambda files: files.update(
                    {
                        "transfers/B.json": packed({"private_keys": ["secret-fixture"]}),
                    }
                ),
            )
        elif problem == "nested_late_wire_secret":

            def append_forbidden_wire(files):
                name = next(name for name in files if name.endswith(".ndjson"))
                files[name] += packed({"rx_key_hex": "secret-fixture"}) + b"\n"

            update_nested(originals, "after.zip", append_forbidden_wire)
            child = read_zip(originals["after.zip"])
            wire = next(name for name in child if name.endswith(".ndjson"))

            def rebind_wire(files):
                row = json.loads(files["evidence.jsonl"])
                row["document"]["child_wire_sha256"]["after"] = sha256(child[wire]).hexdigest()
                files["evidence.jsonl"] = packed(row) + b"\n"

            update_nested(originals, "procedure.zip", rebind_wire)
        elif problem == "oversize_nested":
            update_nested(
                originals,
                "procedure.zip",
                lambda files: files.update(
                    {
                        "cases.csv": b"x" * MAX_BUNDLE_BYTES,
                    }
                ),
            )
        raw = seal(identity, originals)
    with pytest.raises(ValueError, match=match) as problem:
        review_bundle(tmp_path, raw, expected_bundle_sha256=expected)
    assert "secret-fixture" not in str(problem.value)
    assert not (tmp_path / "sec02-attended").exists()


def test_refuses_changed_existing_custody_without_rewriting(tmp_path):
    identity, originals = fixture_bundle()
    raw = seal(identity, originals)
    report = review_bundle(tmp_path, raw)
    retained = tmp_path / "sec02-attended" / f"{report['bundle_sha256']}.zip"
    changed = b"x" * len(raw)
    retained.write_bytes(changed)
    with pytest.raises(ValueError, match="Retained SEC-02 bundle differs"):
        review_bundle(tmp_path, raw)
    assert retained.read_bytes() == changed
    assert sorted(retained.parent.iterdir()) == [retained]


def test_http_review_preserves_imported_custody_without_creating_runs(tmp_path, monkeypatch):
    identity, originals = fixture_bundle(group="C2", direction="B_TO_A")
    raw = seal(identity, originals)
    digest = sha256(raw).hexdigest()
    with TestClient(create_app(tmp_path)) as client:
        host = client.app.state.host

        def unexpected(*args, **kwargs):
            pytest.fail("Attended review must not start work or access the bench")

        monkeypatch.setattr(host.radio, "preflight", unexpected)
        monkeypatch.setattr(host.procedures, "save", unexpected)
        response = client.post(
            ENDPOINT,
            params={"expected_bundle_sha256": digest},
            content=raw,
            headers={"Content-Type": "application/zip"},
        )
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Content-SHA256"] == sha256(response.content).hexdigest()
        assert response.json()["outcome"] == "pass"
        assert response.json()["hardware_qualified"] is False
        assert response.json()["case_id"] == identity["case_id"]
        assert not host.procedures.runs()
        assert not host.radio.busy
        assert (tmp_path / "sec02-attended" / f"{digest}.zip").read_bytes() == raw
        bad_pin = client.post(
            ENDPOINT,
            params={"expected_bundle_sha256": "0" * 64},
            content=raw,
            headers={"Content-Type": "application/zip"},
        )
        assert bad_pin.status_code == 422
        oversized = client.post(
            ENDPOINT,
            content=(b"x" * (MAX_BUNDLE_BYTES // 2 + 1) for _ in range(2)),
            headers={"Content-Type": "application/zip"},
        )
        assert oversized.status_code == 413
        wrong_type = client.post(ENDPOINT, content=raw)
        assert wrong_type.status_code == 415
        assert sorted(path.name for path in (tmp_path / "sec02-attended").iterdir()) == [
            f"{digest}.zip"
        ]


def test_bundle_accepts_selected_case_zip_from_existing_export(tmp_path, monkeypatch):
    identity, originals = fixture_bundle()
    files = read_zip(originals["procedure.zip"])
    run = json.loads(files["procedure.json"])
    row = json.loads(files["evidence.jsonl"])
    run.pop("export_scope")
    run.update(
        created_at="2026-12-11T22:00:00Z",
        finished_at="2026-12-11T22:00:01Z",
        mode="hardware",
        transport="physical USB serial",
        timing_basis="node clock",
    )
    with TestClient(create_app(tmp_path / "origin")) as origin:
        host = origin.app.state.host
        host.procedures.save(run)
        host.procedures.append(run["id"], identity["case_id"], row["document"])
        stage_archives = {
            row["document"]["children"][stage]: originals[f"{stage}.zip"] for stage in STAGES
        }
        monkeypatch.setattr(host.radio, "export", stage_archives.__getitem__)
        response = origin.get(
            f"/api/procedures/runs/{run['id']}/export/zip",
            params={"case_id": identity["case_id"]},
        )
        assert response.status_code == 200, response.text
    originals["procedure.zip"] = response.content
    assert {
        "cases.csv",
        "provenance.json",
        f"case-evidence/{identity['case_id']}/sec02-saved-rejection.json",
    } <= read_zip(response.content).keys()
    raw = seal(identity, originals)
    with TestClient(create_app(tmp_path / "review")) as reviewer:
        response = reviewer.post(ENDPOINT, content=raw, headers={"Content-Type": "application/zip"})
        assert response.status_code == 200, response.text
        assert response.json()["outcome"] == "pass"
        assert not reviewer.app.state.host.procedures.runs()
