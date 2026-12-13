"""Load explicit private MODEL-01 C3 authority at server startup."""

import asyncio
import hashlib
import os
import platform
import sqlite3
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from time import get_clock_info
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter
from uvicorn import Config

from . import __version__
from .experiments_v2 import SHA256
from .local_voice_instrument import Identifier
from .model_host_timing_evidence import HostEnvironment
from .model_host_timing_provider import (
    HostTimingNomination,
    LocalHostTimingProvider,
    OriginRegistrationPin,
)
from .model_host_timing_store import HostTimingStore
from .model_timing_evidence import MAX_UPLOAD_BYTES, _document, _json, _sha
from .models import StrictModel
from .paths import REPOSITORY_ROOT, TESTBED_ROOT

_DIGEST = TypeAdapter(SHA256)
_FILENAME = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}\.json$")]


class _Origin(StrictModel):
    filename: _FILENAME
    pin: OriginRegistrationPin


class _StartupManifest(StrictModel):
    kind: Literal["model01_host_startup_v1"]
    host_id: Identifier
    expected_runtime_configuration_sha256: SHA256
    capture_source_id: Identifier
    prediction: _Origin
    uncertainty: _Origin
    nominations: Annotated[list[HostTimingNomination], Field(min_length=1)]


def _source_fingerprints() -> dict[str, str]:
    package = TESTBED_ROOT / "src/lora_testbed"
    sources = (
        *sorted(package.rglob("*.py")),
        TESTBED_ROOT / "uv.lock",
        REPOSITORY_ROOT / "docs/test_procedures.md",
    )
    fingerprints = {}
    for path in sources:
        with path.open("rb") as source:
            fingerprints[path.relative_to(REPOSITORY_ROOT).as_posix()] = hashlib.file_digest(
                source, "sha256"
            ).hexdigest()
    return fingerprints


def _event_loop_fingerprint():
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        factory = Config("lora_testbed.app:create_app", factory=True).get_loop_factory()
        loop = (factory or asyncio.new_event_loop)()
        loop.close()
    kind = type(loop)
    package = kind.__module__.partition(".")[0]
    return {
        "class": f"{kind.__module__}.{kind.__qualname__}",
        "distribution_version": version(package) if package in {"uvloop", "winloop"} else None,
    }


def measure_model_host_environment(
    data_dir: Path, host_id: str, *, exclusive_backend: bool, managed_hil: bool
) -> HostEnvironment:
    """Measure the current checkout, runtime and effective host startup settings."""
    clock = get_clock_info("monotonic")
    system = platform.uname()
    inputs = {
        "kind": "model01_host_runtime_v1",
        "host_version": __version__,
        "sources": _source_fingerprints(),
        "dependencies": {
            name: version(name)
            for name in (
                "anyio",
                "fastapi",
                "pydantic",
                "pydantic-core",
                "pyserial",
                "starlette",
                "uvicorn",
            )
        },
        "event_loop": _event_loop_fingerprint(),
        "python": {
            "implementation": sys.implementation.name,
            "version": platform.python_version(),
            "optimization": sys.flags.optimize,
        },
        "sqlite": sqlite3.sqlite_version,
        "platform": {
            "system": system.system,
            "release": system.release,
            "machine": system.machine,
        },
        "clock": {
            "implementation": clock.implementation,
            "monotonic": clock.monotonic,
            "adjustable": clock.adjustable,
            "resolution_s": clock.resolution,
        },
        "settings": {
            "mode": "hardware",
            "data_dir": str(data_dir.resolve(strict=True)),
            "exclusive_backend": exclusive_backend,
            "managed_hil": managed_hil,
        },
    }
    return HostEnvironment(
        host_id=host_id,
        host_version=__version__,
        runtime_configuration_sha256=_sha(_json(inputs)),
    )


def _read_private_json(directory: int, filename: str) -> bytes:
    descriptor = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or not 0 < info.st_size <= MAX_UPLOAD_BYTES
        ):
            raise ValueError("Expected a private, bounded regular file")
        raw = stream.read(MAX_UPLOAD_BYTES + 1)
    if not 0 < len(raw) <= MAX_UPLOAD_BYTES:
        raise ValueError("Expected a bounded JSON document")
    return raw


def _read_startup_inputs(path: Path, expected_digest: str):
    if not path.is_absolute() or not path.name or path.name == "..":
        raise ValueError("Use an absolute path to the private manifest")
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("Use a private server-owned manifest directory")
        raw = _read_private_json(directory, path.name)
        if _sha(raw) != expected_digest:
            raise ValueError("Startup manifest digest differs from the independent pin")
        manifest = _document(_StartupManifest, raw)
        if len({path.name, manifest.prediction.filename, manifest.uncertainty.filename}) != 3:
            raise ValueError("Use separate files for startup, prediction and uncertainty")
        prediction = _read_private_json(directory, manifest.prediction.filename)
        uncertainty = _read_private_json(directory, manifest.uncertainty.filename)
    finally:
        os.close(directory)
    return manifest, prediction, uncertainty


def _provider_from_startup_manifest(
    data_dir,
    manifest,
    prediction,
    uncertainty,
    *,
    environment: HostEnvironment,
    authority_selector_sha256: str | None = None,
):
    if (
        environment.host_id != manifest.host_id
        or environment.runtime_configuration_sha256
        != manifest.expected_runtime_configuration_sha256
    ):
        raise ValueError("MODEL-01 host runtime differs from its approved configuration")
    try:
        provider = LocalHostTimingProvider(
            HostTimingStore(data_dir),
            prediction=(manifest.prediction.pin, prediction),
            uncertainty=(manifest.uncertainty.pin, uncertainty),
            capture_source_id=manifest.capture_source_id,
            environment=environment,
            nominations=tuple(manifest.nominations),
            authority_selector_sha256=authority_selector_sha256,
        )
        provider.validate_nominations()
        return provider
    except (OSError, sqlite3.Error, TypeError, ValueError):
        raise ValueError(
            "MODEL-01 origin or nomination authorization could not be verified"
        ) from None


def load_model_host_timing_provider(
    data_dir: Path,
    *,
    manifest_path: Path,
    manifest_sha256: str,
    exclusive_backend: bool,
    managed_hil: bool,
) -> LocalHostTimingProvider:
    """Verify startup authorization and prior declaration custody without writing evidence."""
    try:
        expected = _DIGEST.validate_python(manifest_sha256, strict=True)
        manifest, prediction, uncertainty = _read_startup_inputs(manifest_path, expected)
        data_dir = data_dir.resolve(strict=True)
        info = data_dir.stat()
        if not S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ValueError("Use a server-owned data directory")
        environment = measure_model_host_environment(
            data_dir,
            manifest.host_id,
            exclusive_backend=exclusive_backend,
            managed_hil=managed_hil,
        )
    except (OSError, RuntimeError, ValueError, PackageNotFoundError):
        raise ValueError("MODEL-01 private startup configuration could not be verified") from None
    return _provider_from_startup_manifest(
        data_dir, manifest, prediction, uncertainty, environment=environment
    )
