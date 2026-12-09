# Consolidated implementation status

Updated December 9, 2026. The host is now physical-only by user decision, replacing
the earlier simulation-first direction. All 23 CDR procedures, including voice,
remain required. See the [checklist](experiment_implementation_checklist.md).

## December 9 — Synchronized sprint baseline

The local development branch `dev/coordinated-implementation` includes fetched
`origin/main` at `584d84dfdca9`, the approved PR #274 changes and the managed
bench checkpoints. The upstream was already an ancestor. The
[synchronization handoff](tasks/synchronized-sprint-baseline.md) records Homar's
merged contributions, remaining procedure and release evidence, and proposed
worker assignments. Updated physical authorization remains an execution gate.

## December 9 — Multi-agent and managed bench software pilot

PR #274 head `47776604ec5f` is the approved integration base. The lead integrated
native Codex roles, four-worker task claims, isolated firmware provenance and one
managed bench owner through the existing backend. Parallel Desktop work and a
CLI spawn-and-wait smoke succeeded. The CLI did not expose custom role selection
in that smoke. The 1,247-test host suite, 44 tooling tests, static checks,
dashboard build and isolated ESP-IDF v6.0.2 V4.3 playback build passed. See the [pilot record](tasks/multi-agent-pilot.md)
and [operator runbook](multi_agent_operations.md).

Both USB endpoints enumerated. The existing backend reported ownership errors.
The cached firmware identity is `30717ed`; fresh device health, managed
deployment and restore still require attended validation. No physical project
qualification was added by the software pilot.

## December 9 — Attended USB-only pilot

Managed enrollment verified both devices on build `30717ed`. Both completed
three serial health cycles with advancing uptime and stable ownership on their
enrolled boots. Partial IF-01 run `ea9a4f3d-7a02-42a3-aeb5-e633cc65ecb7` passed,
and all four exported evidence members matched their SHA-256 checks.
The managed backend released both ports and restored the normal dashboard.

Both nodes reported USB resets during enrollment and remained on the new
boots throughout the measurement. Boot-preserving enrollment, full IF-01
qualification and managed deployment remain open. See the
[pilot record](tasks/multi-agent-pilot.md#attended-usb-pilot).

## November 27 — Merge-review cancellation corrections

Global Stop now cancels the owning procedure before its nested lab trial, so a
stopped trial cannot advance to another RF case. Procedure-stop endpoints release
the bench lock before awaiting nested cleanup. Repeated Stop calls cancel the
procedure once and shield cleanup from cancellation of an HTTP caller.

Four isolated cancellation regression cases pass. The Windows review host used
import-only placeholders for unavailable POSIX modules; these cases do not use
file locking, resource accounting, serial ports or firmware fixtures. The full
host/native suite and ESP-IDF target builds remain unverified on this host because
their POSIX/native toolchain prerequisites are unavailable. Lint, dashboard build
and formatting, generated contracts, repository invariants and pinned Codec 2
resource checks pass. No physical qualification or flashing was performed.

## December 9 — Bidirectional RF bench check

The first 64-byte run exposed the ESP32-S3's 64-byte SPI transaction limit
without DMA. Firmware now uses DMA for the full SX1262 buffer command.
Both physical V4.3 nodes passed 64- and 215-byte known-data runs in both
directions at 915 MHz. The testbed verified CRC, exact bytes, export member
hashes and idle cleanup for all four runs. See the
[bench record](radio_driver.md#december-9-bench-check). These results cover
single-frame transfer. Full IF-02 qualification remains open.

## November 27 — Radio readiness and board profiles

Two USB-connected boards reported firmware `b96c0ca-dirty` with radio
unavailable and no RF execution profile. The matching source tree predates
the radio driver. The Bench overview and RF preflight now surface the
reason for an unavailable radio. Firmware distinguishes an unselected
profile, driver startup failures and an absent driver. Explicit build
defaults select the V4.2 or V4.3 R2 profile. Both bench boards electrically matched
V4.3. Measuring Node A exposed a second blocker. Its SX1262 reported RC standby
with status 1, which the startup check rejected. Build `9910695` accepts the
measured response and reports the failed step on future startup errors.

Both physical devices run the corrected build. The testbed preflight passed, both
returned the applied 915 MHz configuration from standby, and the dashboard
showed two ready radios with the correct USB ports. The V4.3 build supports speaker
playback. Microphone capture needs the WS wiring moved off RF control GPIO5.
The [radio bring-up notes](radio_driver.md#review-and-verification) record the
test settings and remaining antenna and RF verification.

## November 27 — Shared-session packet matrix

The PKT-02 runner now uses one protected session per case and preserves
frame-sequence ranges and exact readback for every numbered message.
Native matrix checks verify a drop and successful follow-up in the same
session, deliberate duplicate and reorder observations, and session
cleanup when cancelled between messages. Physical execution requires
matching v7 images and remains open.

## November 27 — Numbered messages in one protected session

Firmware accepts an opt-in sequence of bounded known-data preparations under
one security session. Native checks cover ten messages in each direction at
16, 64, 160 and 199-byte fragment capacities, including a dropped fragment in
message 3, intact recovery in message 4, and preserved replay state.

## November 27 — Rolling clock evidence

TIME-02 can now assess rolling 32-edge fits from one saved continuous capture.
Each frame records the window available at its TX command. A newer ineligible
fit excludes its dependent frames. Live pulse acquisition remains open.

## November 27 — Replay window continuity

SEC-03 C2 plans 132 originals per case. The isolated firmware test verifies a
continuous receive window, one explicit too-old result and fresh delivery
under the same session state. The physical retained-session runner remains open.

## November 27 — Protected ACK rejection

The sender distinguishes authenticated ACKs with a wrong DATA reference from
bad-tag input and retains the receive timestamp. Native checks verify the
outstanding DATA, original deadline, exact retry and matching ACK recovery.

## November 27 — Reordered fragment evidence

PKT-02 C4 now checks the complete planned order across confirmed sender
attempts, matching CRC-valid arrivals, and receiver insertions.

## November 27 — Duplicate fragment evidence

The PKT-02 duplicate case now requires exactly two arrivals of the selected
frame, its original insertion, and a rejection tied to the later arrival.

## November 27 — Missing fragment evidence

ACK-disabled drop assessment now verifies the source archive fingerprint,
every other accepted index, the exact missing report and the receiver timeout.
A confirmed partial delivery fails the case.

## November 27 — Intact packet evidence

PKT-02 C1 now independently rechecks both archived byte artifacts and the
observed fragment lengths at four fragment capacities. Per-message records
include separate session identities. Same-session cohorts remain open.

## November 27 — Saved clock evidence review

TIME-02 accepts saved pulse and frame evidence in the dashboard and
CLI. The report keeps the exact file fingerprint, separate receiver
phases, and reasons for excluding samples. See
[the timing review](clock_analysis.md).

## November 27 — Microphone-origin RF voice review

VOICE-02 C2 reviews protected microphone-origin runs in both
directions. It checks the saved capture, receiver bytes and playback,
independent matched data transfers, and the operator listening record.
See [the two-node voice matrix](voice_matrix.md).

## November 27 — Local microphone, codec and recovery cases

VOICE-01 reviews saved raw and codec playback against the original
microphone bytes and an explicit listening record. The negative
controls verify malformed input, cancellation, fresh capture and
restored idle state. See [the one-node audio matrix](local_voice_matrix.md).

## November 26 — Matched protected transfer measurements

SEC-01 compares DATA frame sizes, unique-original delivery and verified
payload goodput in matched unprotected and AES-GCM runs. The saved
comparison counts missing pairs and timing windows. See
[the comparison procedure](content_series.md).

## November 26 — Dashboard navigation and reload

IF-03 C5 records dashboard navigation and reloads during its active
campaign and verifies continuity against the retained trial and radio
records. See [dashboard continuity](integration_matrices.md#if-03-dashboard-navigation-and-reload).

## November 26 — Full campaign restart review

IF-03 C6 previews the prescribed campaign for each active/paused restart.
Its saved review checks the plan and case order, protects the interrupted
history, and verifies an explicit fresh transfer. See
[IF-03 restart](integration_matrices.md#if-03-active-and-paused-campaign-restart).

## November 26 — Board reset and stale boot review

OPS-01 C2 joins an interrupted protected transfer, raw stale-boot and
idle-state readbacks, and a fresh protected transfer with independent
keys and bytes. See [board reset and stale boot](ops_matrix.md#board-reset-and-stale-boot).

## November 26 — USB interruption review

OPS-01 C1 retains serial I/O failure evidence for the exact owned
connection, confirms bounded peer cleanup, and verifies the saved bytes
from an explicit fresh transfer. See [USB loss and reconnect](ops_matrix.md#usb-loss-and-reconnect).

## November 26 — Active and paused host restart review

OPS-01 C3 links an interrupted campaign and an explicit selected-case
rerun across a host restart. It checks fresh ownership and preflight,
re-verifies archived radio data, and preserves the original checkpoint
and cleanup outcome. See [restart review](ops_matrix.md#active-and-paused-host-restart).

## November 26 — Missing receive evidence

OPS-01 C5 verifies that one missing host observation leaves an explicit
sequence gap and excludes the child from RF loss and rate accounting.
The case also verifies the saved bytes and a fresh transfer. See
[the telemetry-gap procedure](ops_matrix.md#missing-receive-observation).

## November 26 — Recovery after control rejection and timeout

OPS-01 C4 now runs invalid-configuration and withheld-reply cases in
both directions. Each verifies a known-data transfer before and after
the control, and confirms preserved settings and idle state. See
[control recovery](ops_matrix.md#control-rejection-and-timeout-recovery).

## November 26 — Idle and loaded bench stability

OPS-01 C6 collects raw 1 Hz health events from both owned nodes,
schedules a bounded known-data transfer each minute in the loaded
case, and retains partial evidence on stop. See
[the stability procedure](ops_matrix.md#idle-and-loaded-stability).

## November 25 — Saved voice listening review

VOICE-04 now exposes coded playback, checked WAV waveforms, listening
ratings and downloadable review evidence in the dashboard. Stage plots
group node-local durations by source, direction and radio/link setting.
See [saved voice review](voice_quality.md) for the evidence workflow.

## November 25 — Finite transfer rates

Known-data and RF sweep records now keep unique accepted bytes and verified
message bytes as independent numerators. Each rate requires a reconciled
sender transfer window. Host elapsed time remains separate. See
[transfer-rate definitions](radio_execution.md#finite-transfer-rates).

## November 25 — Airtime residual review

MODEL-01 saved frame and message observations now support a separate
predicted/observed and residual view with configuration filtering and a
hashed CSV. The report preserves the two capture bases and leaves
instrumented agreement pending. See [airtime model review](model_series.md).

## November 25 — Sustained encoded voice runner

VOICE-03 now uses the common radio lifecycle to run the finite producer
from a verified encoded reference. The saved result joins the sender's
3,000 frame observations and queue history with the independently checked
24,000-byte receiver archive. Native tests cover the host workflow and
missing worker preflight. Full bench repetitions and calibrated in-window
delivery still require physical evidence. See [VOICE-03](sustained_voice.md).

## November 25 — Round-trip comparisons for RF sweeps

RF sweeps can now run companion echoes with matched per-role settings.
The saved dashboard and CSV keep requester-local RTT, verified samples
and excluded timeouts separate from delivery and transmit measurements.
RF-02 through RF-04 include the companion series in their default plans.
See [RF sweep timing](rf_sweeps.md#matched-round-trip-delay).

## November 25 — Controlled echo timeout

TIME-01 C2 stops the prepared responder before arming and waits for the
requester's real bounded timeout. Two intact echoes bracket the case
and prove recovery. The timeout is retained with unavailable RTT. See
[round-trip case instructions](timed_series.md).

## November 25 — Firmware packet-size rejection

PKT-01 C3 now checks the firmware's max-plus-one reply in the selected
security profile. Saved cases retain proof of idle state and a verified
64-byte recovery transfer. The protected case retires the original
session before allocating fresh keys for recovery. See
[packet boundary procedures](content_series.md).

## November 25 — Memory cleanup after cancellation and failure

MEM-01 C5 now stops an allocated transfer before arming and exercises a
known missing fragment on lab firmware. Pre-session and post-cleanup
memory samples establish whether both nodes returned to declared bounds.
A verified 64-byte transfer checks recovery on the same pair. See
[the recovery procedure](memory_matrix.md#c5-cancellation-and-failed-workload-recovery).

## November 25 — Oversized request memory check

MEM-01 C4 now sends the pair's advertised maximum plus one to the
limiting firmware, requires `RESOURCE_LIMIT` before arming and verifies a
fresh 64-byte transfer. Native checks passed in both directions. See
[the refusal procedure](memory_matrix.md#c4-oversized-preparation).

## November 25 — Audio stage memory

MEM-01 C3 now records local capture, codec and playback memory, plus
paired reassembly and integrated voice. Observations link each stage to
its command or radio run and calculate sampled heap changes against the
preceding baseline. Native checks cover reassembly without receiver
playback, integrated playback and capture cancellation. See
[sampled memory procedures](memory_matrix.md#c3-audio-stages).

## November 25 — RF comparison and baseline review

Saved RF sweeps now expose each direction and repetition, the metric
range and median, and paired before/after baseline changes. The CSV in
the procedure archive preserves each repetition and its case reference.
Native tests checked missing evidence and matched controls, and the
browser verified metric switching and baseline details. See [RF sweeps](rf_sweeps.md).

## November 25 — RF delivery and unresolved observations

RF-01 through RF-04 now retain independently proven delivery and
bounded non-delivery. The testbed reports a complete-cohort delivery
ratio, useful bits per active TX second and the available signal
sample count. Missing evidence stays unresolved. A native fixture
verified one dropped and two intact RF-02 settings. See [RF sweeps](rf_sweeps.md).

## November 25 — Selectable UART control

The firmware has a separate UART0 build at 115200 8N1. IF-01 reads the
actual declared transport before a case and saves it in the ledger. The
dashboard and CLI preview native USB and UART independently. See
[transport setup](integration_matrices.md#serial-transports-for-if-01).
Physical transport qualification remains open.

## November 25 — Packet retry exhaustion

PKT-03 C4 now schedules each permitted receive drop in a single trial.
The firmware reports sender ACK timeouts and the host reconciles them
with exact transmissions, retained drops and receiver missing ranges.
The native workflow covers no ACK and stop-and-wait with zero, one and
two retries. See [packet fault matrices](fault_matrices.md) for physical
bench instructions.

## November 25 — Stale-boot rejection

IF-01 C5 now uses two observed boots of the same device to verify that
the current firmware rejects commands aimed at the prior boot. Native
checks passed all 15 default one-role reply cases across two boot
identities. Physical resets, UART support and transport qualification
remain open. See [integration procedures](integration_matrices.md).

## November 25 — Serial health watchdog recovery

IF-01 C6 now exercises all nine default one-role cases. The deliberate
silence fixture retains suppressed event sequences and verifies stale
health, watchdog disconnection and a fresh connection to the same boot.
The native firmware fixture passed all three watchdog repetitions.
See [integration procedures](integration_matrices.md).

## November 25 — Serial compatibility gate

IF-01 C4 now runs the production handshake against isolated wire version,
contract version and schema digest mismatches. All nine default one-role
cases rejected the expected mismatch and closed the fixture port before
claim. See [integration procedures](integration_matrices.md).

## November 25 — Correlated reply perturbations

IF-01 C5 now verifies one dropped reply, delayed delivery, an exact
mutating retry and conflicting command identity using the normal host
command and receive paths. Native checks confirmed one diagnostic result
per case. Controlled stale-boot recovery and physical qualification
remain open. See [integration procedures](integration_matrices.md).

## November 25 — Competing ownership and lease expiry

IF-01 C6 rejects a competing client, observes the actual unowned idle
health after absent keepalive and establishes a fresh claim. The native
one-role fixture verified all six supported default cases and restored
control after cancellation. Deliberate health silence and physical
qualification remain open. See [integration procedures](integration_matrices.md).

## November 25 — Serial configuration rejection

IF-01 C2 now compares radio/link settings and configuration revision
before and after a firmware-rejected setting. A native one-role
run verified all 12 default C2 cases. Without a compatible radio, the
three configuration-case repetitions remain blocked while the command-error
checks remain available. See [integration procedures](integration_matrices.md).

## November 25 — Campaign restart evidence

Host restart now preserves the active or paused campaign checkpoint
and a hash of the retained interrupted radio trace. Native child
processes exercised active transmission and a pause after a verified
child, with exact archive hashes and fresh connection checks. The
supervised restart matrix and physical cleanup checks remain open.
See [integration procedures](integration_matrices.md).

## November 25 — Serial framing recovery

IF-01 C3 now runs nine framing variants with three default repetitions
per selected USB role. It records exact write lengths and hashes,
correlated status replies, rejection counter deltas and the host
decoder's every-byte split result. The native C fixture verified all 27
cases and cancellation during a partial write. Physical USB and UART
qualification remain open. See [integration procedures](integration_matrices.md).

## November 25 — Saved voice timing and listening review

VOICE-04 now pairs verified source and decoded audio, preserves the
original clock domain for each available stage, and exports seeded
clip codes and five-point ratings. A rating must match the clip's
PCM hash. The same review is available through the CLI and API.
Full `make check` passed 1,155 tests with no skips, plus lint, build,
contracts and repository checks. Both standard and lab ESP-IDF builds
passed. See [saved voice review](voice_quality.md). Attended references,
valid calibration and the complete physical study remain open.

## November 25 — Offline clock evidence

TIME-02 now fits the saved paired pulses with exact rational arithmetic
and separately projects TX-command to receive and application timing.
It rejects malformed pulses, changed identities, expired samples and
uncertainty beyond the declared bound. The 37 focused clock/echo tests
and all shared non-test checks passed. Live pulse wiring, instrumented
capture and mapping installation remain open. See
[offline clock evidence](clock_analysis.md).

## November 25 — Local reference audio matrix

VOICE-01 C3 now runs a saved reference through one node's verified codec
and playback path and preserves unrelated device artifacts. The 41
focused audio/voice tests, lint, dashboard build and contract and
repository checks passed. See [local reference audio](local_voice_matrix.md).
The microphone schedule, full negative cases and physical listening
remain open.

## November 25 — Linked recovery campaign

OPS-01 C7 uses the shared runner to plan 100 uniquely identified cases
in linked batches with per-batch time and size bounds. The native
quick check executed ten mixed local/paired cases and independently
verified its archive and 26 child records. The 43 focused campaign/API
checks, lint, dashboard build, and contract and repository checks passed.
See [linked recovery campaign](ops_matrix.md).

## November 25 — Reference voice transport matrix

VOICE-02 now selects saved reference clips and keeps exact encoded
readback, local stage evidence, and matched 1,200-byte and 64-byte
known-data comparisons. Native fixtures verified the reference path,
readiness, comparisons and failure handling across 19 focused tests.
Lint, dashboard build, contracts and repository checks also passed.
Attended microphone runs and listening qualification remain open.
See [reference voice procedures](voice_matrix.md).

## November 25 — Grouped packet and security lab cases

PKT-02/03 and SEC-02/03 now preview and run supported laboratory cases
through the shared ledger. Targeted faults retain the independent before,
fault and after controls. The linked packet series records which workload
was targeted and the exact missing-index evidence. The standard profile
still runs intact checks. Full regression passed 1,137 tests. A separate
native check verified the targeted third workload. Long-window replay,
multi-attempt exhaustion and hardware qualification remain open. See
[grouped lab cases](fault_matrices.md).

## November 25 — Airtime and delivery model matrix

MODEL-01 now checks the pinned reference and worksheet numerically, then
links exact frame evidence and sender-local duration to calculated runs.
The delivery cases retain no-ACK, ACK and observed one-retry costs
separately. Full `make check` passed 1,134 tests, including all 90 numerical
vectors and native RF/ACK evidence. The TX interval is a software
measurement. Instrumented airtime tolerance and physical qualification are
still open. See [airtime model procedures](model_series.md).

## November 25 — Stage memory matrix

MEM-01 now runs per-node finite idle baselines and paired data observations
with complete readback, matched radio run/observer identities and post-run
idle measurements. Each observer saves raw events and observed allocation
lifetimes. Cancelling an idle check stops its own observer. Full
`make check` passed 1,130 tests and all repository checks. See
[sampled memory procedures](memory_matrix.md) for supported cases and
the audio, allocation-rejection and deliberate recovery cases.

## November 25 — Dashboard matrix controls

The Experiments dashboard now previews and runs supported procedure
matrices using the same service and records as the CLI. It retains
case blockers, active progress, run-specific stop and saved case
evidence. A changed plan hash requires previewing again. The software
fixture browser run verified completed IF-01 evidence, navigation and
a fully blocked group. All four exported file hashes matched. The regression suite passed 1,126 tests. Lint, build, contract and repository checks also passed.
See [shared procedure controls](integration_matrices.md).

## November 25 — Round-trip and local crypto matrices

TIME-01 now runs matched exact-byte echo cohorts under both protection
profiles, with requester-local timestamps and explicit exclusions. The
controlled missing-reply follow-up is described above. SEC-04 now runs a single
role or both, keeping checked timings for encryption, decryption,
invalid-tag rejection and copy in distinct distributions.

The regression suite passed 1,125 tests. Lint, the dashboard build,
contract generation and repository checks passed after an evidence-link
line wrap. Physical qualification remains separate. See
[round-trip and crypto procedures](timed_series.md).

## November 25 — Packet boundaries and paired protection

PKT-01 and SEC-01 now share the matrix executor. Packet cases retain exact
fragment sizes, negotiated limits and host max-plus-one rejection with a
subsequent valid control. Protection cases compare matched unprotected and
AES-GCM content and actual frame lengths. Separate negative cases verify
a matching CRC-valid wrong-key arrival rejected at authentication, and
a peer profile mismatch rejected during preflight. Both keep intact controls
and secret-free evidence.

The 17 focused content, sweep and integration checks passed on isolated
native firmware. Full `make check` passed 1,122 tests, lint, dashboard build,
and contract, repository and vendored-resource verification. The above-limit
gate is a host result. Board-side limits,
physical performance and hardware qualification remain open. See
[packet and protection procedure notes](content_series.md).

## November 25 — Grouped RF sweep execution

RF-01 to RF-04 now use seeded factor order, matched direction/repetition source
seeds, before/after baselines and finite per-setting budgets. The testbed
verifies applied modem settings, keeps RF-04 receiver power fixed and saves
per-case matched signal/timing observations and raw child links. The 13 focused
RF/integration checks passed on isolated native firmware. Full `make check`
passed 1,118 cases without skips and all shared checks. Bench qualifications,
comparison plots and full performance assessment remain open. See
[radio setting sweeps](rf_sweeps.md).

## November 25 — Shared integration matrix runner

The testbed derives stable case plans for IF-01, IF-02 and IF-03 and uses one
procedure ledger for their serial, radio and campaign evidence. Confirmed
serial coverage includes claim/release/reclaim and three structured errors.
IF-02 executes the four declared payload sizes in both directions and verifies
mismatched applied settings before arming, followed by known-data recovery.
Campaign execution reuses the existing owner for baseline, pause/resume,
cancellation, configuration failure, selected reruns and export verification.

The executor retains blocked variants and verifies the complete linked campaign
graph, including file transfer children. Five dedicated cases and the combined
45 regression cases passed in the isolated C/radio fixture. Full `make check`
passed 1,110 tests without skips and all shared checks. Full serial framing
and reply perturbation, campaign navigation and process restart, and physical
acceptance remain open. See [integration procedure runner](integration_matrices.md).

## November 25 — Matched lab trials and evidence (#85)

The testbed runs one selected fault between matched intact controls under one
bench owner and the same bound node connections. The fault child preserves
planned/applied targets, confirmed TX, CRC-valid RX digests, exact rejection
or insertion evidence, node-local times and independent file verification.
The assessment distinguishes a proven negative result from partial evidence.
The dashboard and CLI share readiness, execution, stop and saved evidence.

Ten focused tests cover live native-pair host orchestration, CRC/gap exclusions,
firmware gating, stop and API preflight. Full `make check` passed 1,105 tests
without skips and all shared checks. The isolated browser fixture completes
a drop/retry trial, retains its child evidence after reload and exports eight
hash-verified members. See [controlled lab trials](lab_trials.md). Timing views
and complete experiment matrices remain separate work.

## November 25 — Laboratory fragment and ACK controls (#77)

Execution v6 adds receiver drop before insertion, ACK suppression after
acceptance, exact duplicate transmission and prepared reverse blocks up to 32
frames. A drop does not commit the replay window. A suppressed ACK leaves the
accepted-frame retry path intact. Lab trace digests and receive timestamps
support reconciliation with actual arrival, acceptance and rejection records.

The 77 focused native/contract checks pass. Native cases include byte-identical
recoveries, one delivery across duplicates/retries, protected reversal at capacity
and the exact missing index after a controlled loss. Full `make check` passed
1,095 tests without skips, plus lint, dashboard build, contract, repository and
vendor checks. ESP-IDF v6.0.2 builds passed in the standard (492,123 bytes)
and lab (492,127 bytes) configurations. See
[laboratory checks](lab_frame_faults.md) for commands and bench checks.

## November 25 — Laboratory protected-frame checks (#76)

An explicit build option adds bounded session-scoped post-protection checks and
one-shot retained-frame controls for generated known-data. The controls default
off. They preserve the original retry bytes, report nonsecret frame digests and
clear retained data on cancellation, ownership loss and close. Execution v5
coordinates the new commands, events and bounded health records.

Full `make check` passes 1,077 cases without skips and all shared checks. The
59 focused cases pass. ESP-IDF v6.0.2 builds succeed with the standard
(488,395 bytes) and isolated lab (488,399 bytes) configurations. CRC and radio
observations in the native fixtures still require on-air qualification.
See [laboratory checks](lab_frame_faults.md).

## November 25 — Repeated DATA run artifact retirement (#210)

A native six-message probe reproduced the fifth ordinary DATA run failing with
RESOURCE_LIMIT because committed source/recovered objects filled all four slots.
Generated known-data runs now reuse echo's initial-listing/fresh-ID and verified
readback retirement policy. Host bytes, transfer records and exports remain;
pre-existing files and failed-readback objects are preserved. Encoded references
and recovered voice objects retain their existing downstream lifecycle. An
artifact retirement failure still attempts both bound session closes and remains
an unsuccessful cleanup, rather than blocking the other node's stop.

Six dedicated cases and the combined 20 DATA/echo cases pass: six consecutive
messages in each direction/security combination with user files preserved, exact
readback/export hashes, recoverable readback failure and explicit retirement
failure with both sessions closed. Full `make check` passes 1,038 cases without
skips and all lint/frontend/contracts/repository/vendor checks; formatting passes.
The existing Starlette/httpx deprecation remains. Host-only: no firmware/wire/profile change,
new IDF build, physical port, reset or flash. Physical acceptance remains open.
See [retention policy, walkthrough and review checks](physical_radio_runs.md).

## November 25 — Shared physical echo runs and independent RTT reports (#83)

The common physical radio lifecycle now runs finite echoes in either direction,
with the existing bench owner, fresh bound sessions, receiver-first arm/start,
source/request readback, stop/cleanup and durable raw evidence. The coordinated
execution v4 revision returns bounded actual reply bytes. The host independently
compares all three byte sources and matches request/reply identities, references,
confirmed transmissions, receive observations and one captured acceptance instant.
An end-to-end test exposed a second serialization-time timestamp; both published
records now use the original acceptance instant.

Timing reports retain valid n, median and nearest-rank p95, raw local intervals,
reason-coded exclusions and separate overall host monotonic transaction time.
Role, both devices/boots, settings and schema define separate cohorts. Missing
replies retain completed finite timeout observations with null statistics;
stopped/interrupted, inconsistent or incomplete evidence cannot create samples.
Saved-file integrity is checked again before aggregation. Selection/count/byte
and rejection projections are bounded; all original rejection rows remain in raw
records. One tracked worker keeps hashing off control requests and joins through
cancellation/shutdown. Campaign exports reuse that worker implementation.

API/CLI share the existing owner; dedicated dashboard controls follow #89.
Twenty-eight dedicated accounting/API/CLI/worker cases pass, including both actual
C/PSA directions/profiles, corrupted evidence, dropped request/reply/result,
cancel/disconnect, store-safe worker shutdown and six consecutive runs preserving
pre-existing files. Verified fresh echo artifacts retire after readback; failed
readback remains recoverable, and retirement failure still closes both sessions
with an explicit unsuccessful finding. Full suite passes 1,030 cases without
skips; final 75 echo/radio/campaign recovery cases and all lint/frontend/contracts/
repository/vendor checks pass. The existing Starlette/httpx warning remains.
ESP-IDF v6.0.2 build/size succeeds (480,067-byte
image). No physical port, reset or flash; all 19 original files remain unchanged.
See [commands, walkthrough and physical follow-up](physical_echo_timing.md).
Full TIME-01, pulse review/capture and physical qualification remain open.

## November 25 — Verified echo firmware and requester-local timing (#65)

The main node now supports one owned, single-fragment known-data echo request per
run in either direction, plain or GCM protected. Replies must match session,
roles, request reference and exact bytes before replay commitment or RTT. The
responder reserves its own fresh source sequence. Only confirmed request TX
command and accepted reply timestamps on the requester enter the interval;
peer clocks and USB arrival times remain separate. Missing replies produce a
finite timeout with null latency; duplicate/late/invalid frames cannot add samples.
Pending buffers retire on stop, ownership loss or deadline, without auto-resume.
Committed artifacts retain their normal independent lifecycle.

Execution advances to exact `finite_message_execution_v4`, with coordinated typed
intent, result, optional summary and generated metadata. Other wire profiles are
unchanged, including the diagnostic digest. Echo capability follows actual radio
availability. No operator echo stub is added: host collection/accounting is #83,
and the full TIME-01 procedure and physical qualification remain open.

All 37 dedicated echo cases pass, covering actual C/PSA nodes in both directions,
independent clocks, exact capacity, altered/tagged/reference/session/protection
rejections, duplicate suppression, timeout/fresh-run recovery, unconfirmed TX and
stop/lease/disconnect cleanup. The combined full-capability regression passes
73 cases. Full `make check` passes 1,004 cases without skips, plus lint, frontend,
contracts and repository/vendor checks. ESP-IDF v6.0.2 build/size succeeds for the
existing local configuration: image 479,571 bytes. No physical port, reset or
flash. The existing Starlette/httpx deprecation remains. See
[policy, walkthrough and expected checks](verified_echo_rtt.md). Next #83 adds
shared host RTT correlation; hardware pulse review #46/#49 remains separate.

## November 24 — Shared physical campaign dashboard (#115)

Campaigns now exposes saved settings/imports, current requirements, bounded case
pages and the existing shared owner. Explicit start/pause/resume/stop, linked
selected-case reruns, child/identity/cleanup inspection and verified ZIP downloads
use the same services as the CLI. Selected plan/execution IDs survive refresh and
navigation; browser reads never start work. Backend disconnect disables controls,
and interrupted restart history stays interrupted with unconfirmed prior cleanup.
Legacy histories remain readable. All 23 full procedure references remain in scope.

Three dedicated public/native view cases and the full 967-case check pass without
skips, plus all lint/frontend/contracts/repository/vendor checks. Final frontend
build/format pass; a nullable-type-only adjustment leaves identical JS assets.
Interactive browser fixtures verify pause/refresh/navigation without duplicate
children, resumed saved order, stop/partial/skipped cases, parent-linked rerun,
settings import, verified download, cold restart and mobile/light/dark layouts.
The actual downloaded ZIP independently retained one case, one child, two files
and seven hash-matching members. Six total unique fixture diagnostic starts stayed
six after restart/reload. Final captured console is clear and 390-pixel layout has
no page overflow. Original 19 files are unchanged. No physical port, reset, flash,
firmware change or target build. Physical #132 and pulse-pin review #46 remain
hardware-dependent; continue independently with verified echo/RTT firmware #65.
See [workflow, observed evidence and physical instructions](campaign_dashboard.md).

## November 24 — Linked campaign reruns and verified bundles (#107)

Terminal campaigns can now create explicit selected-case executions without
changing originals. Selection keeps original plan order/settings/seeds/batch
links, uses fresh bindings/readiness and records parent/snapshot links. New
header/case hashes guard the saved ledger. Active or paused cold restart retains
interrupted history without reopening ports or resuming RF; rerun is a new owner.

Bounded ZIP exports retain the complete selected execution, original plan and
reachable diagnostic/procedure/audio/radio/voice/transfer records, traces and
saved files. Independent saved length/hash/manifest checks reject corruption;
offline verification checks member/count/order/link integrity without extraction.
Older/interrupted files lacking finalized hashes retain explicit export-time-only
scope. Radio finalization now fingerprints saved files, and fingerprint failure
preserves cleanup and terminal error instead of leaving the record running.
Shared API/CLI include rerun, verified exclusive export and offline verification.
One tracked export worker keeps file work off the control loop, rejects concurrent
exports and joins through cancellation/shutdown before storage closes.

Twenty-seven dedicated cases pass, including real native DATA/voice traversal,
actual active/paused process exits, original preservation, partial serial records,
corrupt files/archives/ledgers, ownership and CLI/archive limits. The campaign/radio
regression also covers unreadable trace finalization and preserved cleanup.
Full check passes 964 cases without skips and all shared checks; formatting and
CLI help pass. Existing Starlette/httpx deprecation remains. Host-only: no
wire/firmware/IDF build or physical port/reset/flash. All 19 original files remain
unchanged. Physical acceptance is open. See [policy, walkthrough and expected
checks](campaign_reruns_evidence.md). Next #115 exposes these shared controls in
the dashboard; physical #132 still needs applicable boards and peripherals.

## November 24 — Memory and source history views (#88)

Results now plots immutable memory/stage/buffer and source/backlog observations
through a bounded actual-row projection, with separate boot/sample/workload
minima, unknown true peak, absent PSRAM, visible gaps and coherent-clock guards.
The source view separates startup, nominal [3,60)-second assessment and bounded
drain, exposes overload as a valid negative finding and keeps receiver delivery
and independent clocks distinct. Stage/buffer pages are bounded at 32 rows;
full hash-checked evidence downloads retain every stored observation. Compatible
finite memory observer controls share the backend and current connection binding.
Saved chart histories never grow after disconnect or invent future observations.

Nine focused native/ASGI cases pass, including a 3,001-sample injected-clock window
with a one-sample peak, paging, missing tails, mixed clocks and corrupt records.
Full check passes 937 cases without skips and all shared checks; UI formatting
passes. Interactive browser checks used a clearly labelled isolated software
fixture, including observer collection/disconnect, long records, full download,
light/dark and mobile layout, with no captured console warnings/errors. Download
hash/count checks retain 3,000 source frames and 451 audits. Existing Starlette/
httpx deprecation remains. All 19 original files are unchanged. No physical port,
reset, flash, firmware/wire change or new IDF build. Physical qualification and
full MEM-01/VOICE-03 procedures remain open. See [views, checks and physical
instructions](workload_plots.md). Next #107 adds linked selected-case reruns and
verified campaign evidence exports; #115 adds campaign controls to the dashboard.

## November 24 — Owned physical campaign execution (#87)

Saved plans now execute through the existing diagnostic, partial serial, audio,
known-data and secure-voice services, with a separate atomic execution/case ledger
and exact saved order/batch/child links. Local work supports B alone. The campaign
holds one bench owner across active and paused states; other runs and connection
changes reject. Pause finishes the current case, resume retains its queue, and
cancel/failure preserves partial children and reason-codes unstarted cases.
Connections are enrolled by device/boot/host connection ID; same-boot reconnect
cannot resume old work or let old cleanup close the replacement.

Diagnostic reservations are linked before acceptance, and actual stopped results
remain available. Missing acceptance can expire the lease and force disconnect;
that produces interrupted/unconfirmed evidence, never an invented accepted ID or
idle claim. Final outcomes stay pending until cleanup finishes. A stop during
final cleanup waits rather than leaving a finished campaign cancelling. Startup
interrupts unfinished records without opening ports or automatically resuming RF.
All 23 full procedure references remain recorded as blocked while unavailable.

Full check passes 928 cases without skips and all lint/frontend/contracts/
repository/vendor checks; final 13 campaign cases, UI formatting and CLI help
pass. The final cases independently check actual payload order 2048/512/1024 for
the saved shuffle and nondefault reverse-direction data settings, plus local/
voice byte readback, lifecycle faults and restart/shutdown. Existing Starlette/
httpx deprecation remains. All 19 original files are unchanged. Host-only: no
wire/firmware/profile change, new IDF build, physical port, reset or flash.
See [controller walkthrough, commands and physical checks](physical_campaign_execution.md).

The verified next issue is #88, memory/source-history plots. Selected-case reruns
and exports are #107, and campaign dashboard controls are #115; earlier handoffs
that called #88 the campaign UI had the wrong issue number. Physical campaign
qualification and all full CDR matrices remain open.

## November 24 — Observed workload assessments (#82)

The host now saves typed raw source/queue and stage-memory evidence with immutable
hashes and source/schema fingerprints. Byte balances, complete-message masks and
actual frame traces reconcile independently. Startup, nominal [3,60)-second
cohort and bounded drain remain distinct; sent bytes never become delivery.
Optional receiver reference/archive verification checks every delivered slot and
zero hole. Cross-node delivery bitrate remains unavailable without calibration.
Missing frames/audits, pacing failures, telemetry loss and inconsistent counters
prevent a capacity pass; a completed overloaded source can retain a valid
infeasibility finding. Partial overflow bytes do not invent complete drops.

Memory reports retain actual preparation/workload/idle segments, sampled heap/
block minima, separate boot/window minima and observed buffer lifetimes. True
peaks and exact frees remain unknown, absent PSRAM stays unavailable and sampled
recovery deltas do not automatically qualify leak behavior. Shared API/CLI save
imports as unverified, collect durable observer events and read owned terminal
source pages before close. Bound readback retains partial failures/cancellation;
shutdown joins collectors before database close. Observation can surround an
existing local workload without taking its bench ownership.

Full check passes 915 cases without skips, plus lint/frontend/contracts/repository/
vendor checks. All 25 dedicated native/ASGI assessment cases pass, UI formatting
and CLI help pass; the existing Starlette/httpx deprecation remains. Host-only:
no wire/profile/firmware change, new IDF build, physical port or flash. All 19
original-checkout files remain unchanged. Full procedure execution, plots and
physical qualification remain separate; see [policy, commands, code walkthrough
and physical checks](workload_assessments.md). Next #87 executes saved campaigns.

## November 24 — Persistent physical campaign plans (#81)

Typed physical plans now save selected workloads, exact settings, repetitions,
directions, matched source seeds, stable seeded order and case/batch links before
execution. Local cases require one selected role; RF requires two distinct device
identities. The planner reuses current data/voice/diagnostic request models and
retains all 23 CDR procedure references with explicit unavailable-matrix blockers.
Large totals split into linked batches of at most 64 cases/1,800 declared seconds
without dropping cases. Oversized atomic cases and plans above 4,096 cases fail
before any partial save. Plans and schema/source/document fingerprints remain
immutable; cached readiness never authorizes later connection reuse.

API/CLI preview/save/list/reload work offline and preserve historical interrupted/
blocked campaigns in their original storage. Historical campaign expansion and
matched-seed rules were inspected; artificial packet-pacing estimates/execution
are not imported. The verified mixed example expands nine cases and a 600-second
planning reserve. Execution is still #87 and campaign dashboard integration #115; saving a
plan starts no hardware work.

Full check passes 889 cases without skips and all lint/frontend/contract/repository/
vendor checks. Final 24 planner cases, including the added documented example,
and a final 86-case planner/lifecycle/hardware-gate check pass; final lint,
contracts/repository and UI formatting pass. Existing Starlette/httpx deprecation
remains. Host-only: no wire hash or firmware change, no new IDF build, physical
port or flash. See [planner policy, example and checks](physical_campaign_plans.md).

## November 24 — Shared bound physical lifecycle (#75)

Radio, audio, files and local diagnostics now share one adapter for requests and
cleanup, bound to device, boot and a new host USB connection ID. Same-boot
reconnect cannot resume old work or let old cleanup close the fresh connection.
Cleanup attempts remain independent: a failed stop reply does not skip close or
fresh idle/key confirmation. Primary errors and per-step cleanup errors remain
separate; missing evidence cannot become a silent pass. Existing domain runners
retain their actual preparation, receiver-first arm and content checks.

Memory probes and crypto benchmarks now have durable host jobs, terminal results,
bounded hashed command traces and API evidence, with the existing device operation
ID plus a host_run_id. Active restart/shutdown is interrupted without resume;
shutdown joins acceptance writes before closing the port/store. Cancelled callers
retain bench ownership through cleanup. Failed audio readback preserves a
committed capture for explicit retrieval/deletion, while private unfinished work
retires and failed clips remain unavailable.

Twenty-one dedicated public adapter/Host/ASGI cases pass, including twelve RF
stage/following-work cases with and without a second cleanup fault. Final full
check passes 866 cases without skips and all lint/frontend/contract/repository/
vendor checks; a final 63-case recovery/provenance check and UI formatting pass.
The Starlette/httpx deprecation remains. This is host-only: no wire hash or firmware
change, no new IDF build, physical port or flash. Procedure fingerprints include
the actual shared sources without rewriting historical evidence. Physical
acceptance remains separate. See [common lifecycle and checks](common_physical_lifecycle.md).

## November 24 — Independent encoded source and bounded RF queue (#74)

A dedicated reserved task now produces eight encoded bytes per 20 ms for sixty
seconds, independently of RF/USB work. Four payload slots include partial and
active immutable borrows within 4,800 bytes. Whole-message overflow masks, actual
frame times, 5 Hz snapshots, missed intervals and bounded drain/discard accounting
remain readable until close. Terminal cleanup retires payload memory while
retaining bounded evidence metadata; an unjoined worker retains all dependencies,
reports SOURCE_STOP_FAILED and blocks new work until cleanup succeeds.

The same owned protected session carries up to twenty real 1,200-byte messages
with fresh sequences and retained exact retries. Receiver reassembly reuses its
prepared reservation after per-message failures. Sender completion and independent
receiver delivery remain distinct. A hashed 24,000-byte known-data evidence
archive preserves explicit holes; it is never a playable incomplete codec file.
The exact finite_message_execution_v3/08e34008… profile adds typed run.source
readback. Current numeric limits and immutable enrollment declarations keep fully
configured records within the existing 4 KiB bound.

Seventeen dedicated source cases and the full 845-case check pass without skips,
plus lint/frontend/contracts/repository/vendor checks and UI formatting. A final
32-case source/memory check covers the pre-release inventory ordering. Selected
V4.2/32 KiB IDF build passes: 0x73c50 bytes, 55% app free, 74,097 static DIRAM
bytes. The existing Starlette/httpx deprecation remains. All 19 original user
files still match their saved hashes. No physical port or flash was used.
Common host lifecycle #75, sustained-source procedure/assessment #105 and physical
qualification #136 remain distinct following work. See
[source walkthrough, accounting and physical instructions](fixed_rate_source.md).

## November 24 — Named sampled memory observations (#73)

A finite optional observer now records actual 100 ms periodic and additional
stage entry/exit snapshots, separate boot/measurement/workload minima, known
nonoverlapping requested buffers and observed lifetimes. Actual address regions
are classified as internal/PSRAM/unknown; addresses and payload bytes never enter
JSON. Provider/DSP/DMA/task/JSON internals and between-sample peaks remain explicitly
untracked. Missed periods, serialization/queue drops, allocation failures and host
history truncation remain visible. Owner loss stops observation without resume;
run close can leave it owned for a recovery window. Primary cleanup survives
observation allocation failure.

The independently gated stage_memory_observation_v1/4004d780… supplement adds
memory.start/status/stop and typed events through NodeSession. Static radio board
and IRQ references remain in enrollment, retaining current driver errors and
exact typed gates within 4 KiB. Configured all-peripheral tests include active RF,
a retained error and wide boot/clock fields. The procedure/plots follow #82/#88;
the full execution run-spec memory flag remains unsupported.

Twenty dedicated cases pass, including explicitly clocked 30-second idle/recovery
windows; final full `make check` passes 828 cases without skips, lint/frontend/
contracts/repository/vendor checks and frontend formatting. Selected V4.2/32 KiB
IDF build passes: 0x711a0 bytes, 56% app free, 73,841 static DIRAM bytes. No flash,
physical heap/stack/sampling-cost measurement or recovery qualification. Other
wire hashes and all 19 original user files remain unchanged. See
[memory reading order, limits and physical checks](memory_observations.md).

## November 23 — Reserved finite run lifecycle (#69)

Known data and committed encoded voice now reserve source/artifact/sender/
reassembly/ACK work before preparation completes. Receiver arm does not allocate
another work buffer. Both roles arm explicitly; sender start requires a fresh
five-second local arm, and the host checks receiver-first sequencing on its own
conservative clock. Preparation/run/reporting deadlines release resources even
under full telemetry. Failed driver arm/start retires the session. Stop/close/
lease/disconnect retire working buffers and keys while preserving committed files.
Initiating timeout/error/cancellation and cleanup errors remain distinct. Forced
ID-collision rollback now preserves an existing file it did not create.

Thirty-seven dedicated native/host cases pass. Final `make check` passes 808 cases
without skips, plus lint/frontend/contracts/repository/vendor checks and frontend
formatting. Selected V4.2 / 32 KiB-main-stack IDF build passes: 0x6f000 bytes,
57% app free, 73,841 static DIRAM bytes. Execution becomes the breaking
`finite_message_execution_v2` profile, SHA 04f50ab…; other wire identities stay
unchanged. No flash or physical qualification. All 19 original user files retain
their hashes. Clock calibration remains unavailable, with no retained calibration
state to claim invalidated; its later implementation must bind session cleanup.
See [lifecycle walkthrough and physical procedure](run_lifecycle.md). Named memory
observations and fixed-rate source remain following work under #73/#74.

## November 23 — Optional actual-state OLED (#37)

A fixed nonsecret node view now follows ownership/USB, finite capture/codec/play/
diagnostics and RF phases. An optional one-slot worker owns GPIO reset/Vext,
original text/bitmap rendering and bounded I2C writes; core serial control never
waits for display I/O. Failed writes stop without retry and report worker failure,
while recorded error symbols remain distinct from current state. Passive exact-
profile host observations reject incompatible/stale readiness; ready is an I2C
completion fact, never physical pixel qualification.

Eighteen dedicated C/serial/API cases cover the display. After rebasing onto
current main, full `make check` passes 771 cases without skips, plus lint/frontend/
contracts/repository/vendor and frontend formatting. The integration run exposed
a native test-port write after close; a subprocess regression reproduced the
crash, and the port now rejects writes under its lifetime lock before entering
destroyed C state. This changes the isolated fixture, not production USB handling.
Both V4.2/32 KiB IDF builds pass: normal OLED disabled
0x6ed10 (57% app free, 73,841 static DIRAM bytes), isolated audio/PTT/OLED enabled
0x73530 (55%, 75,661 bytes). Declared worker stack/queue are additional runtime
resources; physical high-water/serial/bus measurements remain open. Board profile
v3 adds reference-only GPIO36/Vext and SSD1315 metadata; matching table/Mermaid/PNG
and native bitmap were visually checked. Board SHA 1da5acc…; passive OLED SHA
e57d4c…; existing wire identities unchanged. Normal controls stay off; no flash.
See [OLED walkthrough and physical checks](oled_status.md). PCB prerequisite #1
and physical screen qualification remain open.

## November 23 — Host-armed finite PTT capture (#30)

Optional GPIO47 polling now starts only one explicitly host-armed fixed-length
capture after a stable release and press. Stop/lease/disconnect/deadline outrank
pending input; held rearm and duplicate commands cannot restart work. No DMA is
started/stopped while only armed. API/CLI reuse the ordinary bench/audio ownership,
PCM verification, WAV and cleanup. The exact `ptt_capture_v1` supplement is gated
independently; its fixed policy is fingerprinted to keep bounded enrollment.

Twenty dedicated native/API/CLI cases pass, including 80 admission allocation
failure positions with recovery, mismatched current/identity fingerprints and a
fully configured radio/audio/codec/PTT hello. The serial fixture no longer inflates
compact records with whitespace. Full `make check` passes 729 cases without skips,
plus lint/frontend/contracts/repository/vendor checks and frontend formatting. Both V4.2/
32 KiB IDF profiles build: PTT disabled 0x6e880, isolated microphone/PTT enabled
0x6e930, each 57% app free with static DIRAM 73,841 bytes. Normal configuration
remains off. No flash; PCB/GPIO47 switch acceptance remains unverified under #1.
Other wire fingerprints are unchanged. See [PTT walkthrough](host_armed_ptt.md).

## November 23 — Voice stage dashboard (#72)

The Voice page now controls the common reference/microphone workflow and inspects
verified source/encoded/recovered/decoded files, waveform/identity/counts, local
stage clocks, protected RF findings, comparisons and physical listening notes.
One-way latency and absent stage intervals remain unavailable. Saved-file
integrity is checked separately from historical delivery. Failed/cancelled work
retains its errors and never claims partial receiver playback.

Three new API inspection cases pass. Full `make check` passes 709 cases without
skips plus shared checks. Final file-identity/duration presentation changes also
pass the three inspection cases and frontend build/formatting. Browser acceptance with isolated native nodes covered both sources/
directions, loss/stop, navigation/refresh, notes, both themes and a 390 px layout
without page overflow. No console warnings/errors. No firmware/wire/build/flash
change or physical qualification. See [dashboard checks](secure_voice_workflows.md).

## November 23 — Shared secure voice workflows (#68)

Host/API/CLI now compose reference upload or microphone capture, verified local
codec preparation, common protected receiver-first transfer, separate receiver
decode/play and two labelled data comparison bases (equal encoded bytes versus
standard 64 bytes). Common radio readbacks occur after observed RF completion;
each RF child provisions fresh source keys through the existing private owner.
Job-created node artifacts retire after evidence retention; preexisting files are
preserved. Child-owner release and terminal-after-cleanup ordering prevent stage
races, and a cancelled stop caller cannot prematurely release the bench.

Twelve dedicated cases include both source types/directions, unavailable speaker,
source/RF failures and following-work recovery, API/CLI integrity/listening and
active shutdown without resume. Full `make check` passes 706 cases without skips,
plus lint/frontend/contracts/repository/dependency checks. Host-only;
no firmware/wire change or flash. See [secure voice workflow](secure_voice_workflows.md)
for reading order, comparison interpretation, commands and physical checks.
Dedicated dashboard follows #72; physical voice qualification remains #80.

## November 23 — Protected encoded message content (#64)

Committed encoded artifacts now use the existing protected message/retry/replay
path, with exact source metadata preflight, immutable borrowing, private receiver
output and complete hash-gated publication. Received codec manifests preserve
source ID/sample/frame metadata. Explicit decode/play remain separate; incomplete,
tampered and hash-mismatched content cannot publish playable input. Both-direction
lost-ACK retry delivers one complete clip. Source borrow and transfer/decode/play
cancellation recover cleanly.

Nineteen dedicated cases and final full `make check` pass: 694 total cases, no
skips, plus lint/frontend/contracts/repository/dependency checks. Selected V4.2/
32 KiB IDF build is 0x6e520, 57% app free; static DIRAM remains 73,841 bytes.
Execution SHA changes to b029707…; other wire identities stay unchanged. See
[protected voice content](protected_voice_content.md) for reading order, migration
and physical checks. No flash/physical acceptance. Next #68 adds common host voice
orchestration and clearly labelled matched data comparisons; #72 adds its UI.

## November 23 — Local codec provenance workflow (#45)

Shared host/API/CLI now retrieve and verify source, encoded and decoded artifacts
under one bench owner, retaining node stage results/timings and linked transfer
records. Explicit playback links require the same role/device/boot and full source
manifest; source-capture links also require hash agreement under artifact ID reuse.
Cancellation/failure preserves verified earlier files without round-trip success.
Codec results stay separate from existing audio DMA result fields.

Full `make check` passed 675 cases without skips, plus lint/frontend/contracts/
repository/dependency checks. Coverage includes 13 new codec and 25 existing audio
cases. No firmware source/build/flash changes in this issue. Matching #41
codec firmware remains required; physical voice, RF and instrument checks remain
open. See [workflow, reading order and physical checks](codec_provenance.md).

## November 23 — Complete-artifact codec decoding (#41)

Added finite fresh-state decoding into a separate hash-published recovered PCM,
explicit final-padding trimming, typed host tracking and before/ready/after heap
snapshots. A reproduced upstream process-global phase generator now belongs to
each codec context through a recorded vendor patch; repeated/interleaved contexts
are independent. Cancellation, ownership loss, timeout, allocation/final-hash
failure and duplicate commands preserve bounded cleanup and a following valid
clip. No implicit playback or lossless PCM comparison.

Focused 152 and full 662 cases pass without skips; selected V4.2/32 KiB IDF build
0x6def0, 57% app free. Exact codec supplement changed; other wire digests remain
unchanged from #36. See [decoding walkthrough and checks](codec_decoding.md).
No flash or physical codec/voice qualification. B remains on its original audio
image; A/printed PCB revisions and a successful deployment backup remain pending.
Next #45 adds shared API/CLI codec workflow with saved three-file provenance.

## November 23 — Finite committed-PCM encoding (#36)

Added a portable one-frame-per-step encoder with fresh Codec 2 state, immutable
source borrowing, separate hash-published output, partial counts/timing and bounded
stop/lease/disconnect/deadline/acceptance-failure cleanup. The shared serial session
negotiates the new compact codec profile and tracks its typed terminal result;
GUI/CLI workflow controls and decoding remain separate issues. Full/partial
reference clips match a separate public-library encoder; 24,000 samples produce
150 frames/1200 bytes and repeated fresh-state clips match.

Final `make check` passed 625 cases without skips plus lint/frontend/contracts/
repository/dependency checks; the focused command passes 141. Selected V4.2/32 KiB
IDF build: 0x6d870 bytes, 57% app free, +3840 bytes above corrected #29. Artifact
manifest compatibility changes; codec uses its own exact supplement fingerprint.
Existing control/diagnostic/audio/RF identities remain unchanged. See
[encoding review and physical checks](codec_encoding.md). No flash or physical
codec/voice qualification. B remains on the original audio image after the failed
backup attempts; A and printed PCB revisions remain unobserved.

## November 23 — Pinned Codec 2 mode 3200 (#29)

The main image now builds the pinned 1.2.0 codec/DSP subset and queries its actual
160-sample/64-bit/8-byte frame format once at startup. Safe capability metadata
reports the dependency version/revision/options and library readiness; codec
operations remain unavailable pending #36/#41. A recorded local patch corrects
partial-constructor leaks/asserts without changing signal processing/codebooks.
All eleven actual allocation failures release temporary state, then permit a
fresh query. Sources, codebook generation and LGPL/KISS FFT notices are retained.

Final `make check` passed 604 cases without skips plus lint/frontend/contracts/
repository/resource-hash checks; focused codec/control checks passed 94. The
selected-board IDF build passed: image 0x6c970, 58% app partition free, 29,936 bytes
above #63. Whole-image static DIRAM use is 73,841 bytes; native constructor peak
is not target heap evidence. No flash. See [Codec 2 review and checks](codec2_dependency.md).
The target compiler reports an 8272-byte constructor frame; the default main-task
stack is now 32 KiB with an enabled-codec build guard. The old 8192-byte cached
profile correctly fails; the 32 KiB V4.2 rebuild passes with unchanged image size.
The attempted 16 MiB backup failed twice at12,288 bytes, so no image was installed;
B reconnected at boot104 with the original audio fingerprint.

Static transport/workload bounds and codec source details are now enrolled only
in hello, keeping configured audio+RF health within 4096 bytes. Current flags,
operative profiles, applied settings, errors and measurements remain in health.
The direct missing-reply regression and full 604-case suite pass.

Physical backend8000 now identifies B `esp-f85b1ba27744:104` running the original
local-audio build (`a5ecf08a…`), with RF disabled. A has not appeared in USB inventory;
printed PCB revisions remain unknown. No physical RF/codec qualification claimed.

## November 23 — Protected host sessions (#63)

The shared GUI/CLI backend now provisions fresh independent source keys, retires
its private owner after setup, records allowlisted setup facts and rejects
secret-bearing metadata at storage/export/API boundaries. Protected messages use
the existing receiver-first/readback/cleanup path. Observed RF arrivals, node
reported authenticated fragments, rejection stages and accepted ACKs remain
separate. Explicit accepted-ACK events require the new execution fingerprint.

Full `make check` passed 587 cases without skips, lint, production frontend,
contract and repository checks; formatting passed. The selected-board ESP-IDF
image built (0x65480 bytes, 60% app free), without flashing. Isolated native-C
browser acceptance verified A→B 321 bytes with three authenticated fragments and
three accepted ACKs, B→A 161 bytes without ACKs, exact readback and idle cleanup.
Mobile width 390 had no horizontal overflow; the console had no warnings/errors.
These are software fixtures, not physical RF results. The delivered-drain clock
race and repeated schema generation during live polling were reproduced and
fixed through public regressions. See [review and checks](protected_host_sessions.md).
Physical #67 and board revision/installation checks remain pending.

## November 21 — Radio execution contract (#3)

The selected execution commands now have explicit per-command capability metadata,
exact host compatibility checks, shared literal lifecycle/settings/timestamp
examples and generated firmware metadata. New work requires current radio-ready
health; declared cleanup remains available after failure. Existing control,
diagnostic, artifact and audio digests remain unchanged. RF handlers are not yet
advertised. See [radio execution](radio_execution.md) and
[batch handoff](tasks/milestone_3_to_8_batch.md). No board is connected; physical
RF acceptance remains open. `make check` passed 366 tests with no skips, lint,
frontend build, generated-contract and repository checks.

## November 21 — SX1262 initialization (#12)

Added the pinned Semtech driver, bounded portable GPIO/SPI/time boundary, explicit
V4.2/V4.3 board selection, real status-based availability and standby/front-end
shutdown on failure. Default builds leave RF pins untouched. V4.3 plus the old
GPIO5 microphone capture profile fails at build time. Native checks cover actual
driver calls, absent/stuck/failing buses and repeated recovery; physical radio
qualification remains pending. See [driver details](radio_driver.md). Full `make check` passed 373 tests without
skips; an additional command-rejection native case passed afterward. Default and
V4.3 ESP-IDF builds passed; V4.2 selection is also checked before publishing.

## November 21 — Applied modem settings (#15)

Firmware now advertises only `config.set` from the execution profile. Strict
radio/link validation precedes all SPI effects; status-confirmed settings and a
revision are returned and reported in health. Exact sync-word/type readback,
invalid-request atomicity, duplicate handling, allocation-failure safety and
failed-driver availability withdrawal are covered through the real C core. Host
requests require fresh advertised support and typed applied results. Full
`make check` passed 378 tests without skips; the ESP-IDF build passed. No RF hardware or radiated-power measurement was
performed. [Details and later checks](radio_driver.md#modem-configuration-15).

## November 21 — Finite transmit driver (#19)

Added bounded exact-byte frame transmission, copied original/attempt references,
node-local command/TX-done observation times, finite chip/software deadlines,
retained one-shot terminal results and standby/front-end cleanup. Native cases
cover completion, missing/unexpected/timeout IRQs, I/O failure, cancellation,
consumer pressure and following transmission. Full `make check` passed 384 tests
without skips; ESP-IDF build passed. These are driver boundaries; operator
`run.start` is still unavailable pending RX and message integration. No board or
RF measurement was used. See [finite transmission](radio_driver.md#finite-transmission-19).

## November 21 — Finite receive driver (#20)

Added finite RX windows, exact valid FIFO bytes/offsets, RX-done polling observation,
PHY CRC/header state and fractional RSSI/SNR. Bad/oversized/empty frames remain
failed observations; missing frames have no signal values. Timeout/cancel,
retained-result pressure and rearm are covered; SPI failure withdraws readiness
until reinitialization. Native radio cases passed 24 scenarios and the ESP-IDF
build passed (0x4d630-byte image, 70% app headroom). Full `make check` passed 393
tests without skips, lint/frontend/contracts/repository checks. No board was
connected. Operator RF run support is still unavailable pending frame/execution
integration. See [finite reception](radio_driver.md#finite-reception-20).

## November 21 — Single-fragment DATA and finite node lifecycle (#25)

Added explicit-endian header/source-vector matching and exact once-only known-data
validation, plus real session/prepare/arm/start/stop/summary routing. The initial
node limit is one unprotected known-data message, one fragment (at most configured
capacity, 215-byte ceiling), within 30 seconds. Source/recovered artifacts reuse
verified RAM storage; bad frames cannot publish a delivery. Ownership loss clears
incomplete work and sessions. The physical serial reader accepts only negotiated,
known-run RF observations. [Current behavior and checks](radio_execution.md#implemented-single-message-subset-25)
explain the limits; host workflow/dashboard and physical qualification are pending.
Full `make check` passed 408 tests with no skips; ESP-IDF built successfully.
The original checkout's 19 preserved files still match their saved SHA-256 values.
No ESP was connected.

## November 22 — Receiver-first host radio workflow (#27)

Added a shared physical backend/API/CLI for one-message known-data bring-up. It
requires distinct compatible peers, matching applied settings and complete
preparation, arms RX before TX, retrieves actual files and independently verifies
bytes/hashes. Raw records, summaries, source fingerprints, linked readback traces
and hashed exports preserve partial outcomes. Verified bytes and missing telemetry
remain distinct. Stop/cleanup races and uncertain session-open recovery are covered;
restart never resumes. `make check` passed 424 tests without skips, including 16
new host-radio cases, lint/frontend/contracts/repository checks. No board access
occurred; physical qualification and dashboard controls remain pending. See
[operating/review guide](physical_radio_runs.md).

## Current source capabilities

- November 8 GitHub planning setup: repository labels, eight capability milestones
  and a private development/validation Project organize remaining work. The setup
  branch adds issue/PR forms, the scoped backlog snapshot and an optional status
  reconciliation tool/workflow. See [GitHub workflow](github_workflow.md). These
  are planning resources; no new firmware behavior or physical qualification is
  established. Seven focused status-sync tests, Ruff/format checks, form/workflow
  YAML parsing, all-23 coverage/dependency checks, local documentation links and
  repository/GPIO checks passed. Automation needs a dedicated Project credential
  after merge. No board access, firmware build or experiment execution occurred.

- November 8 commit checkpoint: at the user's request, the Milestone 1 software,
  native checks, host/dashboard integration, agent cleanup and modular firmware
  layout are recorded in separate Conventional Commits. Earlier "uncommitted"
  notes below describe the implementation checkpoints before this request.
  The previous 147-test and firmware-build verification applies to this source;
  physical acceptance remains open. No push or hardware action is part of committing.

- November 8 instruction/layout cleanup: consolidated nine AGENTS.md files into
  five (root, firmware, testbed, frontend and contracts), merging unique guidance
  and removing duplicate documentation/hardware/test/main-target copies. The agent
  workflow now maps authoritative documents rather than repeating project rules.
  Main firmware has `platform/`, `transport/`, `control/`, `protocol/` and
  `generated/` modules; its 16-line entry composes them. CMake, native test paths,
  generated-header output and live documentation were updated together. All shared
  schemas, vectors/defaults and generated digest contents remain byte-identical.
  `make check` passed **147 tests** (74 native firmware cases), lint, frontend build,
  contract generation and repository checks; the ESP-IDF build passed with image
  size 0x3a560 and 77% app-partition headroom. Documentation links and Git whitespace
  checks passed. No physical port access, flash, reset or commit was performed.
  See [architecture](architecture.md#main-firmware-layout) for the implemented tree.

- November 8 delegated Milestone 1 implementation: main-node source now provides
  strict bounded NDJSON, generated control-profile identity/health, correlated
  errors/replies, five-second ownership, duplicate-command caching/high-water
  fences and an actual bounded asynchronous memory probe with cancel/deadline/
  disconnect/lease cleanup. USB output has one writer, bounded priority queues
  and explicit counters; ordinary application logs are silenced after setup.
  The host recognizes exact diagnostic or main-control schemas, retains observed
  operation results and exposes shared GUI/API/CLI start/cancel controls. Existing
  partial IF-01 checks also accept the main-control profile. No RF/audio/security
  capability is advertised. See [review and acceptance](milestone_1_review.md).
  No flash, reset or physical serial access occurred. These changes remain
  uncommitted and are not the image observed previously on boot 46. Hardware
  acceptance and printed revision remain open.
- November 8 final software verification: `make check` passed **147 tests**
  (including 74 native firmware cases), Ruff, production frontend build,
  generated-contract checks and repository checks. Frontend formatting and Git
  whitespace checks passed. ESP-IDF v6.0.2 built the final main target successfully:
  image size 0x3a4f0 bytes, 77% of its 1 MiB app partition free. The local/default
  main-task stack is 8192 bytes and cJSON depth is eight. One existing
  Starlette/httpx deprecation warning and upstream Kconfig notes remain.
  Final interactive browser QA used a temporary native-C fixture only, with
  fixture-only ports, and verified bounds/completion/cancellation, inspector
  fingerprints/counters and zero visible gaps/drops. A screenshot was captured.
  None of these checks supplies new physical board evidence.

- November 8 serial bring-up: main-node source installs the USB Serial/JTAG
  driver, reads 128-byte chunks with a 20 ms timeout and keeps periodic
  health responsive. Terminal inspection showed received byte chunks while
  health advanced. The user then added a static 4096-byte LF/CRLF line buffer,
  discard-through-LF handling and an oversized-line counter, and reported
  the basic line test working with an explicitly LF-configured monitor.
  The installed monitor defaults to CR for the ESP32 target and converts
  Ctrl+J to CR; parser inspection reproduced that conversion. Manual tests
  use python -m esp_idf_monitor with --eol LF. Oversized-line recovery and
  framing boundary cases remain physically unverified. The delegated implementation
  above supersedes this parser-only stage; cJSON and Milestone 1 control are now
  present in source, with native boundary checks. Firmware remains uncommitted.
- November 7 identity/health follow-up: inspected source and terminal output
  confirm uptime, NVS initialization, a persisted unsigned 32-bit boot counter
  in the existing lora_diag namespace, and device:counter boot IDs. Observed
  boots advanced from 26 to 27, with boot 28 also captured later. During the
  visible 14-second idle health window, uptime advanced by 1,000,000 us per
  sample and memory stayed at 391,631 internal / 2,095,000 PSRAM free bytes.
  Startup also reports project/version/build metadata and a full 64-character
  ELF SHA-256 after setting APP_RETRIEVE_LEN_ELF_SHA=64 in local configuration
  and sdkconfig.defaults. Firmware C and the hash-length defaults change are
  uncommitted user work. CMake now hashes the board-profile JSON and supplies
  BOARD_PROFILE_SHA256 through the compiler command line; the generated compiler
  definition matches the reference file. A subsequent build completed and boot
  30 was observed running health logs. This identifies a reference file, without
  applying its GPIO assignments. Printed revision and structured serial control
  remain open. These are
  bring-up observations, not full milestone 1 or IF-01 qualification.
- November 7 PSRAM bring-up: terminal inspection confirmed initialization and
  detected capacity 2,097,152 bytes; free PSRAM 2,095,000 bytes; largest PSRAM
  block 2,064,384 bytes. Internal free heap was 395,431 bytes and largest
  internal block 294,912 bytes. Local sdkconfig enables Quad PSRAM at 40 MHz,
  startup initialization and memory testing. The user saved these settings in
  sdkconfig.defaults; read-only comparison confirmed they match. A USB power
  cycle and reopening the monitor restored startup output after reset attempts
  showed only boot output; the root cause of that interruption remains undetermined. This
  establishes startup availability, not sustained buffer/audio validation.
- November 7 internal-memory bring-up: inspected main-node source reports free
  internal 8-bit heap and largest allocatable block. The latest inspected build
  completed successfully. User-provided startup logs report 398,456 free bytes
  and a 335,872-byte largest block. These are startup observations, not workload
  capacity or audio validation. This baseline preceded PSRAM enablement.
- November 6 USB inventory observation: Espressif USB JTAG/serial device at
  `/dev/cu.usbmodem101`, serial `F8:5B:1B:A2:77:44`, matching `esp-f85b1ba27744`.
  No serial connection or firmware handshake was performed. See `hardware/README.md`.
- Python/FastAPI backend, React dashboard, CLI, SQLite evidence and exports remain.
- One physical node, A or B, is enough for serial/local checks. Two distinct devices
  are required for RF/link procedures. MEM-01/OPS-01 expose local versus RF requirements.
  Future campaigns must derive node requirements from their selected cases.
- Simulator devices, synthetic run/campaign engines, simulation controls/CLI and
  simulation presets were removed. Old execution endpoints reject with HTTP 410;
  saved historical records remain readable/exportable with their original provenance.
- A bounded physical diagnostic check covers identity, ownership, idle status,
  advancing uptime and observed protocol/telemetry counters. It accepts one node
  by default or explicitly selected A/B nodes in sequence. Command/reply evidence,
  source/schema/profile hashes, partial results, cancellation and exports are retained.
  This is partial IF-01 coverage; full IF-01 qualification remains open.
- All other physical procedure runners remain blocked. Connecting two boards never
  substitutes for missing RF/security/audio firmware or a physical execution adapter.
- Numerical budget calculation, deterministic known-data/public-vector checks,
  reference WAV ingestion/inspection/playback and historical analysis remain.
- Separate diagnostic firmware provides the diagnostic subset. The main-node
  app_main now logs startup, ESP-IDF version, eFuse-derived device ID and numeric
  reset reason. November 6 flash output verified writes for device
  `esp-f85b1ba27744` on `/dev/cu.usbmodem2101`; after IDF Monitor reset via
  Ctrl+T then Ctrl+R, the user reported expected logging. Physical RESET had
  interrupted USB with Errno 6. This describes the earlier startup image, not the
  later unflashed control implementation above. RF, encryption, replay, ACK/retry,
  timing and audio remain unavailable. USB port names may change.
- No new physical RF/audio measurements. November 4 user report: one node is
  connected to the laptop and microphone/amplifier GPIO wiring is complete.
  Microphone L/R is GND, amplifier SD/MODE and GAIN are 3.3 V (6 dB hardware gain).
  Speaker rating remains 8 ohm / 1 W; GNSS is unused; PTT is assigned GPIO 47.
  Speaker/PTT operation, printed revision, rail headroom and audio operation remain
  unverified. See `hardware/README.md` for the current reported wiring.
- Firmware development now follows the capability roadmap in
  [node development plan](node_development_plan.md). The earlier proposed five-test
  code draft was interrupted in temporary staging and was not installed, built or
  flashed. The main-node startup logging above was implemented separately by the
  user during manual learning steps.

## Documentation checkpoint (November 7)

The documentation commit includes the capability roadmap, agent guidance, wiring
references and observed startup/memory results. Main-node C source and
sdkconfig.defaults remain separate uncommitted user work at this checkpoint;
the reported firmware behavior describes that inspected working tree and the
board image. At that checkpoint uptime logging was proposed but not implemented;
the later observations above supersede that implementation status.

Documentation checks: repository resources/GPIO checks, 19 local link targets
across 12 changed Markdown files and Git whitespace checks passed. The wiring
PNG was visually inspected. No new host tests or firmware builds were run for
this documentation-only change.

## Earlier physical-only cleanup verification

- Physical-path and retained conformance/audio regression suite: **73 passed**.
  Tests use isolated serial peers, not physical ports. Existing Starlette/httpx
  dependency deprecation warning remains.
- `make check`: passed (tests, lint, production frontend build, generated-contract
  consistency and repository checks). Frontend formatting also passed. Shared
  defaults, conformance vectors and generated schema/digests remain unchanged.
- Interactive browser verification unavailable: computer-use browser inventory is empty.
- No firmware changes, flash, physical port access, hardware experiment, commit or push.

## Historical consolidation verification (October 31)

These checks predate the physical-only cleanup. They do not describe current
simulation features, which were removed. Completed after consolidation:

- Full host suite: **99 passed** in 72.38 seconds. One existing dependency
  deprecation warning concerns Starlette TestClient's httpx integration; no lock
  versions were changed to suppress it.
- Ruff: passed for host source, tests and shared scripts.
- React/TypeScript production build: passed.
- Generated-contract read-only check: passed. Diagnostic schema digest and C header
  remain byte-for-byte identical to the imported baseline.
- Repository resources and nonconflicting planned external GPIO assignments: passed.
- Active local Markdown links: checked, no broken targets.
- Isolated ASGI smoke: built dashboard HTML/assets, state and diagnostic schema
  endpoints served successfully. This is not interactive browser verification.
- Main node scaffold: built successfully with ESP-IDF v6.0.2 / ESP32-S3 / 16 MiB
  flash defaults. app_main remains empty; no RF/audio capability is established.
  ESP-IDF emitted nonfatal upstream Kconfig default-value notes.
- Default profile, public vectors, diagnostic schema/header and both dependency
  locks are unchanged. User scaffold CMake/C source files are preserved byte-for-byte.
- Build output, local sdkconfig, dependencies, environment and migration backups
  were checked against ignore rules.

No flash, physical port access, hardware experiment, Git commit or push was performed.
The command results are retained locally in `local/migration/verification.json`.

## Next work

1. Use [node development plan](node_development_plan.md) as the node capability
   work order. Confirm the printed board revision against the reference profile;
   then review and physically validate the implemented control/operation foundation
   using [Milestone 1 acceptance](milestone_1_review.md).
2. Bring up artifact transfer, known-reference speaker playback and microphone
   capture locally. Develop radio/link work alongside audio when the second node
   is available; add host integration with each real capability.
3. Build message transport, security, codec/secure voice, integrated recovery and
   measurement capabilities. Use the experiments to check complete coverage rather
   than creating separate firmware implementations for each experiment.
4. Complete the full physical procedure matrices as capabilities become ready.
   Preserve all 23 entries and their negative/recovery/evidence obligations.

## November 15 — Artifact interface definition (#2)

Defined `artifact_transfer_v1` for the six existing local artifact commands, with
strict arguments/results, four slots, 131072 bytes per file, 262144 reserved bytes
and 1024-byte chunks. Typed examples/checks preserve identical-chunk retries,
CRC/Base64/length validation, PCM counts, cleanup rules and committed lifetimes.
The host blocks missing/mismatched support before serial writes and validates
replies for explicitly advertised support. The three existing wire schemas and
firmware digests remain unchanged. Current firmware still advertises no artifact
transfer; storage, chunk handlers, final commit/readback and audio are not added.
`make check` passed 182 tests (35 new contract/session cases and the existing
74 native firmware cases), Ruff, the dashboard build, generated-contract drift
and repository checks. Frontend formatting, Markdown targets and Git whitespace
checks passed. Nine existing contract/profile/vector/header files are byte-identical
to main. The existing Starlette/httpx warning remains. No physical port was opened
and no board was flashed/reset by this contract work; firmware sources/headers are
unchanged, so an ESP-IDF rebuild was not required.

## November 15 — Bounded artifact reservations (#11)

Main firmware now implements `artifact.begin`, `artifact.list` and `artifact.delete`
through a portable RAM store: four slots, 131072 bytes per file and 262144 reserved
bytes total. Reserve the entire declared size, retain metadata without exposing
unfinished bytes, reject in-use deletion and free temporary reservations on claim
release, lease expiry or detected disconnect. Failed allocations/reply construction
leave existing files unchanged; exact command retries do not allocate/free twice.
Hello/health advertise only these three commands with generated artifact profile
metadata; health reports reserved bytes. Existing wire schemas/digests are unchanged.

`make check` passed **220 tests**, including **112 native C cases** (38 new artifact
cases), Ruff, the production dashboard build, generated-contract and repository
checks. Frontend formatting, local documentation links and Git whitespace checks
passed. ESP-IDF v6.0.2 built the main image: 0x3b3c0 bytes, 77% app-partition free.
All twelve existing contract/profile/example/header files match main byte-for-byte.
The existing Starlette/httpx warning and upstream Kconfig notes remain.

No physical port was opened or board flashed/reset. A native fixture explicitly
seeds committed/failed state only to test store lifetimes and consumer protection;
it does not validate final commit/hash or physical audio. Upload chunks (#14),
commit (#18), readback (#22), host workflow (#26) and RF-session-close integration
remain separate work. See the [walkthrough and checks](artifact_transfer_contract.md#reservation-implementation-and-review-11).
The user delegated remaining M2 implementation one issue/branch/PR at a time, with
small Conventional Commits, explanations and tests. Stop at each review-ready PR;
the user merges and confirms before the next issue starts. Physical checks require
coordination and their own evidence.

## November 16 — Artifact chunk admission (#14)

Added canonical Base64 decoding, CRC-32/ISO-HDLC and bounded contiguous chunk
writes. Matching written ranges can be retried with fresh identities without
rewriting/advancing; gaps, conflicts and partial appends fail unchanged. Writes
follow reply/cache admission, including under injected JSON allocation failures.
`make check`: 240 passed (20 new native cases), Ruff/frontend/contracts/repository
checks passed. Main ESP-IDF build: 0x3c0c0 bytes, 77% partition free. Original
flash backup verified; fresh pre-M2 snapshot running before the first batch flash.
No physical chunk qualification yet. User now authorizes builds/flashes/testing
and all remaining M2 PRs prepared as a stack without waiting for intermediate
merges. This supersedes the prior stop-after-each-PR instruction. All documented
audio wiring is confirmed; user is away, so listening/speech observations remain
for later. Printed board revision is still unobserved.

## November 16 — Verified artifact commit (#18)

Complete RAM bytes are hashed before immutable commit; short uploads remain
unfinished and incorrect final hashes become failed. Private prepared outcomes
are published only after reply/cache admission. Committed files survive release;
failed files require delete/restart. Removed the seeded committed-state fixture:
consumer guards now use actual upload and commit. `make check`: 250 passed,
including 10 new commit cases, lint/frontend/contracts/repository checks. Main
ESP-IDF build passed: 0x3c2c0 bytes, 76% app partition free. Physical validation
awaits completion of the fresh flash snapshot and the cumulative readback image.

## November 16 — Committed artifact readback (#22)

Added bounded reads with actual lengths, canonical Base64, CRC-32 and exact EOF.
Incomplete/failed/deleted files remain unreadable. All six artifact commands are
now advertised; their existing schemas/digests are unchanged. `make check`: 267
passed, including 17 new readback cases; lint/frontend/contracts/repository checks
passed. ESP-IDF build: 0x3c890 bytes, 76% app partition free. Fresh 16 MiB flash
snapshot SHA-256 verified, cumulative image flashed without NVS/eFuse changes.
Physical identity/schema/ELF matched and initial 1/1024/1025/48000/131072-byte
round trips passed. Negative/capacity/recovery checks are still being finalized.
Full M1/audio qualification remains separate; no operator listening is claimed.

## November 16 — Shared host artifact workflows (#26)

Added background upload/download jobs with exact readback length/bytes/SHA-256,
verified-only file persistence, bounded raw evidence/provenance and API/CLI
list/delete/progress/content/cancel. Restart records interrupted work without
resuming it. Cancellation retains the serial write lock until its bounded write
finishes, then cleans up; uncertain cleanup disconnects to release ownership.
`make check`: 290 passed (23 new host cases), lint/frontend/contracts/repository
checks passed. Firmware unchanged from #22. Physical host workflows passed at
1/1024/1025/48000 bytes plus cancellation/cleanup/recovery. Cumulative firmware
checks also passed full 131072-byte readback, raw negative/retry/hash/capacity
cases with zero framing errors/event gaps. Raw reports/stores/backups stay ignored
under local/m2-batch. Full audio/M1 physical qualification remains open.

## November 16 — Node file inspector (#33)

Added upload/list/retrieve/delete and verified host-byte saving in the node detail
view, with live progress, hashes, retained failure/cancel findings and exact
server-computed readiness. Disconnected, unsupported, busy, incomplete and in-use
actions are gated. Fixed a browser-observed fast-completion refresh race and
ignore stale list responses. `make check`: 293 passed; frontend build/format and
repository checks passed. Actual browser/node upload/retrieve/save at 1025 bytes
matched exact hash/bytes; invalid-ID failure, 131072-byte upload cancellation at
4096 bytes with cleanup, deletion, offline gating/history and reconnect passed.
QA server stopped and port released. Artifact image ran with advancing health and
zero observed gaps/framing errors through roughly six hours before intentional
reconnect; this is limited observed control evidence, not full M1/audio closure.
Screenshot: Codex visualization m2-file-inspector.png. Next is #23 playback.

- November 16 #23: implemented explicit per-board finite local PCM playback, committed-file pinning, fixed 1/8 software amplitude, configured 6 dB hardware gain, DMA completion/source counts and bounded stop/ownership cleanup. Separate audio supplement preserves existing schema digests. Full checks passed 310 tests with no skips, lint/frontend/contracts/repository checks; audio-enabled IDF build passed. Physical hearing, printed revision and instruments remain unobserved. See [audio behavior and checks](node_audio.md).

- November 16 #24: finite INMP441 left-slot capture converts 24-bit input to signed-16-bit LE without added gain, discards declared startup frames and publishes only complete hash-committed PCM. Capture failures/cancel stop DMA then remove partial reservations. Full checks passed 336 tests (43 audio), no skips, plus lint/frontend/contracts/repository; IDF image 0x43e90 with 73% free. Cumulative identified-board playback/capture counts, independent hashes, sequential/cancel/recovery passed on boot 60 with zero observed framing errors/event gaps. Printed revision, speech response, listening and instruments remain pending. See [audio checkpoint](node_audio.md).

- November 16 audio signal finding: inspecting captured PCM revealed all-zero samples. A minimal physical probe reproduced it; raw left/right slots were also zero after startup, so conversion/slot selection alone does not explain the observation. DMA counts/hashes pass but microphone response is unverified. Raw counters and evidence are retained. Physical supply/ground/data/clock/breakout investigation and speech/listening remain pending; #42 must stay incomplete.

- November 16 #32: shared physical audio jobs now expose capture/play/retrieve/stop through API/CLI, reuse verified file downloads, wrap unchanged PCM as WAV, inspect count/hash/waveform/silence/clipping and retain separate operator listening notes. Cancellation, lost-result idle reconciliation, live capability loss and interrupted restart preserve errors/evidence. Full checks passed 360 tests, including 24 new host cases, no skips; lint/frontend/contracts/repository checks passed. Actual host 24000-sample WAV/hash, explicit all-zero warning, quiet playback driver completion, cancel and recovery passed. Microphone response remains unverified. See [host audio workflow](node_audio_workflows.md).

- November 16 #38: node inspector now exposes shared local capture/play/stop, verified waveform/count/hash/silence/clipping findings, file playback/WAV inspection and separate listening notes/laptop preview. Busy/unsupported/previous-boot controls gate explicitly; reconnect starts with fresh health age. Full checks passed 361 tests (25 host audio), no skips, plus final frontend build/format. Real-board browser capture/play/cancel/error/recovery and actual disabled-firmware gates/history passed; audio image restored and port released. WAV endpoint bytes verified; in-app download location, light/mobile visual QA and acoustic/electrical qualification remain unconfirmed. See [UI check steps](local_audio_ui.md).

- November 16 #42 partial qualification: prepared a deterministic quiet PCM/WAV and operator packet, read-only bounded evidence collection/consistency checks, attended procedure and compact source evidence manifest. Full checks passed 383 tests (22 packet checks), no skips, plus lint/frontend/contracts/repository. Actual current-image bad CRC/SHA, odd PCM and unfinished-play rejection plus valid playback/capture recovery passed on boot69; all microphone samples/raw slots remain zero. Actual automated recovery evidence is copied into the ignored packet. Operator listening/speech response, printed revision, instrument observations/limitations and physical USB recovery #21 remain pending. #42 stays open/draft; no complete hardware qualification is claimed. See [physical audio review](milestone_2_audio_review.md).

This November 16 entry records the historical checkpoint, including its then-open/draft qualification status. The November 22 soldered-protoboard follow-up below records later nonzero microphone response for that assembly; it does not erase the earlier evidence or establish full qualification. Issues #42 (physical audio qualification) and #21 (physical USB recovery) remain open. Merging the preparation tooling is not hardware qualification.

## November 22 — Radio dashboard (#34)

Experiments → IF-02 now exposes the shared one-message radio backend with live
preflight, start/stop, direction/modem settings, exact byte/hash findings, actual
receiver signal, retained history and evidence downloads. Missing peers, occupied
bench and invalid settings disable start. Full IF-02 and hardware qualification
remain pending. Browser checks used isolated real C cores with test-only serial/
SPI boundaries; both directions, missing observation versus verified bytes,
shared ownership, cancellation/idle cleanup, missing peer and light/dark/mobile
layout passed. Corrected a narrow-screen experiment grid overflow. No physical
port was opened.

`make check` passed 424 tests without skips plus lint, production frontend build,
generated contracts and repository checks; frontend format check passed.

## November 22 — Fragment planning (#28)

Added bounded, allocation-free packet planning and exact 40-byte header/body
encoding at 65,536 useful bytes/4,096 fragments, with sequence exhaustion checks
and 199-byte protected capacity. Existing single-frame encoding uses this public
module. Protected headers reserve a full tag; complete protected output remains
unavailable until GCM exists. Boundary/max/rejection checks compare independent
wire vectors and exact reconstructed bytes. Operator execution is still limited
to one fragment pending reconstruction and scheduling. No board is connected.
See [limits and checks](radio_fragments.md).

`make check` passed 435 tests without skips, lint, frontend build, contracts and
repository checks. The selected-board ESP-IDF build passed (0x51100-byte image,
68% app partition free); no flash or physical serial access occurred.

## November 22 — Bounded receiver reconstruction (#35)

Added opaque one-message reconstruction with fixed session/roles/expected hash,
bounded allocation/deadline, exact missing-index pages, reorder/duplicate handling
and once-only hash-verified output. Failures/cancel scrub and release bytes while
retaining missing indexes; old IDs cannot restart. Late conflicting packets leave
already borrowed delivered bytes valid. Existing single-frame reception now uses
the canonical multi-fragment parser. Multi-fragment scheduling/advertisement and
physical RF acceptance remain pending. See [reconstruction](radio_fragments.md).

`make check` passed 447 tests without skips plus lint, production frontend build,
contract and repository checks. Selected-board ESP-IDF build passed (0x511e0-byte
image, 68% app partition free). No physical port was opened.

## November 22 — Referenced ACKs (#40)

Added canonical ACK matching and a bounded receiver scheduler with fresh ACK
sequences, one pending response, 16 exact frame-hash cache entries and a declared
retry horizon. Wrong/unknown/stale references cannot match; replay classification
never schedules ACK. An eligible identical retry re-ACKs without another insertion
or delivery. Protected ACKs and full operator ACK/retry support remain unavailable
until security/scheduler integration. See [reliability](radio_reliability.md).

`make check` passed 452 tests without skips plus lint, production frontend build,
contract and repository checks. Five ACK-focused cases also passed after aligning
the cache test's timestamps monotonically. Selected-board ESP-IDF build passed;
no flash or physical serial access occurred.

## November 22 — Bounded stop-and-wait sender (#43)

Added a real-radio-backed sender that copies immutable originals, applies
applied-modem airtime deadlines and zero/one/two retry limits, validates exact ACK
references and reports attempts separately from originals. Cancellation at every
phase stops further work; exhaustion leaves the radio reusable. Source/session
sequence high-water state rejects restarts, and both undrained TX/RX observations
remain readable after bounded deadline cleanup. Nineteen focused public cases
pass. Multi-fragment execution/capability wiring and physical acceptance follow
in #47; no ESP is connected. See [reliability](radio_reliability.md).

`make check` passed 471 tests without skips, lint, production frontend build,
contract and repository checks. Selected-board ESP-IDF build passed. All 19 hashes
from the original checkout's preserved local changes still match; no flash or
physical port access occurred.

## November 22 — Soldered protoboard audio follow-up

The user connected Node A (`esp-a4cb8fa21878`, boot 25) after soldering the
protoboard and confirmed the original GPIO map. Using its existing
`b96c0ca-dirty` audio image (build `a5ecf08a0ce76daf85ae05f49464c549c2b094cb7a241048bd5bb5e35acf3041`),
with no flash/reset, three-second capture/readback produced 24,000 varying
signed-16 samples at configured 8 kHz. PCM length/hash matched independently;
RMS was 2375.69, extrema -5865/7213, with no clipping or reported overflows.
The user confirmed recognizable speech in laptop playback. This replaces the
earlier all-zero microphone response finding for this assembly.

The user then found an unsoldered amplifier VIN-to-3V3 connection and repaired
it with USB disconnected. On reconnect (boot 27), the lower-level reference was
not heard, but a three-second 2 kHz reference with source peak 24,000 was clearly
audible. Fresh raw speech was recognizable on the laptop, yet inaudible on the
node. A separate high-pass/boosted/soft-limited diagnostic copy produced audible
but faint or distorted speech. This supports the local audio path; intelligible
node playback and full audio qualification remain pending. DSP processing may
contribute to the diagnostic copy’s distortion.

Retaining four 48,000-byte artifacts reproduced two driver-start allocation
failures: the largest internal block was 90,112 bytes versus a 96,000-byte output
buffer. After removing three independently backed-up older test files, the same
recording played to completion with zero underflows. This is an operational
workaround; bounded playback buffering/level control still needs improvement.
Raw jobs, metrics and private recordings remain ignored under the original
checkout’s `local/audio-qualification/2026-11-22-protoboard-01`. No new RF image
was installed and no physical RF result is claimed.

## November 22 — Multi-fragment shared runs (#47)

One-message radio execution now composes the bounded packet modules and supports
up to 65,536 bytes/4,096 fragments, optional stop-and-wait with zero/one/two
retries, explicit preparation budgets and safe terminal cleanup. The shared
API/CLI/dashboard independently verify source/recovered bytes and reconcile DATA
originals, attempts, accepted fragments, delivery and ACK traffic. Telemetry gaps
leave byte verification visible but dependent accounting incomplete; missing-index
reports require every numbered part and matching receiver totals. See
[review commands and hardware obligations](physical_radio_runs.md).

`make check` passed 501 tests without skips, lint, production frontend build,
generated contracts and repository checks. The only warning is the existing
Starlette/httpx deprecation. Physical RF qualification remains pending.

Selected-board ESP-IDF build passed (0x53300-byte image, 68% app partition free);
frontend formatting passed. Browser checks on isolated C serial/SPI fixtures
verified both directions, a three-fragment ACK/retry run, exact missing index 0
after dropped DATA, over-limit rejection, history, light/dark appearance and
390-pixel layout without horizontal page overflow. No console errors or warnings
were observed. The final screenshot is an ignored Codex visualization named
`multi-fragment-radio-software-fixture.png`; it is not physical RF evidence.

## November 22 — Session-security contract (#44)

[Session security](security_sessions.md) now maps the selected key/nonce/header
contract to existing APIs, inventories secret fields and future persistence
guards, separates retry duplicates from replay, and defines cancellation/
exhaustion/retirement behavior. Protected DATA/ACK/ECHO and final-sequence public
examples have independent AES-GCM encryption/decryption checks, including every
AAD byte, ciphertext/tag mutation and wrong nonce/source key. The test oracle
is dev-only Cryptography 50.0.2; fixed public keys are not production provisioning.

A new public NodeSession regression reproduced rejected key values appearing in
validation-error text. Session argument errors now omit supplied values before
trace/error persistence; the regression passed after the fix. This does not
implement successful protected provisioning. Current schema/capability gates
still accept only unprotected sessions with null keys.

`make check` passed 511 tests without skips, lint, frontend build, generated
contracts and repository checks; the existing Starlette/httpx deprecation remains.
No firmware behavior or wire digest changed, so no new IDF build or physical
access was needed. GCM/session lifecycle/replay/host provisioning and physical
security qualification remain the following issues.

## November 22 — Authenticated-frame primitive (#48)

`security/frame_crypto` now imports volatile non-exportable AES-128 PSA handles,
seals exact protected frames and verifies into private scratch before returning
plaintext. Full 40-byte AAD, 12-byte header-derived nonce and 16-byte tag are
explicit. Temporary buffers are scrubbed; failed output is unchanged with zero
written bytes, and failed key destruction preserves ownership for recovery.
No public test key is built into the primitive. See [frame cipher](frame_crypto.md).

Ten native checks link the actual pinned IDF crypto source and cover all public
DATA/ACK/ECHO/max-sequence vectors, every changed frame byte, wrong source key,
valid recovery, empty ACK and buffer/key-owner bounds, plus 200 import/destroy
cycles. The first known-answer check was observed red before implementation.
The complete suite passed 521 tests without skips. A lint-only CMake-string
line length was corrected; the focused cipher checks and remaining lint/
frontend/contracts/repository stages then passed. The selected-board IDF build
passed (0x53300 bytes, 68% app partition free), without flashing.

Current sessions still accept only unprotected mode and report `security_gcm`
false. Key/nonce ownership, replay, host provisioning and physical acceptance
remain pending; native software crypto does not validate ESP acceleration/timing.

## November 22 — Owned keys and nonce lifetime (#52)

Firmware now binds separate private source key handles and monotonic sequence
reservations to owned run/session/role state. Close, stop, lease loss, disconnect
and controller reset retire readiness and keys; stale cached setup success cannot
recreate old state. Final-sequence reservation/encryption cannot wrap or repeat.
Temporary decoded keys, raw records and all owned JSON allocations are wiped,
including parser rejection, allocation failure and unfinished input at lease loss.
See [session lifecycle](session_key_lifecycle.md).

Public-boundary regressions were observed failing before their fixes for nonce/
setup ownership, parser deallocation and retained partial input. The focused
lifecycle/owner/host-gate checks pass 19 cases; 160 allocation-failure positions
and a real exhausted native key store exercise cleanup. The final `make check`
passed 539 cases without skips, lint, frontend build, contracts and repository
checks. The existing Starlette/httpx deprecation remains. Selected-board IDF
build passed (0x5b830 bytes, 64% app partition free), without flashing.

The execution vocabulary/digest changed with the selected protected setup shape;
main-control/diagnostic/artifact/audio digests did not. Protected RF and ordinary
host provisioning remain explicitly blocked; `security_gcm` stays false. Key
byte freshness is the trusted host’s OS-CSPRNG responsibility in #63, not a claim
that the node proves randomness or detects every cross-boot reuse. Physical
security, resource headroom and timing remain pending. Original 19 local-file
hashes still match the preservation snapshot.

## November 22 — Checked local crypto measurements (#53)

Added a bounded public-vector single-node benchmark with separately checked first
calls, 50 warm-ups and requested timed samples for encryption, decryption, invalid
tags and copy baseline at 16/64/160/199 bytes. Actual platform timestamps enclose
one-shot PSA calls; setup, output checks and USB/RF stay outside. The additive
profile, shared API/CLI, raw evidence and independent completeness assessment
preserve partial counts and block distributions after cancellation/sample loss.
Full `make check` passed 556 cases without skips, lint/frontend/generated-contract/
repository checks; the selected-board IDF image is 0x641a0 bytes with 61% app free.
No flash or physical benchmark occurred. Three batches per size per physical node
and target acceleration/resource qualification remain pending. All 19 preserved
files in the original checkout still match their hashes. See
[review and physical instructions](crypto_benchmark.md).

## November 22 — Protected replay and retry acceptance (#60)

The owned source-key context now authenticates before a 128-frame replay window
and commits only successful metadata/insertion policy. A 16-entry accepted-DATA
hash cache allows fixed-horizon exact retry re-ACKs, without second insertion or
delivery. Protected node execution retains sealed DATA for exact retries and
creates fresh referenced ACKs using the local source owner. Structural header
inspection never exposes ciphertext as plaintext; budgets/RX limits include tag
overhead and 56-byte ACKs. Available selected radios now advertise node GCM
support; shared host provisioning remains gated pending #63.

Full `make check` passed 562 cases without skips, lint/frontend/contracts/repository
checks; selected-board IDF build passed (0x65390 bytes, 60% app free). Six focused
window/node cases include a two-C-node lost-ACK exchange with one delivery and
independently identical recovered bytes/hash. No physical port or flash was used.
All 19 preserved original-checkout files still match. Physical #67 and protected
host provisioning remain open; see [review and validation](protected_replay.md).
