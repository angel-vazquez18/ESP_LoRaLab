# Coordinated sprint baseline and execution order

## Working testbed delivery priority

Prioritize protected bidirectional known-data exchange and an end-to-end
microphone, Codec 2, protected RF, and receiving speaker demonstration on
the existing V4.2 bench. Reuse the dashboard and shared host runner. Record
the operating settings, recovered bytes or audio artifacts, and cleanup.

The directional RSSI gap stayed with the physical A-to-B path after the
antenna and role swaps. Carry the observed gap into the run records. Further
isolation is a follow-up unless the link blocks a required workflow or
prevents a required experiment from producing usable evidence. Required
procedure qualification and measured limitations remain visible below.

## Hardware identification update

The operator confirmed both boards are V4.2 after synchronization. The
verified `v42-audio` GC1109 build was installed on both nodes. The original
mic WS stays on GPIO5. Both nodes passed USB health checks and four bidirectional
known-data runs. The [V4.2 RF evidence](../radio_driver.md#december-9-v42-deployment-and-bidirectional-checks)
shows a 75–77 dB directional gap in the initial deployment smoke.
The earlier V4.3 builds and USB observations retain their provenance.

## Synchronization

December 9, 2026. The development branch is
`dev/coordinated-implementation` in `~/Documents/ESP_LoRaLab-milestones`.
Its local checkpoint at `17da7b1c466bf25af296e6e51e76e595ffeffae1` preserves the
native agent, HIL, and pilot changes. The local reference
`checkpoint/architecture-pilot-20261209` preserves that checkpoint.
The lead fetched `origin` and rebased the local development branch onto
`584d84dfdca97dc4370d397e87e19078cb7cde5a`. That remote main was already an
ancestor of the integration branch, so the rebase replayed no commits.
PR #274 and its published head `47776604ec5f6342b338b145c9541de59a75f451`
provide the two additional SPI and evidence commits. Preserve that separate PR
history. The primary audio-qualification checkout retains its independent work.

The role config, HIL build, and task workflow pilot worktrees were reconciled
against the checkpoint. Each modified or new pilot file exists in the
integration checkout either byte-for-byte or with the later reviewed changes.
Keep the temporary worktrees as inactive records of the pilot. New workers
derive from the verified development tip, with the exact SHA recorded in
their handoffs. The lead records the exact tested tip, test log and build
provenance in the ignored local verification directory `local/sync-20261209/`.

## Homar's integrated contributions

| Upstream work | Effect on the sprint |
| --- | --- |
| PR #272, `584d84d` | The merged profile, SX1262 startup checks and dashboard readiness already expose the V4.3 radio state and preserve speaker playback workload. The later full-frame DMA fix is present through PR #274. Skip duplicate bring-up implementation. Keep PCB identification, full IF-02, finite TX/recovery and sweep qualification open. |
| PR #271, `a8f84fe`, and cancellation fix `8531d09` | Protected numbered messages and the PKT-02 single-session matrix are already integrated with retry, recovery and cancellation fixtures. Global Stop cancels the owning procedure before its nested trial. Use the shared runner. Verify actual damaged/replayed packets, repeated cases, cleanup and stop behavior on the approved lab profile. |
| PRs #198, #204, #207 and #212 | The KiCad carrier and C5, R4 and R7 development history are present. R7 is the active enclosure. Avoid redoing enclosure design or treating archived revisions as release candidates. Keep PCB/connector fit and fabrication inspection separate from the current two-node USB bench. |
| PRs #177, #184, #185, #190 and #191 | The local audio and isolated LoRa voice snapshots, comparison visuals and diagnostic notes can support methods and provenance. Keep the branch’s ESP-IDF and host procedure evidence distinct from those historical experiments. |
| PR #273, `e71768a` | Homar's open report PR already contains the LaTeX draft and R7/C5 figures. Coordinate evidence additions with the draft owner. Reserve work for checking claims and collecting synchronized-release evidence. |

No newer merged commits arrived after the approved SPI base at the initial
fetch. Keep PR #273 separate pending normal review. The software and wiring
requirements remain those in the project brief, contract and procedure book.

## Requirements traceability

The procedure book and [qualification checklist](../experiment_implementation_checklist.md)
remain authoritative for exact cases, repetitions and acceptance. This table
only routes remaining implementation or evidence work.

| Procedure | Existing capability and evidence | Work remaining |
| --- | --- | --- |
| IF-01 | Shared USB and UART protocol cases. Attended USB health run passed after enrollment. | Understand unexpected USB resets, confirm same-board role reversal for #13, and collect full framing, ownership, recovery and transport evidence on the reviewed image. |
| IF-02 and IF-03 | Bounded verified DATA runner, campaigns, restart persistence and paired source/recovered evidence. Four full-frame baseline checks passed. | Complete the 1/64/159/160-byte controls and repeats. Qualify host restart, refresh, selected reruns and linked campaign execution. |
| RF-01 through RF-04 | Applied setting readback, finite RF runners and sweep comparisons. Prior CR quick run has twelve protected transfers. | Complete paired SF, BW, CR and power matrices under a verified configuration and retain losses, baselines and recovery records. |
| SEC-01 through SEC-04 | AES-128-GCM source/session controls, native vectors and physical protected smoke evidence. Existing fault and timing machinery. | Complete matched profiles, alteration/replay and expected rejection, key-mismatch/recovery and per-node crypto timing cases. Check exact replay runner gaps in #101 rather than recreating the window. |
| PKT-01 through PKT-03 | Finite fragment/reassembly, shared protected numbered cases and bounded ACK/recovery paths. | Reuse #92–#95 for lab-profile matrix validation. Finish remaining #96 integration/evidence gaps and qualify both directions, duplicate recovery and exhausted retries. |
| TIME-01 and TIME-02 | Echo RTT and saved/rolling clock fits are implemented. | Measure physical RTT. Implement and verify the live shared-pulse generator/capture and then validate #49, #84 and #103 with instrument traces. |
| MEM-01 | Sampled stage/buffer observations and bounded recovery runner. | Collect the full per-node measurements and repeat all applicable audio, RF and failure cases. |
| VOICE-01 through VOICE-04 | Local PCM/Codec 2, staged protected clip handling and sustained-source machinery have software coverage. The standard V4.2 profile enables mic WS on GPIO5. | Deploy the matching profile within an approved policy, verify local capture and listening, then measure protected voice, sustained feasibility, delay and intelligibility. Do not substitute reference playback for working live capture. |
| MODEL-01 and OPS-01 | Numerical budget comparisons plus physical lifecycle and operations runners. | Verify measured airtime against the model. Collect disconnect, reset, host restart, fault and telemetry-gap evidence, two 60-minute physical observations and the separate 100-case fixture campaign. |

The pre-audit GitHub snapshot had 34 completed and 115 open issues. The
December 9 reconciliation verified 106 completed and 43 open across the eight
milestones. It closed 72 implementation-only issues. GitHub review, merge,
physical validation and full qualification remain distinct in the audit.
All 23 procedure qualification issues remain open. The USB pilot used two
distinct boards in their assigned roles. The later RF run reversed roles,
and #13 still requires the USB ownership and health checks in both roles
after #10. Milestone acceptance remains subject to its actual evidence.

The reconciled implementation gaps are #49, #96, #101, #103 and #106.
The release evidence package remains open under #108 and coordinates with
Homar's PR #273. See the private `local/sync-20261209/execution-readiness/`
handoff for the per-issue and per-procedure ledgers, worker assignments,
bench budgets, authorization gates and launch prompt. Use the
[CLI handoff](coordinated-cli-handoff.md) to start or recover the lead from
the synchronized checkout.

## Firmware compatibility and physical gate

The firmware, board manifest and contract trees match the previously deployed
`30717ed` source. The last attended run recognized matching device IDs,
board-manifest SHA `1da5acc7fab4a506a8957507fd9dd32f83fc7fc1ff3c203d20402f0ff633878a`
and generated control digest
`ea836540f956cd4c6748453aaa0dd94d76b6d151166c53a42c570842db5a5cbd`.
The V4.3 playback and lab build bundles are new software artifacts with their
own build identities; the USB pilot did not validate a deployment of either
bundle. Preserve the known-good image and attended evidence. The expiring
USB-only pilot policy ended after cleanup. New USB, RF, flash, reset, and
instrumented operations need the corresponding operator-approved policy.
A new physical smoke run is reserved for an authorized change of the deployed
firmware, profile, hardware setup or behavior under test.

The enrollment reboot is a prerequisite for any workflow that requires boot
continuity. The boards reported ESP-IDF USB reset at enrollment and held stable
for the subsequent health cycles. See the [USB pilot evidence](multi-agent-pilot.md#attended-usb-pilot).

## Initial assignments and schedule

| Workstream | Initial owner | First scope and dependency |
| --- | --- | --- |
| USB ownership and HIL | Host/HIL, with Homar for bench observations | Investigate boot preservation in the existing serial opener and control lifecycle. Preserve raw evidence and use isolated software fixtures. Attach physical troubleshooting only under a renewed approved policy. |
| Protected link | Host with firmware review | Complete the #96 invalid ACK and #101 same-session replay runner cases. Prepare the protected data and microphone-to-receiver speaker validation on the installed V4.2 profile. |
| Live timing | Timing and Homar | Define the shared-pulse generator/capture and measurement uncertainty against #49/#84/#103. Reserve separate task scope until GPIO/profile ownership is settled with firmware. |
| Release evidence and report | Evidence, Angel and Homar | Reconcile existing physical exports and requirements. Coordinate with Homar's PR #273 for report sections. Record prototype CAD and early trial provenance separately. |

Start with an attended health check after enrollment, then run the protected
data and voice workflows. The V4.2 local captures, Codec 2 round trips and
speaker checks provide the starting audio evidence. Boot preservation remains
an acceptance item for workflows that require it. Timing setup, remaining
procedure runs, report drafting and demo preparation can proceed in parallel
within the applicable approvals.
December 13 is a planning target. Bench authorization, wiring and available
instruments, the two-hour physical observations and remaining repetitions
determine whether the target is feasible. The course submission and demo
deadlines still need confirmation. See [operating instructions](../multi_agent_operations.md).
