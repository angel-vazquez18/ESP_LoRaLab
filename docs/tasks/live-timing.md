# V4.2 shared-pulse timing review

Prepared for Homar’s #46 pin review on December 9, 2026. The following map is a
proposal for the two soldered GC1109 boards. The outstanding decision is whether
these header nets are accessible and free on each actual assembly.

## Candidate pin map

| Signal | Physical A (`esp-a4cb8fa21878`) | Physical B (`esp-f85b1ba27744`) | Instrument |
| --- | --- | --- | --- |
| Shared 3.3 V pulse | GPIO33, J2 pin 12, sole generator. Loop the output back to GPIO41, J3 pin 8, configured as a rising-edge input. | Fan out the same source to GPIO41, J3 pin 8, configured as a rising-edge input. | Probe the edge at each capture input to measure distribution skew. |
| Capture timestamp marker | GPIO34, J2 pin 11, local marker output | GPIO34, J2 pin 11, separate local marker output | Observe each marker independently against its corresponding input edge. |
| Reference | GND, J2 pin 1 | GND, J2 pin 1 | Common ground. Each board keeps its own USB supply. |

The V4.2 datasheet identifies the numbered header positions in Tables 2.2.1 and
2.2.2. The V4.2 schematic identifies U7 as ESP32-S3R2 and U10 as GC1109, and
shows the expansion and GNSS connectors. GPIO41 shares GNSS PPS and pad JTAG
MTDI. Review requires disconnected GNSS, unused pad JTAG and inspection of any
expansion connector or soldered leads on these nets. Check orientation against
the USB port and silkscreen on each board. [V4.2 datasheet](https://resource.heltec.cn/download/WiFi_LoRa_32_V4/datasheet/WiFi_LoRa_32_V4.2.0.pdf)
· [V4.2 schematic](https://resource.heltec.cn/download/WiFi_LoRa_32_V4/Schematic/WiFi_LoRa_32_V4.2.pdf)
· [Repository header map](../../local-node-homar/hardware/kicad/heltec_v4_audio_carrier/sources/heltec_header_pinmap.json)

GPIO33 and GPIO34 can carry flash/PSRAM signals on octal-memory variants. The
retained clean `v42-audio` build `cb18b0f4e9c1` selected DIO flash and quad
PSRAM in `local/sync-20261209/v42-audio/sdkconfig` in the integration checkout.
Homar should confirm the two physical memory variants, corresponding build
settings and pad ownership on the proposed instrumented image. A board or build
with an octal memory bus needs a new pin review. [ESP-IDF v6.0.2 GPIO restrictions](https://docs.espressif.com/projects/esp-idf/en/v6.0.2/esp32s3/api-reference/peripherals/gpio.html)

The bench reserves GPIO2/7/46 for the V4.2 RF front end, 8–14 for the SX1262,
4–6 for the microphone, 38–40 for speaker I2S, 47 for PTT, 17/18/21 for OLED,
36 for Vext and 19/20 for native USB. Preserve UART0 43/44, the strapping pins
0/3/45/46, LED 35 and battery nets 1/37. The C5 carrier also uses GPIO48 for
amplifier enable. Record the soldered assemblies separately from that carrier.
After approval, the lead coordinates the profile, wiring table and Mermaid/PNG
together. [Board profile](../../hardware/boards/heltec_wifi_lora32_v4.json)
· [Radio bindings](../../firmware/lora_node/main/generated/radio_board.h)
· [C5 amplifier connection](../../hardware/freecad/r7-enclosure/documentation/references/BATTERY-CONNECTION-REVIEW.txt)

## Capture, fit and validation plan

| Work | Fixture or bench observations required |
| --- | --- |
| #49 bounded capture | Test an isolated 32-edge burst with synthetic rising edges at 100,000 µs, exact per-node indexes, actual local capture times, count and overflow flags. Test continuous arming with `count:0` and bounded draining while keepalives and Stop still complete. Inject missing/extra edges, buffer overflow and counter exhaustion. Preserve the first error and partial records. Stop, session close, lease loss and reset must retire the source/capture owner, release pins and invalidate its mapping. Verify fresh arm and index epoch after cleanup. |
| #103 live TIME-02 | Arm both physical-input paths before A emits, including A’s loopback for B-to-A RF. Keep the 10 Hz source running. Fit `time_A = scale × time_B + offset` over 32 paired edges, then refit the latest 32 at each edge. Check equal index sequences, counts and declared interval tolerance. Bind a fit to device, boot and capture IDs, run/session association, config and calibration revision. Preserve raw integer microseconds and detect timer wrap or reset before fitting. At TX command select the latest available fit in the sender’s clock. Invalidate on missing/extra edge, overflow, config/identity change or expiry. Save a reason and null dependent delay. Re-arm and reacquire 32 fresh pairs before accepting new samples. |
| #134 instrument bound | After a separately approved timing window, record the fixture drawing/photos, probe points, build IDs, instrument/timebase, sample rate, threshold, channel skew and trace hashes. Capture both input edges and both markers together on one timebase. Record the marker’s position relative to the timer read and bound that offset. Measure fanout delay and each input-to-marker interval under normal and representative RF/audio load. Derive a conservative differential capture bound including channel resolution, marker placement and wiring. Save the worst observed excursions and the basis for the stated drift bound. Check RF phases against synchronized instrument traces, using passive DIO1/SPI observations where accessible. |
| #138 qualification | TIME-02 C1 normal load and C2 declared audio/processing load require 100 matched RF observations × three repetitions × both directions per supported condition. Keep both RX-done and application-acceptance results. C3 removes/adds a pulse, C4 expires the fit, and C5 resets each node in separate authorized cases. Record three repetitions per supported condition, invalidity, recalibration, valid recovery and cleanup. #138 also depends on #61. Preserve unsuccessful and blocked cases. |

For every frame, combine the maximum absolute fit residual, both timestamp
quantization bounds in the A domain, validated capture skew and age-based drift.
Eligibility requires an update age at most 2,000,000 µs and total uncertainty at
most 1,000 µs. Keep the fit’s ending pulse index, coefficients, uncertainty
components, raw timestamps and rejection reason. TX-command to RX-done measures
a radio command through reception. TX-command to authenticated application
acceptance includes receiver processing. Requester-local RTT, host elapsed time
and calibrated one-way samples retain their own clock domains. [Timing contract](../testbed_contract_v2.md)
· [TIME-02 procedure](../test_procedures.md#time-02-calibrated-one-way-delay)

For #106, link the source capture-start and receiver playback-completion to their
device, boot, clock and mapping. Preserve clip/stage hashes, local durations,
actual receiver playback and listener ratings even when the paired one-way value
is unavailable. Cross-node software/I2S timing needs valid mapping coverage
through the relevant endpoints. Acoustic mouth-to-ear timing needs acoustic
instrumentation. [VOICE-04 procedure](../test_procedures.md#voice-04-voice-delay-and-intelligibility)

## Handoff

- `live-timing`, owner `clock-timing`, worktree
  `/Users/anken18/Documents/ESP_LoRaLab-sprint/live-timing`, base
  `0b4201bb7c1dc5b46649a5c4291876baf628a696`. This document is the sole
  scoped change. Lead owns integration and the claim.
- The saved evaluator accepts 32–1,232 paired edges and exports rolling
  32-edge fits. This covers up to 120 seconds after the initial fit at 10 Hz.
  All 21 focused saved-evidence tests passed. The portable capture core
  passed its isolated native checks and compiled under ESP-IDF v6.0.2 on the
  V4.2 audio and lab configurations. Current firmware advertises
  `clock_sync=false`. The bounded host collector and saved RF phase
  projection are software-verified. A pin-independent firmware lifecycle
  is verified in native fixtures and compiled into the target build. GPIO binding, the versioned command/telemetry interface
  and instrument-backed capture remain pending.
  [Saved-clock implementation](../../testbed/src/lora_testbed/clock_analysis.py)
  · [Firmware capability gate](../../firmware/lora_node/main/control/node_control.c)
- Homar’s #46 decision needs the two current board/build identities, physical
  header and expansion-net checks, confirmed 3.3 V logic/common ground, marker
  accessibility and available instrument resolution. The designated operator
  needs the separate wiring/pulse/instrument authorization before acquiring
  any physical evidence. The saved-clock boundary fixtures cover equality and
  one-unit overrun at both freshness and uncertainty cutoffs. Following #46
  review, bind the #49 portable capture core to the approved GPIO and pulse
  source, then complete the #103 live host path and #106 integration.

The completion sprint retained 62 focused clock checks and two isolated
native/host RF runs. Both produced attributable sender and receiver local
phases. Cross-node intervals remained unavailable because neither fixture
contained a paired calibration. No physical pulse or radio operation was
performed. [Clock evidence](../../local/sync-20261209/execution-readiness/experiment-completion-20261210/verification)

The December 11 source integrates the portable command bridge, bounded
serial projection and owned node dispatcher. The Native fixture exercises
both roles, including fresh configuration for RF-bound capture, cursor
bounds, expiry, ownership changes and cleanup on reply failure. Four
compile-only ESP32-S3 profiles were rebuilt and independently verified.
The default board still advertises the clock capability as unavailable.
Versioned host negotiation, approved pins and instrument calibration
remain required before live use.
[Owned dispatcher receipt](../../local/sync-20261209/execution-readiness/procedure-closure-20261211/time02-owned-node-dispatch/receipt.json)
· [Build and input verification](../../local/sync-20261209/execution-readiness/procedure-closure-20261211/firmware-input-verification.json)

The private active-window and cadence correction passed 203 focused native
fixture checks. The correction keeps ordinary health from extending clock
eligibility and excludes projections beyond the observed pulse cadence.
Production TIME-02 admission still requires a trusted acquisition supervisor
that can prepare both owned captures, pin the clock supplement, and supply
condition-specific instrument evidence and peer readiness. Live qualification
requires reviewed wiring and pins, approved attendance, and verified capture,
child-observation and export custody.
[Cadence verification](../../local/sync-20261209/execution-readiness/procedure-closure-20261211/time02-numerical-custody-recheck/numerical-custody-focused.log)

[Host candidate](../../local/sync-20261209/execution-readiness/procedure-closure-20261211/time02-owned-host-client/receipt.json)
· [First independent review](../../local/sync-20261209/execution-readiness/procedure-closure-20261211/time02-host-integration-review/HANDOFF.md)
· [Follow-up independent review](../../local/sync-20261209/execution-readiness/procedure-closure-20261211/time02-strict-independent-review/HANDOFF.md)

## December 11 trusted supervisor integration

The procedure service accepts a reviewed in-process supervisor for an exact
C1 case. The supervisor binds both owned clock preparations, applied radio
configuration, protected-session receipts and independent instrument bytes.
It preserves partial evidence and fences the same boot after an unconfirmed
clock stop. The stock backend starts without a supervisor. C2 stays gated
pending authenticated active-load profile and overlap evidence. The complete
100-member workloads, attended invalidation and fresh recovery, approved
pin binding and calibration inputs remain open.

The native continuity probe verified 33 successive installations. Each of
the 32 handoffs had an uncertified interval in the current evidence. The
reader rejects a normal-length voice measurement across these intervals.
An eligibility change needs original activation custody, verified coverage
for both fits throughout each uncertain handoff, uninterrupted pulse
observations and a validated uncertainty budget. Retain local voice and
listening evidence during an ineligible interval.

[Supervisor verification](../../local/sync-20261209/execution-readiness/procedure-closure-20261211/followup-time02-trusted-supervisor-admission/receipt.json)
· [Continuity probe](../../local/sync-20261209/execution-readiness/procedure-closure-20261211/followup-time02-trusted-supervisor-admission/voice-continuity-probe.json)

## Attended TIME-02 reset recovery

After the clock instrument and the physical actions have separate approval,
preview one normal-load TIME-02 C5 case. Match its direction, repetition, and
reset role to the approved case. Start the selected case and wait for the
dashboard to name the node to reset. The backend first verifies and retains a
calibrated control. Only the designated operator performs the requested reset.

Wait for the original stage to settle, then use normal node enrollment for the
same physical device on its new boot. Keep the peer connection unchanged.
Run the selected IF-01 C5 stale-boot case on the re-enrolled node and supply its
saved run ID to the original TIME-02 case's linked recovery control. Recovery is
an explicit start on a new protected session. It retains eight observed
dependent members with null one-way phases, then accepts the final control
only after a new verified paired capture. Inspect or export both stages.

Stop if the original peer fence, fresh enrollment, IF-01 result or retained
clock evidence is unavailable. Share the two case ZIPs with their provenance
when seeking qualification credit. A host restart retires the process-scoped
handoff. Loaded C5 still needs a verified concurrent workload and matching
instrument bounds.
