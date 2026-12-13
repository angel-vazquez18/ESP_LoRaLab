# Task: Isolate the weak physical A-to-B RF path

Status: the fixed-pair block is complete; the independent instrument block below is proposed and separately awaits operator/bench approval.

## Ownership and purpose

Engineering follow-up for #39 and #61. The sprint lead owns the approval and
evidence decision. Homar verifies the board revisions, RF reference planes and
instrument limits. One named operator owns the approved backend, ports and
instruments. The worksheet was prepared under `rf-directional-diagnosis` from
`0b4201bb7c1dc5b46649a5c4291876baf628a696`.

Use this worksheet if the weak direction blocks the protected data or live voice
delivery, or if it makes a required measurement invalid. Keep the diagnosis
outside the separately approved delivery smoke. Follow the bench prerequisites,
RF stop rules and evidence fields in the [procedure book](../test_procedures.md)
and the [managed bench runbook](../multi_agent_operations.md#managed-physical-bench).

## Retained observations

Physical A is `esp-a4cb8fa21878` and physical B is `esp-f85b1ba27744`.
These labels follow device identity even when the dashboard roles are exchanged.
The retained V4.2 GC1109 runs used the same configured +2 dBm SX1262 setting
at 915 MHz, SF7, 125 kHz and CR 4/5. Each row has two 64-byte frames per
physical direction. All 12 frames arrived on their first attempt with exact
recovered bytes and confirmed idle cleanup.

| Setup | A/B boot counters | Physical A → B RSSI and SNR | Physical B → A RSSI and SNR |
| --- | --- | --- | --- |
| Original detachable antenna assignment | 53/127 | −112 dBm, −1.25 to −0.5 dB | −28 dBm, 12.75 to 13 dB |
| Detachable antennas exchanged | 55/129 | −114 dBm, −8.75 to −8 dB | −45 dBm, 12.75 dB |
| Host role labels exchanged | 57/131 | −108 to −107 dBm, 4.75 dB | −30 dBm, 12 to 12.75 dB |

The 77–78 dB gap in the last cohort remained on physical A → B, labeled
B_TO_A in those runs. The measurements leave A transmit, B receive or RSSI
reporting, and fixed RF paths or setup open. The cohorts span different setups
and boot intervals. The configured SX1262 power is upstream of the V4.2 front
end. Conducted transmitter power and receiver sensitivity require independent
measurements. [Saved antenna and role comparisons](../radio_driver.md#december-9-detachable-antenna-comparison).

The December 11 protected controls recovered exact 64-byte payloads on the
first attempt. The original receiver events and the host export agree at
−102 dBm and 8.75 dB SNR for physical A → B, and −17 dBm and 13 dB SNR
for physical B → A. Both boards reported the same V4.2 build and applied
modem settings. The 85 dB difference is one protected observation in each
direction. Keep it separate from the earlier clear-link cohorts.

The managed fixed-pair follow-up repeated the protected profile in crossover
order A→B, B→A, B→A, A→B. Both A→B observations were −105 dBm at 7.25 dB
SNR. Both B→A observations were −19 dBm at 12.5 and 12.75 dB SNR. Each
payload matched exactly on the first attempt. The two paired differences
were both 86 dB. The fixed-pair block is complete. Isolating a cause now
requires one of the independently calibrated instrument blocks below.

## Distinguishing causes

| Candidate | Evidence to retain | Decision |
| --- | --- | --- |
| Host attribution or units | Join each exported value to the original receiver event by event sequence, device, boot, role, and run. Compare the raw event with the displayed value. | The protected archives already agree at this boundary. To test the remaining readout path, compare each receiver against an independent, calibrated matched input. |
| Configuration or setup | Record applied modem readbacks and the same fixed pose, antenna, feedline, supply, time block, and environmental conditions. Counterbalance the first sender across the two baseline pairs. | Differences that move with a balanced setup change or an applied-setting change belong to that condition. Keep those cohorts separate. |
| Firmware or front-end control | Retain the installed build, board-variant/profile digest, TX/RX control state, and independent connector power or matched-input measurements. The driver converts the unsigned SX1262 packet RSSI byte at half-dB resolution. The old exports contain the converted event, with no SPI-level sample. | A shared firmware build helps rule out an accidental build mismatch. A firmware or board-control explanation needs a separately authorized instrumented comparison at the same reference plane and radio settings. |
| Hardware RF path | Use the characterized reference and conducted comparisons below. Check measured input, output, linear range, path loss, and connector/termination state independently of reported RSSI. | Low A connector output supports an A TX-path issue. Degraded B delivery at matched input supports a B RX-path issue. Normal B delivery with a reproducible RSSI offset supports a readout issue; sensitivity remains a separate measurement. |

If the reference comparison is available, it provides both TX and RX
contrasts in one topology. Use the direct TX option when the reference
receiver path cannot be characterized. A future window still needs its
own operator, exact approvals, instrument limits, and restoration plan.

The lead's [procedure readiness worksheet](procedure-readiness.md) identifies
the escalation point. The private historical metrics package under
`local/release-engineering/performance/` indexes all 16 saved clear-link
observations by phase, direction and the original archive hashes. Keep that
package and the original run bundles in their private locations.

## Proposed next block: independent calibrated isolation

The most recent fixed-pair crossover already reproduced an 86 dB mean RSSI
gap: A→B was −105 dBm on both receives; B→A was −19 dBm on both receives.
The payloads arrived intact on their first attempts. The independent archive
readback verified original receiver events against the exports. These are
reported packet observations, not a cause. Do not repeat the fixed-pair block
unless the operator requires a fresh pre-instrument baseline; that would be a
separate approval.

This is a draft scope for lead review, not an authorization. It separates
transmit output from receive/RSSI reporting with one Homar-reviewed,
board-compatible calibrated RF test fixture and one common reference radio.
Use the same attenuator/cable path and a defined board RF reference plane for
both devices. If a safe, characterized connection to the printed board revision
cannot be established, stop before attaching a fixture; leave the cause open.
No board probing, power transition, firmware change or radio-front-end control
is included.

| Phase | Exact order and work | Maximum starts |
| --- | --- | ---: |
| Independent TX contrast | With the same calibrated reference receiver and validated path, record one original from A, one from B, one from B, then one from A. Measure signal level independently at the declared reference plane and retain the receiver's raw observation. | 4 |
| Matched RX/RSSI contrast | Use the common reference transmitter at one predeclared input level inside the verified common operating range. Record one frame at A, one at B, one at B, then one at A. Measure and retain the actual level at each board reference plane, receiver RSSI/SNR, CRC outcome and run identity. | 4 |
| Restoration control | Restore the original antennas, placement, applied profile and protected-data path. Send one original A→B and one B→A 64-byte protected control. | 2 |

This ten-start block uses the installed approved build and the standard RF
profile: 915 MHz, SF7, 125 kHz, CR 4/5, requested +2 dBm, eight-symbol
preamble, explicit header, CRC on, normal IQ, sync word 0x1424, automatic LDRO
with off expected, ACK disabled and zero retries. The eight instrument trials
use identical deterministic 64-byte unprotected known-data frames so no
ordinary session key is shared with a reference instrument. Treat those as
instrument-only signal controls; do not compare their RSSI numerically with
the earlier protected-frame measurements. The two restoration controls use
fresh ordinary protected sessions and the original protected profile. Record
requested and applied settings for each node and every instrument trial.

Predeclare the calibration IDs/dates, frequency range, reference plane,
path insertion loss, directional isolation, usable floor, linear range,
maximum credible input and the expanded comparison uncertainty. Homar must
confirm the board-compatible fixture, connector/termination and attenuation
ratings before approval. The reference comparison is informative only when
both matched-input observations are inside the characterized receiver range,
not overloaded and above the verified floor. Use a single approved level; this
is not a receiver-sensitivity sweep. If the instrument cannot provide a
validated, matched input or common transmitter path, classify the block
inconclusive rather than substituting a setup.

## Predeclared acceptance and decisions

For each ABBA pair, retain exact frames, source/recovered hashes, node and boot
identity, applied settings, receiver event, independently measured level,
chronological timestamps, error/drop counters and calibration/path records.
A paired contrast is resolved only if both repeat differences have the same
sign and each exceeds the predeclared expanded allowance for instrument
uncertainty, path mismatch and measured drift. Missing frames have no RSSI or
SNR sample. A CRC failure, overload, out-of-range level, uncertain path loss or
unmatched applied setting leaves the affected contrast inconclusive.

- A repeatable A-versus-B transmit-level difference at the common reference
  receiver supports a transmitter-side difference only at that declared plane.
  It does not by itself attribute radiated antenna gain or receiver sensitivity.
- Matched instrument levels with a repeatable difference in node-reported RSSI
  support a receiver/readout-side difference. Valid CRC/content is required for
  packet RSSI attribution; retain absent values as absent.
- Similar measured TX output and matched-input RSSI within the uncertainty
  allowance means these tests did not isolate the original 86 dB pair gap. It
  leaves the installed antenna/feedline/path and other setup conditions open;
  do not invent a causal diagnosis or extend this scope to a new factor.
- Both restoration controls must recover their exact protected payloads and
  end with both nodes idle, sessions closed and the approved fixture restored.
  Failed restoration or changed baseline invalidates cross-setup comparisons.

## Prerequisites, budgets and stop rules

Before the operator requests approval, record the named operator/reviewer,
window, private evidence directory, exact two device identities and approved
builds, fresh IF-01 readiness, current boot IDs, exclusive backend/port
ownership, antennas, placement, power and applied RF settings. Homar reviews
the printed V4.2 revision, the safe fixture and both reference planes. The
instrument owner supplies current calibration and uncertainty records. The
operator and lead approve the ten starts, zero retries, per-start limit and
restoration before any RF transmission. No approval has been requested or
sent by this worksheet.

Use at most ten 10-second RF deadlines (100 seconds total reserved RF budget)
and at most 60 attended minutes, with the last ten reserved for stop,
restoration, artifact hashing and release. For the declared SF7/BW125/CR 4/5, explicit-header, CRC-on, eight-preamble
profile with LDRO off, the 104-byte signal-control frame models to 179.456 ms;
the protected 120-byte restoration frame models to 199.936 ms. Preserve these
inputs and the model version. Keep each case wall deadline and cleanup allowance
within the approved transaction. Any additional start,
level, repeated baseline, retry or stimulus requires a new approval.

Stop on changed identity/boot/build, loss of USB/backend ownership, changed
readback, unexpected RF output, instrument overload, a level outside the
verified range, lost evidence needed for the comparison or any deadline. Stop
both sides, retain the initiating and cleanup errors separately, verify nodes
idle and sessions closed, restore the approved RF path, and release USB ports
before returning the bench. If cleanup or fixture restoration is uncertain,
keep the bench reserved and request separately authorized recovery. Retain
partial exports and their original hashes; do not overwrite previous runs.

This small instrument block can isolate a difference at its declared reference
planes. It does not establish sensitivity across levels or qualify IF-02,
RF-01 through RF-04, security, voice or the full radio path. Keep execution,
assessment and physical qualification separate.
