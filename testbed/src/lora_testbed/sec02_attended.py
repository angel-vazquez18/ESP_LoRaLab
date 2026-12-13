"""Offline review and original custody for one externally collected SEC-02 case."""

import io
import json
import os
import re
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZipFile
from zlib import error as ZipDataError

from .sec02_saved_rejection import assess_case, validate_attended_originals
from .session_keys import require_public_metadata
from .v2 import unique_object

FORMAT = "sec02_attended_bundle_v1"
MAX_BUNDLE_BYTES = 16 * 1024 * 1024
MAX_MANIFEST_BYTES = 4096
_STAGES = ("before", "fault", "after")
_MEMBERS = {"procedure.zip", *(f"{stage}.zip" for stage in _STAGES)}
_HASH = re.compile(r"[0-9a-f]{64}")


def _read_bundle(raw):
    try:
        with ZipFile(io.BytesIO(raw)) as archive:
            members = archive.infolist()
            names = {info.filename for info in members}
            if (
                len(members) != len(_MEMBERS) + 1
                or names != _MEMBERS | {"manifest.json"}
                or archive.comment
                or any(info.comment or info.orig_filename != info.filename for info in members)
                or sum(info.file_size for info in members) > MAX_BUNDLE_BYTES
                or archive.getinfo("manifest.json").file_size > MAX_MANIFEST_BYTES
            ):
                raise ValueError
            manifest = json.loads(archive.read("manifest.json"), object_pairs_hook=unique_object)
            require_public_metadata(manifest)
            if (
                set(manifest) != {"format", "procedure_id", "case_id", "trial_id", "members_sha256"}
                or manifest["format"] != FORMAT
                or set(manifest["members_sha256"]) != _MEMBERS
            ):
                raise ValueError
            originals = {}
            for name, digest in manifest["members_sha256"].items():
                data = archive.read(name)
                if not isinstance(digest, str) or not _HASH.fullmatch(digest):
                    raise ValueError
                if sha256(data).hexdigest() != digest:
                    raise ValueError
                originals[name] = data
    except (
        AttributeError,
        BadZipFile,
        EOFError,
        KeyError,
        NotImplementedError,
        RecursionError,
        RuntimeError,
        TypeError,
        ValueError,
        ZipDataError,
    ):
        raise ValueError("Invalid or changed SEC-02 attended bundle.") from None
    return manifest, originals


def _retain_bundle(root, digest, raw):
    directory = Path(root) / "sec02-attended"
    directory.mkdir(mode=0o700, exist_ok=True)
    location = directory / f"{digest}.zip"
    with NamedTemporaryFile(dir=directory, delete=False) as staged:
        temporary = Path(staged.name)
        try:
            staged.write(raw)
            staged.flush()
            os.fsync(staged.fileno())
            try:
                os.link(temporary, location)
            except FileExistsError:
                if location.is_symlink() or location.stat().st_size != len(raw):
                    raise ValueError("Retained SEC-02 bundle differs from its digest.") from None
                if location.read_bytes() != raw:
                    raise ValueError("Retained SEC-02 bundle differs from its digest.") from None
        finally:
            temporary.unlink()


def review_bundle(root, raw, *, expected_bundle_sha256=None):
    """Reassess original bytes without creating an execution or updating prior evidence."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BUNDLE_BYTES:
        raise ValueError("Select a nonempty SEC-02 bundle up to 16 MiB.")
    bundle_digest = sha256(raw).hexdigest()
    if expected_bundle_sha256 is not None and bundle_digest != expected_bundle_sha256:
        raise ValueError("The SEC-02 bundle differs from the expected SHA-256.")
    manifest, original_zips = _read_bundle(raw)
    procedure = original_zips["procedure.zip"]
    identity, child_ids, originals = validate_attended_originals(
        procedure,
        {stage: original_zips[f"{stage}.zip"] for stage in _STAGES},
        max_archive_bytes=MAX_BUNDLE_BYTES,
    )
    if any(manifest[key] != identity[key] for key in ("procedure_id", "case_id", "trial_id")):
        raise ValueError(
            "The SEC-02 bundle does not identify its original procedure case and trial."
        )
    result = {
        **assess_case(procedure, originals),
        **identity,
        "format": FORMAT,
        "bundle_sha256": bundle_digest,
        "originals": {
            stage: {
                "run_id": child_ids[stage],
                "archive_sha256": manifest["members_sha256"][f"{stage}.zip"],
            }
            for stage in _STAGES
        },
        "members_sha256": manifest["members_sha256"],
    }
    require_public_metadata(result)
    _retain_bundle(root, bundle_digest, raw)
    return result
