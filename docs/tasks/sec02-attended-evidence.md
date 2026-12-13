# SEC-02 attended evidence and readiness

Baseline: `0b4201bb7c1dc5b46649a5c4291876baf628a696`. Use this note for
attended evidence handling and authorization boundaries. The authoritative test remains [SEC-02 in the procedure book](../test_procedures.md#sec-02-altered-protected-packet-rejection).

## Current disposition

The [current validation guide](../physical_validation/sec_02.md) covers live C1/C2 selection, bench prerequisites and saved evidence review. Both families are implemented; physical qualification is pending.

## Historical saved-review handoff

The execution-readiness ledger marks SEC-02 implementation, both case families,
and dashboard workflow incomplete. The procedure requires C1 ciphertext and C2
tag rejection evidence, with valid positive controls before and after each
condition, both directions and three repetitions. An observed CRC-valid frame
and an authentication-stage rejection are required; a CRC failure or absence
of a receiver event is inconclusive. The procedure is not satisfied by native
fixtures, public vectors, an ordinary successful protected transfer, or a
completed run lacking its required observations.

December 13 update: live C1/C2 execution is restored through the shared
procedure matrix and lab-fault firmware hooks (see `physical_validation/sec_02.md`).
The text below describes the earlier saved-evidence-only period and the attended
review, which remains available for retained records.

The saved-case assessor and dashboard view review an already retained case and
three linked radio archives. The
existing lab-fault documentation describes low-level firmware hooks; their
presence does not make live fault execution an approved operator workflow or
physical qualification. Do not start, arm, configure, or reproduce a mutation
or injection for this task. Physical access and any new capture belong only to
the separately authorized HIL transaction.

An ordinary protected known-data transfer is a supported positive control when
the current HIL authorization expressly includes it and its live preflight
passes. Retain its exact run/session IDs, source hash and recovered-byte hash,
device and boot identities, requested/applied configuration, timestamp domains,
errors, cleanup, and original export hashes. A positive control demonstrates
only that transfer under its recorded conditions; it does not demonstrate
altered-frame rejection.

## Custody and review of existing records

Review only records acquired under an authorization that covered those
observations. Keep each original procedure ZIP and child radio export in its
existing private location. Record the whole-file SHA-256 before review, keep
source bytes unchanged, and make any working copy separately with its own hash.
Do not extract-and-repack, repair, relabel, or combine exports. No keys,
provisioning inputs, private runtime database, flash backup, or unredacted
secret-bearing trace belongs in tracked documentation or a review export.

The saved-record review uses the candidate's dashboard case view and the
selected case's original evidence ZIP. It binds the case to exact
before/fault/after child run IDs and original radio ZIPs; verifies ZIP/member
hashes and linked wire bytes; and reports source/recovery content, both control
outcomes, receiver observation, and the receiver decision. It requires the
matching execution schema to interpret original wire data. Unsupported schemas
leave source bytes intact but cannot be assessed. Preserve missing evidence as
unavailable. The current path reviews records already retained by the backend;
it does not import arbitrary external ZIPs into the run ledger. Keep any
authorized source archives at their private original locations and use the
dashboard only when they are associated with the saved case through a supported
workflow. A review cannot create acquisition evidence or upgrade an imported
record's provenance. Do not use browser fixtures or sample JSON as acquired
records.

Assess each assertion as pass, fail, inconclusive, or not assessed, with the
exact source record and reason. A validly observed altered delivery is a
failure. Missing target arrival, missing authentication decision, missing
controls, unverified bytes, or incomplete telemetry makes the dependent claim
inconclusive. Keep execution outcome, assessment, and physical qualification
as separate fields. Only the authorized HIL evidence can support physical
qualification.

## Evidence audit at this baseline

This review covers the established readiness ledger and the SEC-02 staged
evidence artifacts. The
December 11 procedure ledger records SEC-02 C1/C2 as software-incomplete and
not physically qualified. The staged offline-assessor receipt reports 15
focused tests against inert evidence documents and zero production archives
assessed; its handoff says three original exports for an acquired case were
unavailable. The dashboard receipt records a passing build and browser exercise
with embedded mock GET results, and explicitly says hardware qualification is
false. The exact restored candidate adds the passive SEC-02 saved-case endpoint
and dashboard component, as recorded in the software-closure integration
status. These software checks establish fixture behavior only. No production
SEC-02 run IDs, device/boot identities, applied settings, physical receiver
events, errors/timestamps, original export hashes, or positive-control evidence
were present in the inspected SEC-02 receipts.

The latest readiness summary leaves full physical qualification open for all
23 procedures. It lists eight software-incomplete procedures and their
remaining dependencies:

| Procedure | Remaining software or observation dependency |
| --- | --- |
| SEC-02 | Complete C1/C2 authored coverage and matched recovery exports; physical receiver-stage evidence and controls remain required. |
| SEC-03 | Acquire live immediate and long-window replay evidence; dashboard review of a saved long-window record exists, but is not acquisition. |
| PKT-02 | Complete duplicate and reordered fragment cases; intact and receiver-loss cases have software evidence. |
| PKT-03 | Complete invalid or wrong-reference ACK case; valid ACK suppression and loss policies have software evidence. |
| TIME-02 | Complete C2–C5 and obtain trusted board preparation, peer readiness, reviewed pins and instrumented calibration with measured bounds. |
| VOICE-03 | Obtain an independent consumer-demand observation and calibrated sustained-delivery timing. Synthetic calibration does not qualify the window. |
| VOICE-04 | Bind physical acquisition to valid calibrated capture/playback timing and retain authorized operator listening observations. |
| MODEL-01 | Verify a predeclared independent prediction for the same host scope and record capture uncertainty. |

The four security and transport procedures in this table have seven open
case families. Keep their software and saved-evidence gaps explicit when
planning physical qualification.

## Sources and limits

Audited sources were the repository procedure and contract references named
above; `local/sync-20261209/execution-readiness/procedure-closure-20261211/`
`procedure-progress.json`, `progress-coverage.json`, `followup-readiness.md`,
`release-readiness.md`, bounded `software-sec02-saved-rejection/` and
`software-sec02-saved-dashboard/` handoffs/receipts/SHA256SUMS, and
`software-closure-integration/STATUS.md` plus
`source/source-reconstruction.json`. The reconstruction record identifies the
restored candidate as 1,607 paths at the pinned base. These private ledgers
remain the evidence locations; this document does not copy their runtime
artifacts. The dashboard browser record uses mock GET data. No device was
accessed, no test was run, and no physical qualification is claimed here.
