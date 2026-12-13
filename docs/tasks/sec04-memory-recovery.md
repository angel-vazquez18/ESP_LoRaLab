# SEC-04 matched idle memory recovery study

Status: proposed bounded physical follow-up; no bench approval has been requested or granted.

## Purpose and current evidence

SEC-04 C1 is a local cryptography benchmark. The December 11 managed hardware
acquisition completed its 24-case matrix on both installed V4.2 boards. It
retained first-call, 50 warm-up and 1,000 timed operations for encryption,
valid-tag decryption, invalid-tag rejection and the copy baseline at 16, 64,
160 and 199 bytes, three repetitions per size and node. The raw operation
checks, public known-answer results, CPU/crypto settings, timer metadata, and
per-case cleanup all passed. The run used no RF.

The saved idle snapshots leave internal free heap 976 bytes below the initial
reading on A and 972 bytes below on B. The observed step was 832 bytes after
the first 16-byte case, then another 144 bytes on A and 140 bytes on B after
the first 160-byte case; later repetitions were stable. Minimum/largest free
blocks and PSRAM did not change, the diagnostic reservation returned to zero,
and telemetry drops remained zero. The allocation owner is unknown. Preserve
the original acquisition and its assessment unchanged. See the procedure's
[SEC-04 requirements](../test_procedures.md#sec-04-cryptographic-processing-overhead)
and [timing evidence contract](../timed_series.md).

## Proposed exact approval

A lead may consider one 75-minute USB-only acquisition after reviewing this
request with the authorized operator and bench owner. Reserve the final ten
minutes for closeout. Set a 30-second wall cutoff for each active diagnostic
and each matched idle control window; the prior longest active child was about
27 seconds. A timeout stops the matrix and preserves the partial evidence. This proposal covers two identified devices, one named
operator, the exact installed firmware/build and schemas, zero RF starts, no
reset/reflash/NVS changes, and the 24 active cases below plus 24 matched idle
control windows. It does not authorize a new firmware image, allocator trace,
board probing, power transition, or RF operation. No request has been sent.

Before the window, pin the current private evidence index and its hashes. The
preflight must confirm each original device/build/board manifest, distinct
boot and USB identities, advancing uptime, stable idle, released ports, one
owned backend and the exact `crypto_benchmark` capability. Keep each board on
its existing boot and connection. A changed identity, boot, build, capability,
port owner, or approval window stops the acquisition. Do not capture key bytes;
no ordinary protected session should be open during this local diagnostic. A
short MEM-01 C1 idle-only subset may be considered as a separate first step to
characterize the idle envelope; it cannot replace the 24 matched SEC-04 cases
or establish SEC-04 recovery qualification.

## Predeclared matrix and matched controls

Repeat the exact SEC-04 role/size/repetition order once:

| Cases | Node role | Payload bytes | Repetitions |
| --- | --- | --- | --- |
| 001–012 | A | 16, 64, 160, 199 | 1–3 per size, in size order |
| 013–024 | B | 16, 64, 160, 199 | 1–3 per size, in size order |

For every active case retain the same separate paths and counts: one first call,
50 warm-ups and 1,000 timed iterations for encrypt, valid-tag decrypt,
invalid-tag rejection and copy. Reuse the prior case ID only as a pairing key;
assign fresh diagnostic/run IDs. Keep the case's before and after snapshots
linked to its own ID and node/boot.

Collect an idle baseline on each board as seven `status.get` snapshots 15
seconds apart. Then, in the same 24-case order, collect one matched idle control
window immediately before each active case. The control duration equals the
previous case's recorded host wall duration for that exact role, size and
repetition; its three health observations are at the start, midpoint and end.
A control window must have `state=idle`, null run/operation IDs, zero diagnostic
and artifact reservations, and zero telemetry drops. No diagnostic or radio
operation runs during a control. A prepared per-case schedule with those
original durations is retained in the private handoff folder.

For every active case, record unkeyed idle memory immediately before dispatch,
immediately after terminal cleanup, and at +10, +30 and +60 seconds. The
+60-second status must still be idle with null run/operation IDs and zero
diagnostic/artifact reservations. Keep both nodes' observations and host
monotonic capture times; preserve raw node-local uptime and its boot identity.
After case 024, collect seven final idle snapshots 15 seconds apart. If the
last recovery snapshot is outside the predeclared band, extend the final idle
observation once to five minutes within the approved window; do not repeat or
add benchmark cases.

The active cases, duration-matched idle windows, 24 one-minute recovery waits,
and three-minute baseline series are projected at 42 minutes 44 seconds using
the prior durations. Add up to five minutes for preflight and five minutes for
a single final recovery extension if needed, plus the ten-minute closeout
reserve. The 30-second active/control cutoffs cap this work below 72 minutes.
Stop before the 75-minute authorization expires; no late case may start.

## Measurements and acceptance

Before the first active case, seal each node's idle envelope from its
seven-snapshot baseline for current internal free bytes, largest free block,
and PSRAM free bytes. Use the observed minimum and maximum for each counter
and save the original status replies and envelope digest. Later matched
controls measure drift and confirm case-local baselines. If a control starts
or settles outside the original envelope, keep the later snapshots and
record that excursion. A prior active case can shift later controls, so
those controls cannot widen the original envelope.

Record `minimum_free_bytes` as the boot's cumulative low-water mark. It is
separate from current free memory and isn't expected to recover. Also record
diagnostic buffer bytes, artifact reservations, allocation failures,
telemetry drops, node state, and run/operation IDs at every observation.

The recovery criterion is met only when each case's +60-second current free
heap and largest block are within that node's predeclared idle envelope, all
resource reservations are zero, and there are no allocation failures or new
telemetry drops. The final idle series must remain in the same envelope. Keep
the matched-control changes beside each active change; stable controls do not
explain an active residual. Do not infer an allocator, crypto provider, or host
cause from a stable residual. If the band is not met, retain the full raw record
as inconclusive for recovery and leave SEC-04 qualification open.

The repeated timings are valid only if all 24 role/size/repetition rows and all
four operation paths retain one/50/1,000 checked samples, the public vector
checks pass, invalid tags are rejected, timestamps are ordered, and no samples
are lost. Report execution, measurement assessment and physical qualification
separately. The benchmark remains exploratory; no performance threshold is
introduced by this memory study.

## Stop and closeout

Stop the exact acquisition on any changed boot/identity/build, port or ownership
loss, unkeyed-idle failure, unexpected operation/RF activity, missing status
sample, corrupt timing page, drop or deadline. Preserve the initiating error
separately from cleanup errors. Do not retry an affected case under the old
approval. Close every diagnostic, verify both nodes idle and unkeyed with
zero diagnostic/artifact reservations, confirm zero new drops, close the host
backend and release both USB endpoints before returning the bench. Retain the
raw observations and a manifest in private storage; keep keys and private
runtime payloads out of tracked files.
