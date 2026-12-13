# Procedure release readiness

Engineering audit, December 9, 2026. All 23 qualification issues remain open.
The matrix compiler supplies 21 procedures. TIME-02 and VOICE-04 have saved
evidence entry points and still need live orchestration. The private
`local/sync-20261209/execution-readiness/procedure-readiness.json` records the exact source,
all CDR and issue mappings, default variant drivers, fixture references,
physical evidence gaps and pending operator queue. Follow the
[procedure book](../test_procedures.md#test-procedure-index) and
[implementation checklist](../experiment_implementation_checklist.md) for
acceptance.

The `procedure-release-audit` claim began from clean detached
`0b4201bb7c1dc5b46649a5c4291876baf628a696`. The runner source and saved logs
were read from the lead's integration checkout at the same commit with
additional uncommitted edits. The private audit pins the consulted file hashes
and lead diff separately. The lead's earlier 1,305-case combined verification
applies to the checkpoint recorded there. This audit used deterministic
offline compiler checks and saved evidence.

## Implementation and verification priorities

1. **Verify the V4.2 lab bundle offline.** The historically deployed
   `v42-audio` image disables fault injection. The prior `v43-lab` image
   targets a different board and front end. The `v42-lab` image built from the
   clean synchronized source under ESP-IDF v6.0.2 and passed offline manifest
   verification. Check its exact reported capabilities before scheduling a
   matching lab pair. Physical installation
   and restore need separately approved manifests and backups. This gates
   SEC-01 C3 wrong key, SEC-02/03, affected PKT-02/03 variants and MODEL-01
   C3 controlled retry.
2. **Keep #96 and #101 independently testable.** PKT-03 C3 currently emits
   `suppressed_ack_stop_wait_1` and `suppressed_ack_stop_wait_2`. The native
   fixture can distinguish defensive ACK validation from the missing
   operator-facing invalid-tag and wrong-reference variants. Require the
   attributed rejection, bounded exact retry, accepted ACK and unique
   receiver delivery. SEC-03 C2 is explicitly `fault_window_unavailable`.
   Numbered per-message prepare clears the existing fault owner. The held
   replay requires a reviewed session-bound lifecycle through at least 132
   originals with exact retained bytes, measured advancement, expected
   rejection and a fresh valid message in the same session. The separate
   C1 before/after controls use fresh sessions.
3. **Give IF-02 timeout and stop their own evidence.** The generated groups
   cover the 64-byte baseline, 1/159/160-byte boundaries and peer mismatch. The
   selectable receive-timeout group preserves the empty receiver result and
   two-node idle cleanup before starting a fresh verified recovery. Standalone
   Stop retains the sender's stop reply and both nodes' terminal observations.
   #39/#61 need physical timeout, stop, fresh recovery and full repetitions. Keep IF-01
   transport coverage explicit. The planner can report a `full_plan` for
   native USB alone. Separate UART qualification needs live transport and
   case evidence.
4. **Separate portable capture, live timing and voice study.** #49's portable
   capture can proceed while Homar's #46 pin review is pending. #103 needs a
   live indexed drain, mapping install, RF phase association and missing/extra
   pulse, expiry, changed-boot and cleanup handling. #134 needs real paired
   input/marker traces with skew and uncertainty under load. For #106, complete
   the microphone case ledger around the saved coded listening review and
   verified stages. The saved reference review covers three clips, three
   repetitions and two directions. Associate calibrated one-way values
   only when both endpoints fall within a valid mapping.
5. **Resolve duration and repeat criteria before scheduling.** MODEL-01 C2
   currently generates one repetition per directed isolated-frame profile,
   with ten frames per condition. Confirm whether the procedure's three
   repeats also apply to C2 or only to C3 message cases before closing #137.
   OPS-01 C6 emits idle and loaded 60-minute rows in each direction. Confirm
   how the four-hour default applies to the manual's two-direction minimum.
   OPS-01 C7 requires 100 physical cases in bounded linked batches under
   manual revision 2.1.

## Physical execution queue

Each row needs specific approval and current preflight. A named operator
holds the single bench and backend for each window. Homar reviews hardware,
profile, instrument and recovery configuration. Angel owns host settings,
traceability and private exports. Offline preparation can continue.

| Queue item | Applicable profile, prerequisites and equipment | Scope and planning duration |
| --- | --- | --- |
| Initial bounded preflight and delivery smoke | Exact historical V4.2 GC1109 audio profile, named operator and participants, released ports and fresh USB/build checks, 915 MHz antennas and physical receiver speakers | Proposed up to 90 minutes including the final 10-minute cleanup reserve. Two protected DATA and two live clip cases have their own bounded RF budget. Smoke records remain separate from qualification. |
| USB/UART and local qualification | Approved matching image and exact advertised transport/capabilities. One node per local case. Approve serial fault actions, quiet/audio fixture and instrument use separately. | IF-01 required transports/roles first for formal RF. SEC-04 and local MEM-01/VOICE-01 can share a stable single-node setup. Retain ten IF-01 cycles per required role/transport, 30-second idle and other repetitions. |
| Ordinary RF data and local audio follow-through | Identified matching V4.2 release pair, fresh IF-01, fixed antennas/setup, peer readbacks and stable receive conditions | IF-02 then SEC-01 positive comparison, PKT-01, TIME-01 and RF/audio MEM-01 as dependencies clear. Count 100 messages per prescribed positive condition, both directions and three repeats to calculate airtime and wall bounds. SEC-01 also needs its lab negatives. |
| Lab-only fault cohorts | Reviewed matching lab manifest with restore, backup and target bounds. Complete prerequisite positive cases first. | SEC-01 wrong-key then SEC-02/03 and PKT-02/03 as their runners become ready. Budget deployment/restore and separate bounded RF subcohorts, with legitimate before/after cases. MODEL-01 controlled retry also requires approved timing. |
| Audio series | Matching V4.2 audio/release capabilities, qualified local audio, protected data and reassembly, fixed level/references, consented participants | VOICE-02 comparisons, VOICE-03 feasibility and VOICE-04 listening/timing. VOICE-03 has 18 cases with a 60-second source and up to 30 seconds drain each, 27 minutes of producer/drain bounds before setup and cleanup. |
| Instrumented timing and model | #46 pin review, approved 3.3 V common pulse/ground, independent instrument timebase, physical #134 skew proof under representative load | TIME-02 and MODEL-01 matched conditions. #134 also depends on #132 integrated physical controls/recovery. Trace both inputs and markers, then budget measured RF profiles and invalid/reacquisition cases. |
| Controlled RF sweeps | Qualified IF-02, applicable SEC-01 and MODEL-01, stable unsaturated setup and supported settings/readbacks | RF-01 through RF-04 default plans total 12,000 factor DATA messages, 4,800 before/after controls and 12,000 companion ECHO requests on RF-02/03/04. The current model estimates 122.9 minutes of protected factor DATA airtime and 138.9 minutes including DATA controls. Budget ECHO requests and replies, pacing, drains and cleanup from short measured cohorts. |
| Campaign and operations | Matching release capabilities, separately approved USB/reset/restart actions and fresh control checks | Complete IF-03 before the OPS-01 C7 physical campaign. Separate C1–C5 intervention windows. C6 default uses four hours before prep/cleanup. C7 retains 100 cases in linked batches of at most 64 cases and 30 minutes. |

## 77–78 dB directional gap

Eight antenna-comparison and four logical-role-swap archives are clear DATA
observations. The weaker direction stayed tied to the original physical A to
B after swapping antennas and logical roles. The role-swap receivers reported
−108/−107 dBm one way and −30 dBm the other. This leaves the cause unresolved.
Before a new diagnostic, reconcile the archives by persistent device and boot,
applied settings, placement, signal, SNR, attempts, telemetry and exact delivery.
[Radio driver evidence](../radio_driver.md)

If it blocks required delivery or invalidates a measurement, get a separate
operator window for a characterized reference/attenuation setup. Homar confirms
the compatible RF paths and attenuation/instrument range. Hold placement and
approved settings fixed and change one controlled variable per cohort. Save
the RF path/attenuation, instrument and calibration identity, saturation checks,
exact frame controls, return-to-baseline and cleanup. Preserve unsupported
comparisons as blocked. See the [bounded investigation worksheet](rf-directional-diagnosis.md).

## Handoff checks

Offline compiler calls checked 21 planner entries and their default
group/driver/variant inventories. Source inspection verified the other two
saved-evidence routes. The JSON checks covered exact procedure/checklist order,
all 23 open qualification issues, the 24 #108 dependencies, existing fixture
and evidence pointers, blocker variants, queue prerequisites, expected
RF/voice/OPS counts and source provenance. The overall issue ledger and
live bench gate remain lead-owned. Use the pinned runner files before updating
a case after an implementation or physical check.
