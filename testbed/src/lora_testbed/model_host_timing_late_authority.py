"""Authenticated local MODEL-01 authority for scopes known only after connection."""

import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from stat import S_ISDIR
from typing import Annotated, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import Field, TypeAdapter

from .experiments_v2 import SHA256
from .model_host_timing_config import (
    _provider_from_startup_manifest,
    _read_private_json,
    _read_startup_inputs,
    _StartupManifest,
    measure_model_host_environment,
)
from .model_host_timing_provider import LocalHostTimingProvider
from .model_host_timing_store import HostTimingStore
from .model_timing_evidence import _document, _json, _sha
from .models import StrictModel
from .paths import REPOSITORY_ROOT, TESTBED_ROOT
from .rf_events_v2 import RunID

_RUN = TypeAdapter(RunID)
_PUBLIC_KEY = TypeAdapter(Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")])
_SIGNATURE = Annotated[str, Field(pattern=r"^[0-9a-f]{128}$")]
_SELECTOR_MAX_BYTES = 1024
_SCHEMA = """
CREATE TABLE IF NOT EXISTS model_host_timing_authority_heads (
    key_sha256 TEXT PRIMARY KEY, generation INTEGER NOT NULL, selector_sha256 TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS model_host_timing_authority_revisions (
    revision_sha256 TEXT PRIMARY KEY, manifest BLOB NOT NULL,
    prediction BLOB NOT NULL, uncertainty BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS model_host_timing_authority_runs (
    run_id TEXT PRIMARY KEY, key_sha256 TEXT NOT NULL, selector BLOB NOT NULL,
    selector_sha256 TEXT NOT NULL, revision_sha256 TEXT NOT NULL);
"""


class _Selector(StrictModel):
    kind: Literal["model01_late_authority_selector_v1"]
    generation: Annotated[int, Field(ge=1, le=2**53 - 1)]
    revision_sha256: SHA256 | None
    signature: _SIGNATURE


class LateModelHostTimingAuthority:
    """Resolve a signed revision at admission and retain it with the exact run."""

    def __init__(
        self,
        data_dir: Path,
        *,
        authority_dir: Path,
        public_key_hex: str,
        exclusive_backend: bool,
        managed_hil: bool,
    ):
        try:
            if not authority_dir.is_absolute():
                raise ValueError("Expected an absolute private authority directory")
            key = bytes.fromhex(_PUBLIC_KEY.validate_python(public_key_hex, strict=True))
            self._public_key = Ed25519PublicKey.from_public_bytes(key)
            self._key_sha256 = _sha(key)
            self._authority_dir = authority_dir
            with self._directory() as descriptor:
                info = os.fstat(descriptor)
                self._authority_identity = (info.st_dev, info.st_ino)
            data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._data_dir = data_dir.resolve(strict=True)
            info = self._data_dir.stat()
            if not S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise ValueError("Expected a server-owned data directory")
            self._runtime_sources = self._source_state()
            self._environment = measure_model_host_environment(
                self._data_dir,
                "model01-late-authority",
                exclusive_backend=exclusive_backend,
                managed_hil=managed_hil,
            )
            if self._source_state() != self._runtime_sources:
                raise ValueError("MODEL-01 host sources changed during startup")
            self._store = HostTimingStore(self._data_dir)
            with closing(self._store._open(create=True)) as db:
                db.executescript(_SCHEMA)
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            raise ValueError("MODEL-01 private late authority could not be initialized") from None
        self._active: tuple[str, LocalHostTimingProvider] | None = None

    @staticmethod
    def _source_state():
        sources = (
            *sorted((TESTBED_ROOT / "src/lora_testbed").rglob("*.py")),
            TESTBED_ROOT / "uv.lock",
            REPOSITORY_ROOT / "docs/test_procedures.md",
        )
        state = {}
        for source in sources:
            info = source.stat()
            state[source] = (
                info.st_dev,
                info.st_ino,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            )
        return state

    @contextmanager
    def _directory(self):
        descriptor = os.open(self._authority_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(descriptor)
            identity = (info.st_dev, info.st_ino)
            if (
                info.st_uid != os.geteuid()
                or info.st_mode & 0o077
                or identity != getattr(self, "_authority_identity", identity)
            ):
                raise ValueError("Private authority directory changed")
            yield descriptor
        finally:
            os.close(descriptor)

    def _authenticated_selector(self, raw: bytes) -> tuple[_Selector, bytes]:
        if type(raw) is not bytes or not 0 < len(raw) <= _SELECTOR_MAX_BYTES:
            raise ValueError("Invalid selector size")
        selector = _document(_Selector, raw)
        self._public_key.verify(
            bytes.fromhex(selector.signature), _json(selector.model_dump(exclude={"signature"}))
        )
        return selector, _json(selector.model_dump())

    def _read_selector(self) -> tuple[_Selector, bytes] | None:
        with self._directory() as descriptor:
            try:
                raw = _read_private_json(descriptor, "selector.json")
            except FileNotFoundError:
                return None
        return self._authenticated_selector(raw)

    def _require_current_selector(self, expected: bytes) -> None:
        current = self._read_selector()
        if current is None:
            raise ValueError("MODEL-01 late authority was removed before binding")
        self._observe_head(*current)
        if current[1] != expected:
            raise ValueError("MODEL-01 late authority changed before binding")

    def _observe_head(self, selector: _Selector, raw: bytes):
        head = (selector.generation, _sha(raw))
        with closing(self._store._open(create=True)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT generation, selector_sha256 FROM model_host_timing_authority_heads "
                "WHERE key_sha256=?",
                (self._key_sha256,),
            ).fetchone()
            if current is not None:
                if head == current:
                    return
                if head[0] <= current[0]:
                    raise ValueError("Obsolete MODEL-01 authority generation")
            db.execute(
                "INSERT INTO model_host_timing_authority_heads VALUES (?, ?, ?) "
                "ON CONFLICT(key_sha256) DO UPDATE SET generation=excluded.generation, "
                "selector_sha256=excluded.selector_sha256",
                (self._key_sha256, *head),
            )

    def _read_revision(self, selector: _Selector, selector_sha256: str):
        digest = selector.revision_sha256
        path = self._authority_dir / f"revision-{digest}.json"
        with self._directory() as descriptor:
            raw = _read_private_json(descriptor, path.name)
        if _sha(raw) != digest:
            raise ValueError("MODEL-01 revision bytes differ from its signed digest")
        manifest, prediction, uncertainty = _read_startup_inputs(path, digest)
        if (_sha(prediction), _sha(uncertainty)) != (
            manifest.prediction.pin.manifest_sha256,
            manifest.uncertainty.pin.manifest_sha256,
        ):
            raise ValueError("MODEL-01 revision origin bytes differ from their separate pins")
        provider = _provider_from_startup_manifest(
            self._data_dir,
            manifest,
            prediction,
            uncertainty,
            environment=self._environment.model_copy(update={"host_id": manifest.host_id}),
            authority_selector_sha256=selector_sha256,
        )
        return provider, (raw, prediction, uncertainty)

    def _retain_binding(self, run_id: str, selector: _Selector, raw: bytes, revision):
        digest = selector.revision_sha256
        with closing(self._store._open(create=True)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            selector_hash = _sha(raw)
            head = db.execute(
                "SELECT generation, selector_sha256 FROM model_host_timing_authority_heads "
                "WHERE key_sha256=?",
                (self._key_sha256,),
            ).fetchone()
            if head != (selector.generation, selector_hash):
                raise ValueError("MODEL-01 authority changed before selection")
            db.execute(
                "INSERT INTO model_host_timing_authority_revisions VALUES (?, ?, ?, ?) "
                "ON CONFLICT(revision_sha256) DO NOTHING",
                (digest, *revision),
            )
            retained = db.execute(
                "SELECT manifest, prediction, uncertainty "
                "FROM model_host_timing_authority_revisions WHERE revision_sha256=?",
                (digest,),
            ).fetchone()
            if retained != revision:
                raise ValueError("MODEL-01 retained authority differs from signed revision")
            db.execute(
                "INSERT INTO model_host_timing_authority_runs VALUES (?, ?, ?, ?, ?)",
                (run_id, self._key_sha256, raw, selector_hash, digest),
            )

    def prepare_run(self, procedure_run_id: str, planned: dict) -> int:
        """Resolve fresh late authority immediately before the original run starts."""
        if self._active is not None and self._active[0] == procedure_run_id:
            raise ValueError("MODEL-01 run already has a selected authority")
        self._active = None
        if planned.get("catalog_id") != "MODEL-01" or not any(
            case.get("group") == "C3" and case.get("ready") is True for case in planned["cases"]
        ):
            return 0
        run_id = _RUN.validate_python(procedure_run_id, strict=True)
        try:
            selected = self._read_selector()
            if selected is None:
                return 0
            selector, canonical = selected
            self._observe_head(selector, canonical)
            if selector.revision_sha256 is None:
                return 0
            if self._source_state() != self._runtime_sources:
                raise ValueError("MODEL-01 host source changed after startup")
            provider, revision = self._read_revision(selector, _sha(canonical))
            self._require_current_selector(canonical)
            count = provider.prepare_run(run_id, planned)
            if not count:
                return 0
            self._require_current_selector(canonical)
            self._retain_binding(run_id, selector, canonical, revision)
        except (InvalidSignature, OSError, RuntimeError, ValueError, sqlite3.Error):
            raise ValueError(
                "MODEL-01 late authority is invalid or does not match this run"
            ) from None
        if count:
            self._active = (run_id, provider)
        return count

    def finish_run(self, run: dict, *, procedures, radio) -> None:
        """Seal captures only with the original in-process, selected provider."""
        active = self._active
        if active is not None and active[0] == run["id"]:
            self._active = None
            active[1].finish_run(run, procedures=procedures, radio=radio)

    def load_acquisition(self, procedure_run_id: str, case_id: str, child_run_id: str):
        """Replay with the authenticated authority retained for the original run."""
        run_id = _RUN.validate_python(procedure_run_id, strict=True)
        try:
            with closing(self._store._open(create=False)) as db:
                row = db.execute(
                    "SELECT run.selector, run.selector_sha256, run.revision_sha256, "
                    "rev.manifest, rev.prediction, rev.uncertainty "
                    "FROM model_host_timing_authority_runs run "
                    "LEFT JOIN model_host_timing_authority_revisions rev USING(revision_sha256) "
                    "WHERE run.run_id=? AND run.key_sha256=?",
                    (run_id, self._key_sha256),
                ).fetchone()
            if row is None:
                return None
            selector_raw, selector_hash, revision, raw, prediction, uncertainty = row
            selector, canonical = self._authenticated_selector(selector_raw)
            if (
                canonical != selector_raw
                or _sha(selector_raw) != selector_hash
                or selector.revision_sha256 != revision
                or type(raw) is not bytes
                or _sha(raw) != revision
            ):
                raise ValueError("MODEL-01 retained authority changed")
            manifest = _document(_StartupManifest, raw)
            environment = manifest.nominations[0].scope.environment
            if (
                environment.host_id != manifest.host_id
                or environment.runtime_configuration_sha256
                != manifest.expected_runtime_configuration_sha256
            ):
                raise ValueError("MODEL-01 retained authority scope changed")
            provider = LocalHostTimingProvider(
                self._store,
                prediction=(manifest.prediction.pin, prediction),
                uncertainty=(manifest.uncertainty.pin, uncertainty),
                capture_source_id=manifest.capture_source_id,
                environment=environment,
                authority_selector_sha256=selector_hash,
            )
            acquisition = provider.load_acquisition(run_id, case_id, child_run_id)
            if acquisition is not None and not any(
                nominee.scope.case_id == case_id
                and nominee.scope.member_ordinal == acquisition.member_ordinal
                and nominee.declaration_id == acquisition.declaration_id
                for nominee in manifest.nominations
            ):
                raise ValueError("MODEL-01 retained acquisition lacks an exact signed nomination")
            return acquisition
        except (InvalidSignature, OSError, ValueError, sqlite3.Error):
            raise ValueError("MODEL-01 retained late authority could not be verified") from None
