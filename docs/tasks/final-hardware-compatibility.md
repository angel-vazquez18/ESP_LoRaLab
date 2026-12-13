# Homar C5 carrier compatibility

Status: software build and isolated checks complete. Physical acceptance is pending.

## Ownership

The `final-node-firmware` claim belongs to `firmware-sol` in
`/private/tmp/esp-loralab-final-nodes.86u2n5if/firmware`. The detached
base was `0b4201bb7c1dc5b46649a5c4291876baf628a696`. The integrated dirty
candidate inventory contained 1,625 paths and matched the worker checkout
before edits. Its SHA-256 is
`248ae556c008d2740a052d895f856c001714a8f92121cd8423c5d3f3e4b1dcf0`.
The lead owns the board profile, wiring references, contract generation,
host integration and central status. The temporary worker overlays were
the lead-approved C5 JSON and three lead-generated headers.

## Electrical reference

The C5 native schematic, PCB and exported netlist agree with the C5 pin
CSV and `current-assembly.json`. The C5 assembly notes supersede the
earlier design prompt's unpopulated PTT footprint and the handoff's ESP32
WROOM pin/clock notes. Homar's Heltec build flags and `include/pins.h`
corroborate the GPIO mapping. The older PlatformIO radio study provides
V4.3 behavior context. Its retained audio and RF evidence belongs to
that implementation and its recorded bench conditions.

| Path | Existing integrated V4.2 | Homar C5 on V4.3 R2 |
| --- | --- | --- |
| Microphone BCLK / WS / DATA | GPIO4 / 5 / 6 | GPIO4 / 6 / 38 |
| INMP441 supply and L/R | Heltec 3V3, L/R to GND | J3_02 3V3, U2 L/R to GND |
| Amplifier BCLK / WS / DIN | GPIO38 / 39 / 40 | GPIO40 / 41 / 47 |
| MAX98357A VIN / SD / gain | 3V3 / high strap / 6 dB | J2_02 VUSB before F1 / GPIO48 active high and 1 kΩ R8 to GND / 12 dB GAIN to GND |
| Stored PCM / playback slots | 8 kHz signed 16-bit mono / two 16-bit slots | Same PCM / two 32-bit Philips slots, nominal 512 kHz BCLK |
| Speaker | Amp OUT+ and OUT− | Same bridge-tied connection, nominal 8 Ω in C5 CAD |
| PTT | GPIO47 to GND, optional pull-up input | GPIO39 to GND, optional pull-up input. SW1 is fitted in CAD |
| SX1262 NSS / SCK / MOSI / MISO | GPIO8 / 9 / 10 / 11 | Same |
| SX1262 RESET / BUSY / DIO1 | GPIO12 / 13 / 14 | Same |
| RF front end | GC1109, GPIO7 supply and GPIO2 enable, GPIO46 CPS, DIO2 CTX | KCT8103L, GPIO7 supply and GPIO2 enable, GPIO5 CTX, DIO2 CPS |
| TCXO | SX1262 DIO3, 1.8 V, configured 5 ms startup | Same |
| OLED / Vext | GPIO17/18/21, GPIO36 low for Vext | Same standard onboard path. The carrier has no external OLED connection |
| USB / GNSS | USB GPIO19/20. GNSS disconnected | Same USB. Keep GNSS disconnected because GPIO38–41 carry audio and PTT |
| Shared timing input and markers | Separate V4.2 wiring proposal | C5 circuit has no assigned sync nets. GPIO41 is already amplifier WS |

The integrated V4.3 RF driver pulls CTX low during receive for the LNA
path. Homar's separate radio study held CTX high and identified its
receive path as bypass. Retain the integrated settings and verify actual
RF behavior with the installed front end before comparing figures across
studies. The C5 carrier leaves GPIO2/5/7 unconnected externally. GPIO5
remains unavailable for microphone WS. See the [radio driver](../radio_driver.md)
and [V4.3 reference schematic](../../local-node-homar/hardware/kicad/heltec_v4_audio_carrier/sources/heltec-v4_3-schematic.pdf).

## Integrated firmware and operator boundary

Select `sdkconfig.defaults;sdkconfig.homar-c5-usb-bench.defaults` with a
fresh SDK configuration for a confirmed standard V4.3 R2/C5 assembly.
This selects the existing V4.3 RF variant and both finite audio paths.
PTT and OLED are opt-in. When enabled on C5, PTT uses GPIO39 input with
pull-up and the existing host-armed finite capture lifecycle. The C5
board JSON is hashed into enrollment. The lead's generated
`audio_io_homar_c5_v4` and optional `ptt_capture_homar_c5_v2` bindings
report the selected profile. The existing V4.2 defaults and v1 audio/PTT
metadata are used for the earlier wiring.

SD/MODE starts low. Finite playback starts silent I2S while the amplifier
is muted, then enables SD/MODE after two DMA descriptors and sends the
PCM after the queued silence. The driver drains a silent descriptor
after the payload and mutes before stopping the clock and releasing
buffers. A C5 capture/RF-only image also holds SD/MODE low. USB-only
playback requires live native USB control and power with the battery
disconnected. The USB/JTAG link check detects session loss with the
usual detection delay. Board firmware has no direct amplifier VIN sensing.
Battery-only playback and USB removal with a battery fitted require
a reviewed hardware supply/SD interlock. See the [battery circuit review](../../hardware/freecad/r7-enclosure/documentation/references/BATTERY-CONNECTION-REVIEW.txt)
and [MAX98357A datasheet](https://www.analog.com/media/en/technical-documentation/data-sheets/MAX98357A-MAX98357B.pdf).

Homar needs to confirm these items before hardware acceptance.

- For each assembly, record the printed Heltec revision, radio front-end
  variant, module ordering and carrier revision against the persistent
  device identity. The December 9 marking report names the existing
  soldered pair V4.2. Earlier electrical observations recorded V4.3 on
  a prior setup. The C5 CAD specifies V4.3 R2 and provides no as-built
  identity or measured RF state.
- Confirm pin-1 orientation, breakout variants, INMP441 L/R, amplifier
  GAIN/SD resistance and speaker impedance. Measure VUSB and 3V3 under
  concurrent load, SD/MODE during reset, idle, playback and stop, and the
  actual 8 kHz WS, 512 kHz BCLK, data slots and audible playback. C5 TP3,
  TP7–TP10 and the identified GND pad provide probe points. The speaker
  outputs are differential.
- Confirm the fitted SW1 contacts and debounce under actual wiring and
  the onboard OLED power/reset and display behavior before enabling each
  option. Confirm GNSS is unplugged and the GNSS and JTAG pad nets reused
  by C5 are free. Standard R2 OLED and Vext behavior remains a
  source-level design reference.

## Measurement capabilities to unlock

| Procedure | Required producer and admissible evidence |
| --- | --- |
| TIME-02 | Obtain Homar's reviewed accessible input/marker assignments for each exact assembly. Verify pin ownership, shared ground, distribution skew and marker-to-timestamp uncertainty. The current firmware has an owned portable capture and command bridge. It needs a measured ESP32-S3 edge-capture platform binding to that bridge, bounded FIFO/overflow and ownership-cleanup tests, and an installed acquisition supervisor with independent instrument evidence. Keep raw edge indices and local monotonic ticks with device, boot, session and mapping-install custody. Capture and retain a reviewed concurrent-load condition separately. |
| VOICE-04 | Use a paired mapping reviewed from microphone start through receiver playback, including refit handoffs. Use explicit controller-window labels. A physical acoustic-delay claim also needs independently recorded microphone stimulus and speaker output or measured sample boundary markers. Starting clocks, DMA credit and observed sound are distinct. The C5 startup and drain add real operation latency that belongs in the evidence. |
| MODEL-01 | Retain independently sourced signed timing and uncertainty from the same physical members. Measure actual recorded TX envelope/airtime and receive/application events with explicit clocks and include exact source/recovery digests. A task-observed DIO1 tick admits a task-observation phase only. Controlled retry cases need original before/retry/after controls retained by the producer, with the same settings, matched bytes, session receipts and timestamps. |

The V4.2 proposal uses GPIO41 selectively and cannot be reused as a C5
sync input. C5 TP4–TP11 are allocated to existing audio/PTT signals.
The C5 profile has no assigned shared pulse or marker GPIO. See the
[live timing handoff](live-timing.md) and [MODEL-01 timing custody](model-attended-timing.md).

## Verification

All target builds were ESP-IDF v6.0.2, ESP32-S3, `firmware/lora_node`.
The sandbox blocks the IDF component manager's macOS process query, so
the builds used `IDF_COMPONENT_MANAGER=0` and
`EXTRA_COMPONENT_DIRS` pointed to the copied, locked cJSON 1.7.19~2
directory. Each had a separate build directory and SDK configuration.
The selected manifest hash was checked in each compile command.

| SDK defaults layered after `sdkconfig.defaults` | Outcome |
| --- | --- |
| `sdkconfig.homar-c5-usb-bench.defaults` | Build passed, app 0x7ccd0 bytes, 51% smallest app partition free. C5 hash selected. |
| `sdkconfig.heltec-v42.defaults;sdkconfig.audio.defaults` | Build passed, app 0x7cd60 bytes, 51% free. Existing board hash selected. |
| C5 defaults, then playback off, PTT and OLED on | Build passed, app 0x81500 bytes, 49% free. C5 hash selected. |

A C5 reconfigure with UART0 requested retained capture and removed playback
from generated configuration. Compiling the V4.3 radio object with the
legacy microphone mapping failed the expected GPIO5 conflict assertion.

Focused pytest files `test_node_audio_native.py`,
`test_node_control_native.py`, `test_radio_native.py`,
`test_ptt_native.py`, `test_oled_native.py` and
`test_clock_control_native.py` passed 179 cases with zero skips and one
existing Starlette dependency warning. The new C5 native case validates
enrollment and finite playback result using the portable control seam.
A separate software fixture compiled the actual ESP32 audio driver with
stubbed GPIO/I2S/USB. It checked 1, 129 and 24,000 samples, startup
silence, drain, delayed host polling, cancel, USB loss, GPIO enable
failure and capture clock/pin configuration.

## Evidence and handoff

The private firmware packet contains the scoped snapshot-relative patch,
C5 JSON proposal, reference SHA-256 list, build receipts and isolated
fixture details. The lead should apply the patch with the corresponding
generated profiles and host consumers, then verify the integrated source
and use its managed build workflow before an authorized physical
transaction. The tests here ran without a physical port, device reset,
flash, battery, RF transmission or acoustic work. They leave experiment
qualification unchanged.


## Managed deployment and clock preset binding

C5 deployment approval now binds an independent `board_manifest_sha256` in each managed `ApprovedDevice`, in addition to the exact device/build/deployment manifest. A generic V4.3 radio selector cannot authorize a C5 carrier, and legacy build manifests reject C5-only identity fields. The current deployment policy requires a clean designated source candidate; the local uncommitted integration is preserved for review and has not been deployed. The optional Python build API `build_firmware(..., reviewed_clock_preset=Path(...))` preserves the exact five-field preset in the input snapshot and verifies its embedded application fingerprint. Compile-only pin presets used in software checks are not approved physical wiring. See [final-node acceptance](../physical_validation/homar_c5_acceptance.md) before hardware is connected or any deployment is authorized.
