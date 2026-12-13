# Repository architecture

One repository keeps host and firmware changes reviewable against shared wire
contracts, test vectors, procedures and hardware decisions. It does not require
both toolchains for every task. The Python project remains self-contained under
`testbed/`; ESP-IDF targets remain independently buildable under `firmware/`.

```mermaid
flowchart LR
    UI[React dashboard] --> HOST[Python backend / run lifecycle]
    CLI[CLI] --> HOST
    HOST --> ADAPTER[Bound physical adapter]
    HOST --> CHECK[Physical diagnostic procedure lifecycle]
    CHECK --> SERIAL[Physical diagnostic serial sessions]
    SERIAL --> DIAG[ESP-IDF diagnostic target]
    SERIAL --> NODE[ESP-IDF main control target]
    ADAPTER --> SERIAL
    HOST --> EVIDENCE[SQLite / raw events / artifacts / assessments]
    CONTRACT[Shared contracts / vectors / procedures] -. governs .-> HOST
    CONTRACT -. governs .-> NODE
```

Physical RF/audio/diagnostic jobs share the bound adapter and real serial
sessions. Diagnostic firmware cannot execute full RF/audio commands. The main node target provides the Milestone 1 board/control foundation in source:
strict serial control, identity/health, ownership, duplicate protection and a finite
memory operation, plus bounded RAM artifact upload/commit/readback, finite local I2S capture/playback and verified host PCM/WAV workflows. Full physical qualification remains pending; DMA/count/hash smoke checks are separate from heard output and microphone response. Its capability-based build order and completion
gates are in [node development plan](node_development_plan.md);
module implementations are not organized by experiment IDs.

## Source placement

| Location | Owns | Does not own |
| --- | --- | --- |
| `testbed/src/lora_testbed` | Host orchestration, physical sessions, persistence, assessments, CLI and HTTP/event interface | Board driver implementation or browser-local run ownership |
| `testbed/frontend` | Operator controls and evidence visualization | Serial ports or independent passing criteria |
| `firmware/lora_node` | Main composition, platform/USB modules and portable control | Host experiment scheduling and analysis |
| `firmware/diagnostic` | Existing limited physical diagnostic image | Full RF/security/audio implementation |
| `firmware/components` | Future reusable board, serial, radio, packet, security, audio and run-control modules | Implemented functionality merely because a directory is documented |
| `contracts/v2` | Shared baseline defaults, generated schemas and public vectors | Measured capability claims |
| `hardware` | Board/wiring planning manifest, sources and diagram | Automatic hardware discovery or validated drivers |
| `docs` | Requirements, status, procedures, decisions and agent task context | A replacement for source-code evidence |
| `scripts` | Cross-project generation and verification | Duplicated host/firmware domain logic |

The host is physical-only. `nodes.py` owns typed serial sessions. The implemented
`physical_adapter.py` binds requests/cleanup to device, boot and a fresh host USB
connection ID; `radio_runs.py`, `node_audio.py`, `artifact_transfers.py` and
`diagnostic_jobs.py` reuse it. Domain runners preserve their own preparation,
content checks and state transitions. The retained generic v2 client interfaces
in `adapters.py` are not an operator simulator. See
[common physical lifecycle](common_physical_lifecycle.md) for recovery, records
and checks. No virtual devices or simulator runners are operator features.

## Main firmware layout

`firmware/lora_node/main` has concrete modules for the current control foundation:

```text
main/
├── CMakeLists.txt
├── idf_component.yml
├── lora_node.c                 app_main composition
├── platform/
│   ├── esp32_platform.c        ESP-IDF identity, NVS, heap, timer and crypto callbacks
│   └── esp32_platform.h
├── transport/
│   ├── serial_transport.c         USB or UART read/tick loop and the single protocol writer
│   └── serial_transport.h
├── control/
│   ├── node_control.c          Portable commands, ownership, queues and operation state
│   └── node_control.h
├── artifacts/
│   ├── artifact_store.c        Private RAM slots, reservations, cleanup and consumer guards
│   └── artifact_store.h
├── protocol/
│   ├── strict_json.c           Bounded UTF-8/JSON validation and integer-token checks
│   ├── strict_json.h
│   ├── chunk_bytes.c           Canonical Base64 and CRC-32 for bounded chunks
│   └── chunk_bytes.h
├── audio/
│   ├── esp32_audio.c          Real bounded I2S DMA input/output
│   ├── audio_port.h           Portable driver seam
│   ├── pcm_samples.c          Explicit sample conversion and attenuation
│   └── codec_clip.c           Finite immutable artifact transforms and cleanup
└── generated/
    ├── contract_schema.h       Main-control schema digest
    └── artifact_profile.h      Generated artifact digest and resource ceilings
```

The platform fills the existing `node_platform` interface; metadata strings remain
valid for the firmware lifetime. The USB module owns the hardware loop and calls
the portable control interface. The control module uses JSON validation and the
artifact store; these portable modules do not import ESP-IDF or FreeRTOS. The store
uses injected allocation/free callbacks and never exposes uploading buffers to
consumers. Control ownership/queues/operations and store slots/bytes stay private;
callers and native tests use their small public interfaces.

CMake lists each compiled source explicitly, with `main/` as the include root;
qualified includes identify cross-directory dependencies. The generator and native
compiler fixture use these same paths. This is directory organization within one
ESP-IDF main component, not a collection of premature shared components. Radio,
audio and other future modules are added only when implementing real behavior.

The `radio/` module now isolates SX1262 command encoding, finite initialization and
revision-specific ESP-IDF GPIO/SPI. A pinned, licensed Semtech driver lives under
`radio/vendor/`; generated board metadata comes from the radio-variant reference.
Main control reports actual initialization availability without promising execution
handlers. See [radio driver](radio_driver.md).

`radio/rf_frames.c` validates fixed header/source bytes; `radio/rf_execution.c`
owns prepare reservations, both-role arm/start deadlines, bounded cleanup and
composes fragment planning, reconstruction, referenced ACKs and the bounded sender
for one finite message lifecycle and verified artifact delivery.
`radio/rf_echo.c` owns one immutable pending echo, verified reply matching,
requester-local RTT, fresh responder sequences and bounded timeout/drain. The
execution owner composes it with the same radio/security/artifact/cleanup paths.
See [verified echo behavior](verified_echo_rtt.md).

Both use the real radio port and existing owner/serial writer. The physical host
`radio_runs.py` shares bench ownership with audio/files/procedures, coordinates
receiver-first work and separates verified bytes from evidence completeness. Its
compact live snapshots avoid repeatedly sending raw records; detailed evidence
and linked readback traces remain accessible separately. `radio_accounting.py`
reconciles originals, attempts, accepted fragments, deliveries and paged missing
evidence independently of byte readback. The same physical lifecycle now handles
finite echoes; `echo_accounting.py` independently checks returned bytes and
request/reply/local-time evidence, then groups distributions by both identities,
boots and selected settings. `evidence_worker.py` joins saved-evidence work before
store closure; campaign exports and echo aggregation reuse it.

## Important existing host modules

- `app.py` and `cli.py`: entry interfaces; use the same Host and procedure paths.
- `host.py`: bench ownership and lifecycle coordination.
- `adapters.py`: compatibility checks and retained generic client interfaces.
- `physical_adapter.py`: shared connection-bound physical requests and cleanup.
- `diagnostic_jobs.py`: durable local diagnostic lifecycle and restart interruption.
- `campaign_plans.py`: immutable typed physical intent, seeded expansion/order,
  bounded linked batches and cached capability readiness. It starts no work.
- `physical_campaigns.py`: exclusive physical execution of that saved order,
  durable child/case links, pause/cancel, bounded child cleanup and interruption
  on restart. Linked selected-case reruns preserve original history and repeat
  fresh checks. It reuses existing domain runners and never resumes hardware.
- `physical_campaign_evidence.py`: bounded terminal child/file graph exports and
  offline member/count/hash verification, without device access.
- `campaign_views.py` / `frontend/src/PhysicalCampaigns.tsx`: bounded read-only
  plan/ledger views and explicit shared lifecycle actions; no browser run owner.

- `workload_assessment.py` / `workload_observations.py`: source/queue and sampled
  stage-memory reconciliation, immutable evidence and bound readback; imported
  traces never establish physical qualification.
- `workload_plots.py` and `frontend/src/WorkloadObservations.tsx`: bounded actual-row
  memory/source histories and independent full-evidence exports; clock/gap rules
  remain in the backend and physical qualification stays separate.
- `nodes.py`: physical serial sessions for the exact diagnostic or main-control
  schema; operation results and health share the existing observation store.
- `control_v2.py`: separately generated main-control schema; the original
  diagnostic and full execution schema surfaces remain distinct.
- `artifact_contract_v2.py`: typed file-transfer arguments/results, advertised
  limits and a separate generated schema. `adapters.py` and `NodeSession` enforce
  that declaration before sending file commands. Main firmware now implements all six commands; the shared host transfer service verifies exact source/readback bytes. Existing wire schemas remain unchanged.
- `artifact_transfers.py`: bounded physical file upload/download lifecycle, independently
  verified persistence, cancellation and raw evidence shared by API/CLI.
- `catalog.py`: all 23 procedures (TIME-02 marked descoped), local/pair node requirements and capability blockers.
- `procedure_runs.py`, `serial_validation.py`: bounded physical diagnostic checks,
  cancellation, partial qualification scope and durable procedure evidence.
- `analysis_v2.py`, `run_records_v2.py`, `reports_v2.py`: analysis, durable records,
  comparisons and exports. Preserve execution outcome separately from assessment.
- `frontend/src/NodeArtifacts.tsx`: inspector file controls and progress from the
  shared backend, with server-computed compatibility and verified byte downloads.
- `node_audio.py` / `audio.py`: shared finite node audio lifecycle, verified PCM/WAV inspection, explicit signal warnings and separate listening observations.
- `paths.py`: the source-checkout layout seam. Shared content resolves from the
  repository root; UI assets resolve from `testbed/frontend/dist`.

Do not add pass-through layers simply to match this document. When deepening a
module, keep its caller interface small and concentrate its rules and checks
behind that interface. Changes should reduce the knowledge required by callers.

## Contract ownership

There is one root `contracts/` directory and one root `docs/` procedure set.
Typed Python models currently define generated schemas; the root generator emits
those schemas and the diagnostic C digest. `make contracts-check` detects drift.
Future firmware bindings must be derived from these sources and tested with the
same vectors. This setup does not generate full firmware command handlers.

`procedure_runs.py` fingerprints procedure/contract documents and its current
host sources. Historical passing runs retain their original profile and provenance;
they never establish physical qualification for the current implementation.

## State and runtime data

One backend owns an active bench; one image can serve either logical node role.
Either A or B alone is sufficient for serial/local checks. RF procedures require
two distinct devices. MEM-01 and OPS-01 declare local versus RF case requirements;
future campaign preflight must derive requirements from its selected cases.
Catalog visibility never implies physical runner or firmware support.
Boot, device, run and session identity remain distinct. The main firmware's control engine
owns its finite local operation; future RF run control will extend that boundary; the host orchestrates and
assesses their evidence. The UI and CLI are callers, not competing owners.

`make serve` runs from `testbed/`, placing local state in ignored `testbed/data/`.
Use explicit data directories for tests or parallel isolated fixtures. No old
SQLite databases, raw run artifacts, live keys or hardware flash backups are
imported into source control. See `migration.md` for retained old data.

## Build and agent seams

Root `Makefile` provides stable commands while each toolchain keeps its own lock
and configuration. Root AGENTS.md routes a task to scoped instructions. Requirements,
status, hardware choices and glossary are separate documents, so agents can load
relevant context without treating every historical plan as current behavior.

Versioned interface changes require coordinated producers, consumers, generated
outputs and conformance checks. A missing firmware feature remains capability-gated;
a simulation result never establishes hardware support.

`radio/rf_fragments` owns bounded message planning and canonical indexed DATA
encoding; `rf_frames` retains source generation and the initial single-fragment
acceptance adapter. Protected header generation reserves tag capacity without
claiming encryption. See [fragment behavior](radio_fragments.md).

`radio/rf_reassembly` owns one bounded peer/session message buffer, missing-index
bitmap and hash-gated once-only delivery. Allocation/hash are platform boundaries;
wire parser validation precedes insertion. Scheduler integration is separate.

`radio/rf_ack` owns referenced ACK bytes, matching and receiver turnaround/cache
state. Receive validation/replay classification precedes scheduling; DATA insertion
and delivery remain in reconstruction. Packet modules share the allocation/hash
platform boundary declared as `rf_packet_port`.

`radio/rf_sender` owns one immutable outstanding DATA frame, airtime-aware
stop-and-wait states, bounded attempts and retained radio observations. It drives
the existing real radio API; execution owns stop/lease/shutdown integration and
message-level aggregation. ACK observations never inflate original DATA counts.

`radio/rf_faults` owns laboratory selectors, frame digests and bounded
scratch/retained storage. Execution controls admission, deadlines and cleanup.
Its receiver can drop before insertion or suppress an ACK after acceptance.
The sender keeps its original retry bytes. A prepared reverse block buffers
the originals before reordering, and extra duplicates have their own TX events. See [laboratory checks](lab_frame_faults.md).

The session-security contract maps key-bearing fields and provisioning
persistence boundaries in [security_sessions.md](security_sessions.md). Firmware
composes owned private setup, protected RF and replay checks. Shared-host setup
uses a private ephemeral owner and allowlisted callback records; rejection errors
omit input values before trace/error persistence. Public protected-frame fixtures are
independently checked with a dev-only cryptographic oracle, separate from
firmware GCM and physical security qualification.

`security/frame_crypto` imports a volatile PSA key handle and provides bounded
protected-frame seal/open/destroy. Caller output is exposed only after verified
authentication; temporary buffers are scrubbed. The actual pinned crypto source
is used in native checks, with a separate independent vector oracle. Session
key/sequence/replay orchestration remains the owner’s responsibility; see
[frame cipher](frame_crypto.md) and the following integration issues.

`security/session_crypto` binds separate private TX/RX handles and reserved
monotonic source sequences to a session/role. Execution owns its setup/retirement;
control owns secret setup-cache invalidation and raw-input cleanup.
`protocol/secure_json` installs startup-only cJSON allocation hooks that wipe
owned blocks even on parser rejection or failed allocation. Native core and
primitive checks share the pinned PSA builder in `tests/native_crypto.py`.
The shared host rejects missing GCM capability before trace callbacks; see
[session key lifetime and migration](session_key_lifecycle.md).

`security/crypto_benchmark.c` owns the separate public-vector local diagnostic,
fixed working buffers, actual PSA call timestamps and bounded pending sample page.
Control owns its serial operation/cancellation lifecycle. `crypto_benchmark_v2.py`
owns the additive schema and independent raw-page assessment; Host/API/CLI use
that same path and the existing observation store. This never borrows an ordinary
session key or radio path. See [measurement details](crypto_benchmark.md).

The private session owner now also contains the 128-frame replay bitmap and
16 accepted-DATA hashes. `rf_secure_receive` authenticates before a trusted
metadata/insertion callback and commits only its success. Protected radio execution
uses this boundary for DATA and referenced ACKs; raw header inspection never
exposes ciphertext as plaintext. The sender retains a single sealed DATA frame
for exact retries, while receivers seal new ACKs with fresh local sequences.
See [protected replay](protected_replay.md). #63 implements safe host provisioning
in `session_keys.py`; `radio_security.py` classifies retained RF/authentication
stages without inferring rejection from silence. Persistence/export/API guards
independently reject secret-bearing metadata. Immutable schema digest caches keep
state polling responsive without caching live health/capability snapshots. See
[protected host sessions](protected_host_sessions.md).

`firmware/lora_node/components/loralab_codec2` is the concrete pinned dependency
component shared with native builds. It owns mode selection, retained upstream
resources/notices and the frame-dimension query. Portable control caches the
startup query for metadata; the ESP32 platform selects the configured mode. It
now exposes finite encoding/decoding through `audio/codec_clip`; a recorded local
patch keeps phase randomisation within each context.
See [Codec 2](codec2_dependency.md) and [clip encoding](codec_encoding.md).

See [decoding](codec_decoding.md) for typed PCM publication and stage memory.
The codec clip worker owns fresh state, one-frame slices and derived artifact
publication; control composes its generic operation/ownership lifecycle. The
`codec_io_v1` supplement separates enrolled immutable codec facts from compact
current availability. `NodeSession` gates the profile/freshness and tracks results;
operator host/UI orchestration follows its own issues.

`NodeAudio` now also owns the local codec three-file job. It reuses the existing
transfer service and bench lock, stores separate codec child results and never
starts playback implicitly. Same-content capture/playback references preserve
provenance under node artifact ID reuse. See [codec workflow](codec_provenance.md).

Encoded voice now uses `rf_execution` as ordinary authenticated message content.
The sender borrows an existing committed codec artifact; the receiver publishes a
private recovered encoded artifact only after complete authenticated/hash-verified
reconstruction. Existing explicit decode/play operations remain separate. See
[protected content](protected_voice_content.md) for boundaries and compatibility.

`voice_runs.py` owns a finite secure clip composition over existing `NodeAudio`,
`ArtifactTransfers` and `RadioRuns`; it does not duplicate session key policy or
radio scheduling. Common radio requests now accept committed encoded sources.
Reference/microphone preparation, receiver decode/play, explicitly based data
comparisons and job-owned artifact retirement share the host bench lock. Compact
voice snapshots reference full child evidence. See
[secure voice workflow](secure_voice_workflows.md).

The Voice page uses `VoiceRuns.tsx` for common backend controls and saved clip
inspection. `VoiceRuns.inspect` composes linked records with current verified
file hashes/waveforms and boot-qualified local timings. Browser state retains
only selection/edit inputs; serial ownership, jobs and listening records stay
in the backend. One-way latency has no value without workflow calibration.

Optional PTT uses the portable allocation-free `input/ptt_gate` and a separate
`platform/esp32_ptt` GPIO boundary. `ptt.arm` reserves one ordinary finite capture;
existing serial ownership, operation stop/deadline and audio readback/cleanup stay
shared. The independent fingerprinted supplement gates API/CLI capture; input is
configured only by explicit per-board Kconfig. No button RF lifecycle is added.

Optional OLED observation uses `display/node_view` for a fixed nonsecret snapshot
and text/bitmap, `display/oled_panel` for bounded protocol writes and
`platform/esp32_display` for an isolated one-slot worker. The control loop never
performs or waits for display I/O. Current exact-profile worker health stays
separate from physical pixel qualification. Board-derived pins/power are opt-in.

`memory/observations` owns an opt-in finite 10 Hz observer with additional stage
samples and distinct boot/measurement/workload minima. Each opaque module reports
its own requested ranges through `memory/buffers`; composition classifies actual
regions and avoids alias totals. NodeSession validates the independent supplement
and keeps bounded recent evidence. See [named memory observations](memory_observations.md)
for tracked/untracked scope and physical acceptance.
