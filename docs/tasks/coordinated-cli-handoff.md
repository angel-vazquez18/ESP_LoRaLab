# Task: Run the coordinated sprint from Codex CLI

Historical dispatch handoff. See [engineering status](../status.md) for the current scope, software coverage and bench results.

Software dispatch was authorized on December 9, 2026. The four scoped workers may proceed on the pinned base. Physical execution requires its own renewed approval and current bench prerequisites.

The continuation batch covers engineering implementation, verification, physical
readiness and release evidence. Release engineering owns traceability, integrity
checks, measured results, reproducible instructions and release manifests.
Homar's academic draft remains separate from sprint assignments.

## Context to load

Use `/Users/anken18/Documents/ESP_LoRaLab-milestones` on `dev/coordinated-implementation`. The approved base is `0b4201bb7c1dc5b46649a5c4291876baf628a696`. The recorded upstream main is `584d84dfdca97dc4370d397e87e19078cb7cde5a`. The base includes the separate open SPI PR #274. Homar's report draft is PR #273. The prior architecture pilot, synchronization and GitHub reconciliation are complete. Check for drift before dispatch and handle only new upstream changes. Preserve the existing dirty integration checkout and independent primary checkout.

| Open first | Purpose |
| --- | --- |
| [Root agent instructions](../../AGENTS.md), [project brief](../project_brief.md), [domain context](../../CONTEXT.md), [status](../status.md) | Durable operating rules, scope and verified implementation |
| [Synchronized baseline](synchronized-sprint-baseline.md), [CLI checkpoint](../../local/sync-20261209/execution-readiness/cli-checkpoint.md) | Exact source, unfinished work and current execution state |
| [Readiness report](../../local/sync-20261209/execution-readiness/execution-readiness.md), [issue ledger](../../local/sync-20261209/execution-readiness/issue-evidence.csv) | Reconciled backlog, build and bench evidence, and six independent issue status fields |
| [Procedure book](../test_procedures.md), [qualification checklist](../experiment_implementation_checklist.md), [CDR](../secure_lora_comms_testbed_cdr.pdf) | Exact 23 required physical procedures, evidence and academic deliverables |
| [Agent operations](../multi_agent_operations.md), [task template](../task_template.md), [hardware references](../../hardware/README.md) | Existing roles, shared claims, bench policy, validation and handoff format |

The first delivery is protected known-data exchange both ways, then a live microphone-to-receiver speaker demonstration in both directions and an export with exact settings, hashes, operator listening and cleanup. Use fixture evidence to verify software and actual identified boards for physical cases. All 23 procedure qualifications remain open. Unfinished implementation is #49, #96, #101, #103 and #106. Release evidence is #108. The separate 14 hardware acceptance issues remain visible in the issue ledger. Retain the measured physical directional gap and investigate it when it prevents the workflow or invalidates required measurements. Angel owns host, evidence and demo workflows. Homar owns hardware/firmware and coordinates the report draft. The course deadline, PDR source and persistent-settings interpretation are still open.

## Initialize in macOS Terminal

Run this block in the Terminal you will use to start or resume the lead. It only lists local state. It does not rebuild, fetch, rebase, reconcile GitHub, or open USB.

```sh
lora_repo="$HOME/Documents/ESP_LoRaLab-milestones"
lora_workers="$HOME/Documents/ESP_LoRaLab-sprint"
lora_handoff="$lora_repo/local/sync-20261209/execution-readiness"
lora_claims="$lora_handoff/cli-claims"

cd "$lora_repo"
codex --version
codex login status
codex features --enable multi_agent_v2 list | awk '$1 == "multi_agent_v2"'
git status --short --branch
git rev-parse HEAD origin/main
for lora_task in usb-ownership protected-link live-timing release-evidence; do
  git -C "$lora_workers/$lora_task" status --short --branch
  git -C "$lora_workers/$lora_task" rev-parse HEAD
done
python3 scripts/task_claims.py --state-dir "$lora_claims" list
```

Expect CLI 0.175.0, a signed-in account, `multi_agent_v2` true and four clean detached workers on the full approved base. The integration checkout has recorded local edits. An effective feature listing on this installation reported false without the explicit enable flag, so the launch and resume both pass it. The interactive project trust prompt, if shown, must be handled for the known integration checkout. Confirm GPT-6 Luna medium in `/status` on entry. If needed, use `/model gpt-6-luna --reasoning=medium` and check again. Account access is verified by the live session.

Use the prepared `cli-claims` path consistently. It is the existing claim tool's supported isolated state directory and keeps software claims separate from bench state. Before dispatch, verify that the standard claims registry at `~/.local/state/esp-loralab` has no conflicting work from a previous session. If a prior claim exists, reconcile it with the recorded owner before starting a competing claim. Each worker that needs host dependencies can run `uv sync --project testbed --locked` from its own checkout. Use `make setup` only for a worker that needs frontend dependencies too. Native tests and firmware builds use the prerequisites in [development](../development.md). Check each worker checkout for a compatible project environment before running tests.

## Launch the lead

```sh
lora_cli_flags=(
  --cd "$lora_repo"
  --model gpt-6-luna
  -c 'model_reasoning_effort="medium"'
  --enable multi_agent_v2
  --sandbox workspace-write
  --ask-for-approval on-request
  --add-dir "$lora_workers/usb-ownership"
  --add-dir "$lora_workers/protected-link"
  --add-dir "$lora_workers/live-timing"
  --add-dir "$lora_workers/release-evidence"
)
codex "${lora_cli_flags[@]}" "$(cat "$lora_handoff/launch-prompt.txt")"
```

In the composer, run `/status`, then `/rename esp-loralab-lead`. Save the actual session UUID and name to the local CLI checkpoint. Use a different name if this name already identifies another session. Use native delegation for the authorized software scopes. The physical bench gate does not control software dispatch. The project sets a four-worker limit and provides role instructions under `.codex/agents/`. Follow the [model assignments](../multi_agent_operations.md#baseline-and-launch). Verify the worker's effective binding rather than inferring it from the role name or lead settings. If the selector cannot set the model and reasoning, launch the worker in an isolated CLI with explicit flags and the same task lease and exact worktree. These writable roots permit the implementation. Per-worker claims enforce ownership by workflow.

### Initial claim assignments

All paths in the scope column are relative to the assigned worktree. The lead creates each claim when dispatching, passes the exact base and uses these unique owner IDs. Use one `--scope` per path. Confirm that the worker reports its own worktree root and exact approved base before editing.

| Task ID | Owner ID and role | Initial file scope and expected result |
| --- | --- | --- |
| `usb-ownership` | `usb-host`, Host/HIL | `testbed/src/lora_testbed/nodes.py`, `testbed/tests/test_nodes.py`, `testbed/tests/test_serial_ownership_matrix.py`. Reproduce and isolate USB enrollment reset/ownership in fixtures. Escalate any needed change to common interfaces. |
| `protected-link` | `link-host`, Host with firmware review | `testbed/src/lora_testbed/fault_matrices.py`, `testbed/src/lora_testbed/fault_accounting.py`, `testbed/tests/test_fault_matrices.py`. Scope one bounded #96 or #101 slice first. Use existing retained-frame and numbered-session components. Request shared contract and firmware changes from the lead. |
| `live-timing` | `clock-timing`, Timing | `docs/tasks/live-timing.md`. Propose an evidence-backed V4.2 pulse/capture map and test plan. After #46 pin review with Homar, claim the precise software files needed for #49 and #103. Keep saved/rolling analysis and live instrument qualification distinct. |
| `release-evidence` | `release-editor`, Evidence | `docs/tasks/release-evidence.md`. Link artifacts and qualification gaps to #108. Subsequent assignments cover traceability, independent verification, reproducible metrics and release manifests. |

The lead owns shared contracts, generated files, hardware profiles, central status and integration. Start with a 60-minute lease and a 25-minute checkpoint per worker. These are coordination limits. Run build/test processes with finite timeouts and escalate after two distinct failed approaches. Record actual checks, findings, worktree diffs, pending review/merge, and next action before claiming a new slice. Keep native threads and workers from directly accessing the physical bench or operator credentials.

## Monitor and interrupt

- In the lead TUI, `/status` shows session configuration and `/subagents` inspects or switches to native worker threads. From another Terminal on the same local server, `codex agents --enable multi_agent_v2` opens the session overview. Use a single supervising lead.
- Re-run the claim-list command above to see owners, leases and any stale reservation. Observe a worker's edits with `git -C "$lora_workers/<task-id>" status --short` and `git -C "$lora_workers/<task-id>" diff --stat`. The checkpoint records the last verified milestone.
- For a planned pause, ask the lead to stop dispatch, stop the worker threads and save the checkpoint. To interrupt an active turn, use the terminal's shown interrupt shortcut (normally Esc when the composer is focused). Ctrl-C may interrupt or close the TUI depending on its state. Confirm each worker and the operator's independent bench executor have stopped, and then use `/exit` to close the idle lead. A TUI interrupt is separate from physical run stop and cleanup.

## Resume and recover

Run the initialization and flag blocks again in a fresh Terminal through the closing `)` of the array. Enter the lead UUID recorded in the checkpoint. The CLI also accepts the exact saved name.

```sh
printf 'Saved lead session UUID or exact name: '
read -r lora_lead_session
codex resume "${lora_cli_flags[@]}" "$lora_lead_session" \
  "Read docs/tasks/coordinated-cli-handoff.md and local/sync-20261209/execution-readiness/cli-checkpoint.md. Reconcile live workers, claims and bench state before dispatch."
```

After a crash, inspect thread states, `git status` and diffs in affected worktrees, and the shared claim list. Confirm the prior worker stopped before renewing a lease or handing the scope to another worker. An expired claim still reserves its paths. Renewal permits retained edits on the same detached base. Release keeps files and does not terminate a live worker. Use the actual task and owner from the table or claim list. For example:

```sh
python3 "$lora_repo/scripts/task_claims.py" --state-dir "$lora_claims" \
  resume usb-ownership --owner usb-host --minutes 60
# Only after the prior worker has stopped and the handoff is recorded:
python3 "$lora_repo/scripts/task_claims.py" --state-dir "$lora_claims" \
  release usb-ownership --owner usb-host
```

If the session is missing, use the same launch command. The bootstrap reconstructs from the checkpoint, Git and claims before assigning work. If the base moved, preserve diffs and let the lead handle only the new upstream change and verification. Keep active claims reserved until ownership is settled.

For an interrupted **physical** operation, the designated operator uses the private bench terminal. With its backend reachable, inspect `uv run --project testbed --no-sync python scripts/hil.py status`. Stop the exact recorded run through the applicable operator workflow. If the backend is unavailable or the journal state is uncertain, keep the bench reserved and inspect the retained evidence. When the previous executor is gone and attended recovery is explicitly approved, run:

```sh
uv run --project testbed --no-sync python scripts/hil.py reconcile \
  --actor "$lora_bench_operator" --task "$lora_approved_recovery_task"
```

Set those two values from the current approved policy. Resume RF only after positive identity, idle and cleanup observations. A lost device, unknown image or uncertain cleanup needs the operator. Keep recordings, hashes and backup artifacts private and keep session keys out of logs.

## Outstanding prerequisites

- **Before software dispatch:** Verify the four worktrees and the account's model, reconcile active claims and native threads, and check each worker's exact scope and test bounds. The first bench window has a separate approval gate. A local reveal of a connected board is separate from granting enrollment, flashing, RF, recording or recovery.
- **Before bench work:** Confirm A `esp-a4cb8fa21878` and B `esp-f85b1ba27744`, V4.2 GC1109 profile and installed build, both 915 MHz antennas, released ports, one operator/backend, bounded actions, deadline and cleanup/RF budgets. Record the exact individual data and voice cases, listening/recording participation and retention. Earlier authorizations have expired. The approved managed policy and operator token stay in the bench environment. The managed interface supports bounded USB, single-frame ACK-disabled RF and manifest-pinned deployment/recovery. Use the separately approved attended path for protected voice and procedures outside that interface.
- **Before further qualification or publication:** Approve the exact lab, timing wiring/instrument, reset and extended run cases when needed. Review and verify new work on the synchronized baseline. Follow existing GitHub authorization for pushes and PRs. Leave merge decisions to the user/team. Final sign-off also needs the course deadline and expected PDR/CDR deliverable details.

## December 10 experiment implementation handoff

The completed audit supplies the 81 required case families and 2,904
compiled plan rows. Continue from the frozen worker increments and
the current checkpoint. Use the shared backend for dashboard experiments
and preserve the separately approved attended workflow for aggregate RF,
voice and operational procedures.

The retained verified slices include the VOICE-02 playback correction,
IF-03 numbered six-by-100 cases and attended restart, SEC-04 named
campaigns, OPS-01 C7 linked batch timing and Stop evidence, exact dashboard
case selection, and VOICE-04 acquisition and review.
Current managed HIL policy does not authorize the new aggregate routes.
All physical qualification claims still require the applicable
procedure, actual device identities, evidence and bench approval.
[Current checkpoint](../../local/sync-20261209/execution-readiness/cli-checkpoint.md)

[Codex CLI reference](https://learn.chatgpt.com/docs/cli/reference) · [interactive controls](https://learn.chatgpt.com/docs/developer-commands?surface=cli) · [native subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents)

## December 12 final-node software continuation

All physical execution is deferred until Homar's final nodes are available.
Use the current retained candidate and scoped leases recorded in
`local/sync-20261209/execution-readiness/final-node-integration/checkpoint.json`;
its integrated-01 inventory and worktree map supersede earlier runtime preparations
for this software batch. The base commit and separate main checkout are unchanged.
Homar C5/V4.3 R2 compatibility is opt-in; preserve the V4.2 profile.
`docs/physical_validation/` contains execution guides, while the procedure manual
and qualification checklist remain authoritative. GitHub issue/project updates
are now authorized; implementation-complete issues may close independently of
merge and physical qualification, with explicit source/tests/merge/validation links.
No source push, merge, tag or release publication is authorized.


### December 12 — final-node integrated-02 batch

Sealed 1,691 input paths at inventory `b72c3c03bf852f46141dd9f1be62a29c68fb631424f5f474cb26eefc9e7f1c4a`, base `0b4201bb7c1dc5b46649a5c4291876baf628a696`. Previous backend/firmware worker diffs and untracked hashes are retained in `final-node-integration/worker-closeout`; their claims were released after confirming both workers stopped. Four explicit native assignments now use Luna medium (physical guides), Sol high (trusted timing and independent review), Sol medium (mount/C5 compatibility verification), isolated worktrees and 60-minute leases/25-minute checkpoints. See `final-node-integration/completion-worktrees.json` and `checkpoint.json` for paths and claim IDs. Integrated PKT-02 custody/nested exports, fixed PKT-03 and SEC-03 producer/host slices, actual ESP32 clock provider and C2 dispatch/export; root shared interfaces remain lead-owned. Counts remain 15/23 and 69/81 pending independent acceptance. Physical operations deferred; all earlier USB ports released. SEC-02 live worker was stopped by an execution safeguard; preserved partial outputs, no bypass/reassignment, supported saved-evidence review retained. Next actions are review corrections, narrow timing completion, final guarded verification and authorized issue reconciliation.


### December 12 — reviewed coverage checkpoint (19/23, 76/81)

Independent fixed-source review accepted PKT-02 C3/C4, PKT-03 C3, SEC-03 C1/C2, VOICE-04 C3 and TIME-02 C2 processing. Previous ledger retained in final-node-integration/previous-ledger; current existing ledger updated to 19/23 and 76/81, 3 campaigns, 0/23 physical. Reviewer accepted carrier-specific deployment approval, historical gain/supply validation and both-direction timeout custody. Root focused corrections passed, including six timeout variants and 87 audio/policy/build checks; final combined regression remains pending. Four GitHub implementation issues and Project cards completed via authenticated CLI after connector HTTP403. Claims final-trusted-timing-completion and final-clock-build-provenance active, final-voice03-live-consumer patch integrated and worker claim released. No physical operation; all user modifications and worker packets retained. Next concrete action: exercise integrated receiver-demand/continuous-clock path, review MODEL control custody, then freeze/build/regress final candidate.


### December 12 — final applicable regression running

Reviewed software coverage is 21/23 procedures/live host/dashboard and 78/81 required families; three generic campaigns and 0/23 physical. MODEL-01 C3 and VOICE-03 C2 accepted by independent Sol-high review after original control, signed timing, actual reader/clock path, failure custody and UI checks. Every worker claim is released. Final source frozen at 1,703 paths, SHA `c90b63cb94149d0db57d846a6fbd9c8e9266a264fdec6f8e270c82fd9bb25931`, base `0b4201bb7c1dc5b46649a5c4291876baf628a696`, dirty integration preserved. Four isolated applicable test shards are running in command session 78768 with explicit per-process imports, rootdir and immutable 138-ID exclusion guard. No final regression result yet. Exact managed C5 lab build and clock preset verify; preset is compile-only, not approved wiring/deployment. Remaining implementation families: SEC-02 C1/C2 live path stopped by safeguard; TIME-02 C3 lacks a defined production instrument controller. Physical remains deferred. Historical packet indices (112+98 entries) revalidate with no mismatches; prior packets restored and current release ledger kept in final-node-integration. Next: collect all shard results, resolve any real regression, final release integrity/index and GitHub package disposition.


### December 12 — final regression follow-up, not yet a passing release

All four source-frozen shards completed: 2,509 passed, 3 failed, 1 skipped out of 2,513 selected; 138 historical excluded IDs enforced. The three failures were corrected test assertions (compact C5 typed metadata and case-vs-parent receiver metrics); the complete 44-test audio module and both C2 workload cases passed. The existing opted-out MEM-01 full native codec observer fixture was then enabled and ran 398 seconds, but assessed inconclusive. Preserve this failure; no passing final aggregate yet. All 122 failed fixture originals were copied to final-node-integration/mem01-regression/original-fixture before any pytest rotation. A clean claimed Sol-high worker now owns bounded diagnosis at /private/tmp/esp-final-completion.fvdqafok/mem01-debug, task final-mem01-native-regression, owner mem-debug-sol; memory_matrix.py and a narrow regression test only, shared producer patches lead-owned. The diagnosing-bugs skill is applied: fast red-capable replay before another long run. Historical SEC-04 discrepancy independently reviewed (13 pass, 1 failed/inconclusive, 10 skipped); raw source hashes intact and outer assessment digest remains unmatched. No historical rewrite or physical operation. Next: minimize/replay the native MEM finding, fix only demonstrated cause, rerun applicable affected/final gates and finish the release index.


## New-node provisioning and speaker handoff — December 12

Both reported Homar C5/V4.3 nodes are flashed with clean isolated snapshot `12abda636473b6ff4d5870b86945e99d8bb29c42`, build `0189c974ba7a4c5d46aa5887391cd62577b16c391c350130d758aff021397dcb`. Identities: A `esp-8cfd49b5b78c`, B `esp-441bf66f99e4`. Two matching private full backups per device are retained. Separate flash readback was explicitly waived by the user after preserved serial-stream failures; built-in write checks passed. No repeated A write occurred. Original working edits and separate main checkout remain unchanged; no remote publication.

Speaker smoke through the authoritative backend completed both one-second tones, 8,000 samples each, DMA complete, zero reported underflows, cleanup confirmed. Listening is pending. No RF/microphone operation or full procedure qualification. Both ports released; backend session34328/PID56093 remains running. Read `local/hil/homar-c5-deploy-m9q1t87l/deployment-checkpoint.json` and `provisioning-summary.json` for exact provenance and failed-attempt disposition. Current source claims were not reassigned for this attended operator task; review worker `/root/c5_provision_review` completed its software-only scope. Next: record operator listening; further physical cases need their applicable scope.

Speaker follow-up: operator reported speakers disconnected during the first tone. Original evidence is unchanged and receives no acoustic credit. An already-started one-second repeat completed, followed by the requested three-second tone on each node (24,000 samples, DMA complete, zero reported underflows, runner cleanup confirmed). Listening remains pending; both ports released. Evidence: `local/hil/homar-c5-deploy-m9q1t87l/speaker-smoke-three-seconds/summary.json`; session23587. No RF/microphone use or full qualification credit.

Speaker listening outcome: operator reports no audible output after the three-second tones and replacement speakers rated3W/8ohm. Stored as a failed acoustic observation; original DMA-completion records unchanged, pre-listening summary/index preserved. No new physical operation or qualification credit. Next: confirm amplifier OUT+/OUT− wiring and obtain discriminating amplifier-power/enable/I2S observations.

Post-solder speaker checkpoint: the single connected node is B `esp-441bf66f99e4`, now at `/dev/cu.usbmodem214601`; map by USB identity, not prior port names. Operator reports soldering header connections after missing VIN. One3s playback completed, then requested5s total as3s+2s clips (firmware limit3s/clip). All driver operations completed; audible outcome and new VIN/SD measurements pending. No RF/capture, port released. Evidence `local/hil/homar-c5-deploy-m9q1t87l/speaker-smoke-five-seconds/summary.json`, session97286.

Microphone diagnosis: nodeB localcapture7450a681-0818-4854-9f17-5d159fb8a336 andplayback2ff9937e-5422-43fa-9405-3b4956cdbef8 bothdriver-completed, butall24000PCM samplesandbothrawI2Schannelsarezero. Independent savedWAV hashmatches capturedPCM. This doesnotverify microphone response or acousticplayback. Evidence `local/hil/homar-c5-deploy-m9q1t87l/microphone-playback/capture-6d8shb40/microphone-assessment.json`; noadditionalhardwareaction. Nextoperatorprobe: microphoneVDD–GND3.3V, thenpower-off solder/signalcontinuity.

Microphone scope handoff: operator has FNIRSI2C53T, twochannels. Nextcheck currentfirmware atTP5WS(GPIO6,8kHz) andTP4SCK(GPIO4,512kHz), groundTP12/13, thenTP6SD. No newagentflash/captureperformed. Read-onlySolhighanalysis foundnoconfirmedfirmwarebug; source/ELFandDMAcallbackverified. IsolatedRX0candidatefirstcompilefailedontypei2s_port_t, correctedtointbutnotrebuilt/flashed. Mainintegrationtree unchanged. Details `local/hil/homar-c5-deploy-m9q1t87l/microphone-analysis/scope-checkpoint.json`.

Microphone scope correction: operator now confirmsSCK512kHz (earlier421kHzreading superseded). Latestcompletedcapture73d88c4a has24000samples/48000bytes allzero inPCM andbothrawslots. Latestcapturee845f81b collected24000device samples butUSBdisconnected duringartifact retrieval; retaininterruption separately. No firmwareclockfix justified. Nextscopeprobe: TP6SD againstTP5WS, afterstartupmute interval; keepUSBconnectedthroughdownload. Noagenthardwareoperation.

Operator scope update: TP6microphoneSDflatnear0V duringcapture, SCKconfirmed512kHz, WSexpect8kHz, VDD3.3V. No newfirmware/hardwareoperationbyagent. RawDMAzerosconsistentwithobserveddataflatline. Rootcauseunconfirmed: obtainclockamplitudeatmoduleanddirectSDpadtrace, thenunpoweredSD–GNDresistanceto distinguishmicnotdrivingfromlineheldlow. Evidence microphone-analysis/scope-data-flat-observation.json; RX0diagnosticcandidate remainsunflashed.

C5 microphone diagnostic candidate: six-pinmodule VDD/GND/SCK/WS/SD/LR, noexposedEN. Userconfirms all three signalcontinuities; SDflatwithvalidSCK/WSlevels. Input-onlyprobe builtandindependentlyreviewed: C5 gpio38pad normalizedinput/output-off/pulls-off beforeunchangedI2S1. Oneof213buildinputs changed, SDK/labdefaultsunchanged, buildc66d06ece5c1ca15002c91ec348d449836d3e73c4dba1dad9f0438c541e942f3. Probeisnotconfirmedfix; positiveonlyimplicatespadconfigurationgroup. Diagnosticclone remainsdirty, no commit/flash/newcaptureperformed, currentfirmwareunchanged. Buildsession48869 complete; Solhighworkerreviewcomplete. Evidence `local/hil/homar-c5-deploy-m9q1t87l/microphone-analysis/input-only-review.json`. Next: renewedboundedhardwareapproval andclean source snapshot beforeoneappupdate/capture.

## December 12 — attended microphone input-only diagnostic, negative result

The operator reported microphone VDD approximately 3.3 V, SCK 512 kHz with a 3.08 V high level, WS 8 kHz with a 3.03 V high level, and visually near-zero low levels. SD remained flat at TP6 and the module pad. Unpowered SD–GND showed OL; SD→GPIO38, SCK→GPIO4 and WS→GPIO6 all had continuity. No calibrated scope traces were retained.

A separately approved 15-minute USB-only diagnostic on `esp-441bf66f99e4` installed one app-only update from isolated local commit `79d5168e4e21043f7a1d4409d26645a4464f0d37`, build `1fd07f09f01319fb486da20bd02e69fa1ec1d03ebfbd44ada601bb735ba21ff8`. Only C5 microphone GPIO38 pad normalization changed; pins, I2S1, clock, format and warmup stayed unchanged. The ESP-IDF v6.0.2 build and independent source review passed. All 213 release inputs match the reviewed candidate. Main integrated source and the other node remain unchanged. Nothing was published.

The initial fresh app-backup read was interrupted before any write. Its log, the original verified factory backups and prior app image remain private. A recovery using short ROM identity/partition checks wrote once with built-in verification and no separate post-write/full-flash readback, as requested. New-build enrollment, idle/unkeyed state and port release were confirmed. Separate physical flash contents were not independently read back.

The single diagnostic capture `d4779d3a-9a3a-4801-8b13-726a38c2af39` completed 24,000 samples / 48,000 bytes but remained all zero, including both raw I2S slots. Independent evidence review confirmed matching identities, artifact hashes, WAV hash and cleanup. The signal assessment remains inconclusive; this is neither a confirmed fix nor proof of a defective microphone. No RF or playback occurred. The authorized scope is consumed and closed; the USB port is released. Backend PID 34647 / session 82170 remains running.

Evidence is in `local/hil/homar-c5-deploy-m9q1t87l/microphone-analysis/input-only-attended/summary.json`, `independent-evidence-review.json` and metadata `SHA256SUMS`. Private audio and backup bytes are excluded from the index. The next discriminating physical test is a known-good microphone/interface comparison or independent module enable/data isolation under new bounded authorization. Software coverage remains 21/23 and 78/81; full physical qualification remains 0/23.


Independent evidence review completed by mic_probe_evidence (Luna medium); no physical qualification credit. The one approved app write and capture are complete; no further physical action is pending in this window.

## RX-controller comparison ready — December 12 local / December 13 UTC

The latest user-run capture on the other physical node, `esp-8cfd49b5b78c`, is `bbc91ebb-c144-40ce-b60a-3aa83b598773`: original build0189…,24,000samples andbothrawslotszero. It is currently the single attached device, USBserial8C:FD:49:B5:B7:8C. The prior99:E4 input-only diagnostic remains installed on that other node and had a negative result. Both failures permit a shared firmware or shared carrier/module cause; neither is proven.

The isolated controller-only C5 probe now builds and passes independent Sol-high source/artifact review. It changes RX1→RX0 only for C5; pins, clocks, slots, PCM conversion, warmup and legacy RX1 stay unchanged. Exactly one of213inputs changed; SDK/labdefaults byte-identical; all six artifact records validated. Candidate build819600b454874a42c81c89efc586a60f8afcd4d124d28be247359297494a8865, sourcebase12abda636473b6ff4d5870b86945e99d8bb29c42 with isolated dirty patch. No newcommit, flash or capture occurred. Buildsession54367 completed; reviewworker mic_zero_firmware_analysis completed. Evidence `local/hil/homar-c5-deploy-m9q1t87l/microphone-analysis/rx0-comparison-ready.json`.

Next: obtain a renewed bounded window for the currently connected B7:8C device, clean local release snapshot, one app update and one private3secondcapture, then cleanup. No RF/playback/fullreadback. The prior one-write/one-capture99:E4 authorization is consumed and closed. Software coverage21/23 and78/81, physical qualification0/23, unchanged.

## December 13 — RX-controller comparison, negative result

The operator approved one USB-only app update and one private three-second capture on `esp-8cfd49b5b78c` (B7:8C). The isolated clean release `4ce636dfa209c0940ee89bb8a9b15c4faf8a61e3`, build `addf1dcedbb47b10637c072b0e8f4e53aee2fb6bdc14a892c3f3f8207c65d5d5`, changes only C5 RX1 to RX0 relative to its original 0189 build. Pins, clocks, slots, format, warmup and legacy RX1 are unchanged. This node does not include the separate input-only patch tested on99:E4. Software build and independent review passed; the clean release preserves all213 reviewed input records. The app-only write used short ROM identity/partition checks and built-in write verification, with existing backups retained and no separate full-flash readback.

Capture `53b94723-2de1-416b-91b3-6cfde4f47d73` completed24,000samples/48,000bytes, but PCM and both raw slots remained all zero. The controller change did not restore microphone data. Independent evidence review confirmed identities, all six release artifact hashes, private WAV hash and cleanup. Signal assessment remains inconclusive; neither firmware nor module failure is proven. A backup-note correction records that inherited interrupted-read wording belongs to the earlier99:E4 packet; this RX0 window did not attempt a fresh app-slot backup. All original records remain preserved.

No RF or playback occurred. The single approved write/capture scope is consumed and closed; USB ownership is released. Backend PID60772/session32894 remains running. The other node99:E4 keeps its input-only diagnostic build. Evidence is `local/hil/homar-c5-deploy-m9q1t87l/microphone-analysis/rx0-attended/summary.json`, `independent-evidence-review.json`, correction and metadata `SHA256SUMS`. Private audio/backup bytes remain outside the index. Main integrated firmware/source and qualification counts are unchanged:21/23 implementations,78/81 families,0/23 physically qualified. Next meaningful physical comparison requires a known-good microphone/interface or a separately bounded reference-driver test.


## Reference-reader preparation dispatched — December13

User requested a separately prepared reference-driver test. The old physical window is consumed and closed; preparation is software-only. Task `mic-reference-reader`, owner `mic-ref-sol`, linked worktree `/private/tmp/c5-mic-reference-ybt2bozy/firmware`, full base `0b4201bb7c1dc5b46649a5c4291876baf628a696`; exact213-input overlay from deployedRX0source4ce636dfa209c0940ee89bb8a9b15c4faf8a61e3. Sharedclaimstate is the existingcli-claims path, firstlease60minutes/checkpoint25minutes. Existingdefault andisolated claim registries were empty beforeassignment; completedreview/evidenceagents have no writerscopes. Worker `/root/mic_zero_firmware_analysis` keeps explicitSolhighfirmwarerole and owns onlyesp32_audio.c plus ignoredlocal/reference-driver-native. Rootownscontracts/profiles/generatedfiles/build/evidencestatus.

Candidate replaces C5 callback-copy acquisition with a bounded SDK `i2s_channel_read()` task, preserving I2S0, allpins/clock/slots/startup/PCM/rawdiagnostics andlegacybehavior. Dedicatedtask mustquiesce before borrowedPCM/DMAresourcesreleased; focused native lifecycle checks and actualC5build/review required beforehardwareproposal. No newcommands, syntheticinputs, hostexecutionlogic, CLIfeatures, maincommit orpublication. Exactscope andphysicalplan: `local/hil/homar-c5-deploy-m9q1t87l/microphone-analysis/reference-reader/plan.md`. Rootbackend PID60772/session32894 remains running; no deviceportsopenedforpreparation. Next: workerpatch/tests, independentreview, targetbuild, then exactboundedreferencewindowrequest.

Reference-reader checkpoint: user raised GPIO38/GPS_RX sharing. Homar pins.h and hardwareREADME require GNSS disconnected becauseGPIO38–41 are reused. Deployed build uses USBSerialJTAG, UART0control disabled; optionalUART0uses43/44 and noGPSUARTinit exists. PhysicalGNSSattachment unknown; an alternatepinlabel alone doesnot reserveGPIO38. Worker held safely with partialtask-reader patch retained andsoftwarebuilds inprogress; native lifecyclechecks and independentreview pending. Claim mic-reference-reader/mic-ref-sol remainsreserved, no referenceimageflashed/captureperformed. Next: confirmmodule/cablephysicalattachment, collectpartialbuild/handoff, then decide whetherreferenceprobe remains useful.
