# SX1262 initialization and board selection

The portable `radio/node_radio.c` owns finite BUSY waits, reset, standby, TCXO,
regulator/calibration, DIO2 switching and LoRa initialization. The pinned Semtech
implementation owns command encoding; `radio/esp32_radio.c` supplies GPIO and
4 MHz mode-0 SPI. SPI DMA uses aligned internal buffers so a single
SX1262 buffer command can carry a full 255-byte LoRa frame plus command bytes.
The SPI boundary waits at most two 20 ms queue/result windows;
a timed-out transaction keeps static buffers reserved and is never reused.
BUSY waits have a 100 ms deadline and an iteration bound. Errors withdraw radio
availability, attempt standby when possible and disable front-end power/enable.
No initialization path starts TX or RX. Repeated stop returns to standby and
clears IRQs; initialization can be repeated through the portable boundary.

## Explicit build selection

Run `idf.py -C firmware/lora_node menuconfig`, then **LoRaLab radio board selection**.
Default is **Unselected**: no RF GPIO is configured. Select only the schematic
matching the actual standard board. This selection is recorded as a configured
variant in `hello` and health, with a generated reference-file hash; it is not an
automatically detected or independently verified PCB revision. Initialization
success is based on real SPI status; a disconnected/faulty radio stays unavailable.

| Signal | Both variants | Standard V4.2 GC1109 | Standard V4.3 R2 KCT8103L |
| --- | --- | --- | --- |
| NSS / SCK / MOSI / MISO | 8 / 9 / 10 / 11 | same | same |
| RESET / BUSY / DIO1 | 12 / 13 / 14 | same | same |
| FEM power / enable | 7 / 2 | same | same |
| Host-controlled FEM mode | revision-specific | GPIO46 → CPS | GPIO5 → CTX |
| Automatic radio switch | SX1262 DIO2 | CTX | CPS |
| TCXO | DIO3, 1.8 V, 5 ms startup | same reference | same reference |

The reference source is `hardware/boards/heltec_v4_radio_variants.json`; regenerate
its C header with `make contracts`. It does not replace the previous audio plan
or establish what is soldered on either node. In particular, standard V4.3 uses
GPIO5 for RF control. Building it with the old GPIO5 microphone-WS capture profile
fails deliberately. Keep GNSS disconnected where audio uses GNSS pins. The R8
variant is unsupported. Keep USB pins 19/20 and OLED pins 17/18/21 reserved.

## Match the bench firmware to the board

The Bench overview shows USB connection and radio readiness separately. An
older audio image can answer USB control while lacking an RF execution profile.
The radio readiness message distinguishes an older image, an unselected board,
a driver error and an incompatible execution schema. A ready radio has reported
successful initialization and can accept configuration. When startup fails, the
node details show the failed step, and `radio_limits` provides the last chip mode
and command status if an SPI status reply was available.

Use a fresh SDK configuration for the chosen revision. From the repository root
with ESP-IDF active, the following example builds the standard V4.2 image with
the original documented microphone and amplifier wiring.

```sh
build_dir="$(mktemp -d /tmp/lora-v42-radio.XXXXXX)"
idf.py -C firmware/lora_node -B "$build_dir/build" \
  -DSDKCONFIG="$build_dir/sdkconfig" \
  '-DSDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.heltec-v42.defaults;sdkconfig.audio.defaults' \
  build
```

For a confirmed V4.3 R2 board with the original wiring, use
`sdkconfig.heltec-v43.defaults;sdkconfig.playback.defaults` in place of the
last two defaults above. This enables RF and the existing amplifier. GPIO5 drives
the V4.3 radio front end and conflicts with the original microphone WS assignment.
Capture needs a revised pin map and matching wiring. Review the configured board
profile in the node details before using the radio on the bench.

## Review and verification

Read the small public bus interface in `node_radio.h`, initialization/cleanup in
`node_radio.c`, then the ESP-IDF boundary. Native checks compile the real Semtech
and portable driver, injecting only SPI/GPIO/time. Run:

```sh
uv run --project testbed pytest testbed/tests/test_radio_native.py testbed/tests/test_node_control_native.py -q
make check
idf.py -C firmware/lora_node build
```

Expected native cases cover standby initialization, absent/status failure, stuck
BUSY, SPI/GPIO failures and repeated stop/reinitialization. The regression
reproduces chip mode 2 (RC standby) and command status 1, the response measured
after the standby command on Node A. Valid standby responses with status 1 are
accepted. SPI errors, invalid modes, timeouts and rejected commands still fail.
Full host checks must report no skipped native cases.

On November 27, both boards matched the V4.3 front end electrically. With the
SX1262 held in reset and the front-end supply on, each board's GPIO2 followed the
powered pull-up shown in the V4.3 schematic. Both boards then booted build
`9910695`, enrolled over USB and passed testbed preflight. Each accepted 915 MHz,
125 kHz, SF7, CR4/5 and a 2 dBm modem setting. `status.get` returned the same
configuration at revision 1 with the radio idle. Speaker playback is enabled in
this build. Microphone capture requires moving WS off GPIO5 and building the
matching capture profile. Over-the-air validation requires the matched antennas.

### December 9 bench check

The first 64-byte A-to-B run on build `9910695` stopped before TX with
`radio_spi_error`. Its 104-byte LoRa frame required a 106-byte SPI FIFO write,
which exceeded the ESP32-S3's 64-byte non-DMA limit. Build `30717ed` enabled SPI
DMA. Both nodes were updated with app-only writes after verifying identity,
partition tables and backups. The operator confirmed both 915 MHz antennas.

On build `30717ed`, 64- and 215-byte unencrypted payloads passed in both
directions with no ACKs or retries at 915 MHz, BW125, SF7, CR4/5, and a 2 dBm
SX1262 setting. The received frames were 104 and 255 bytes. All four received
frames passed CRC and exact source/readback comparison. Both nodes confirmed
idle cleanup after each run. Export member hashes matched in all four bundles.

| Payload | A → B run | B → A run |
| --- | --- | --- |
| 64 bytes | `2793c1e4-9093-4adf-a26e-870c75df234e` | `e045457a-54a0-41ad-b0f2-7733c9f96dfe` |
| 215 bytes | `955213cd-c0b9-4619-8bc5-0bda69fdff2e` | `66de4007-f8d1-473b-93e7-c172d8a9d415` |

The local exports are in the ignored `local/radio-bringup/` directory. Full
IF-02 qualification and evidence of the printed PCB markings remain open.

### December 9 V4.2 deployment and bidirectional checks

After the operator confirmed both boards are V4.2, the managed runner installed
the `heltec_v4_2_gc1109` audio image from `0b4201bb7c1d` on each verified USB
identity. Per-device ROM backup and partition checks preceded an app-only write.
Both nodes reported build `cb18b0f4e9c1` after reboot and passed the three-cycle
USB health check.

Four single-frame known-data runs used 915 MHz, 2 dBm configured output,
SF7, 125 kHz and CR4/5. Each completed on the original DATA attempt with
exact source/recovered byte equality and confirmed cleanup. Each exported
evidence member matched its SHA-256 manifest.

| Direction | Payload | Receiver RSSI | SNR | Run ID |
| --- | ---: | ---: | ---: | --- |
| A → B | 64 bytes | −104 dBm | 7.0 dB | `95bfe576-eb99-48e7-97f3-488977ff9363` |
| B → A | 64 bytes | −29 dBm | 13.0 dB | `aed9b97f-4745-4f91-bfc4-f86e80fbce6f` |
| A → B | 215 bytes | −105 dBm | 7.25 dB | `856d0dfd-f1d5-4b60-995b-10b3826c4716` |
| B → A | 215 bytes | −28 dBm | 12.75 dB | `0d3ecce6-d72d-409a-8c3d-ff50d74dc646` |

Earlier runs with the V4.3 image reported about −25 dBm in both directions.
The new runs show a 75–77 dB directional gap. These measurements do not
isolate whether the gap is in A's transmit path, B's receive path, or the
bench setup. Keep RF path investigation and full IF-02 qualification open.
The serial and RF runs did not exercise microphone capture or speaker output.

Verified summaries, RF exports and private deployment evidence are in
`local/hil/v42-deploy-radio-20261210T000923Z/`. The temporary operating
policy was removed and the dashboard returned to idle.

### December 9 detachable-antenna comparison

The operator exchanged the two detachable 915 MHz antennas with the nodes
powered down and kept the boards in place. Both phases used the deployed
V4.2 image and identical 915 MHz, 2 dBm, SF7, 125 kHz and CR4/5 settings.
Two 64-byte frames were sent per direction per phase. All eight arrived
byte-for-byte on their first attempt, with matching applied settings and idle
cleanup.

| Phase | A → B RSSI | B → A RSSI | Directional gap |
| --- | ---: | ---: | ---: |
| Original antenna assignment | −112 dBm | −28 dBm | 84 dB |
| Antennas exchanged | −114 dBm | −45 dBm | 69 dB |

The weaker direction stayed A → B. The exchange did not move the problem
to the other direction. The test leaves A's transmit path, B's receive
path and fixed connectors or feedlines as possible contributors. It does
not identify the failed stage.

The verified exports and settings for both phases are under
`local/hil/v42-radio-audio-session-20261209/`. This comparison is bench
diagnostic evidence. Full RF and IF-02 qualification remain open.

### December 9 logical A/B role swap

The host enrolled physical A (`esp-a4cb8fa21878`) as logical B and physical B
(`esp-f85b1ba27744`) as logical A. The boards and swapped antenna setup stayed
in place, and both nodes ran the same verified V4.2 image and radio settings.
Two 64-byte known-data frames passed exactly on the first attempt in each
direction. The exports identify both physical devices and their logical roles.

| Original physical direction | New logical direction | Receiver RSSI | SNR |
| --- | --- | ---: | ---: |
| Physical A → physical B | B → A | −108 and −107 dBm | 4.75 dB |
| Physical B → physical A | A → B | −30 dBm on both runs | 12.0 and 12.75 dB |

The 77–78 dB gap followed the original physical direction through the role
swap. Investigate A's transmit path, B's receive path, and their fixed RF
connections with a known-good reference radio or RF measurement. This
diagnostic leaves the specific faulty stage and full IF-02 qualification open.

The verified exports are under
`local/hil/v42-logical-role-swap-20261209/role-swap/`. The temporary RF policy
was removed, both serial ports were released, and the dashboard was restored idle.

## Primary references and reuse

- [Official standard V4.2 schematic](https://resource.heltec.cn/download/WiFi_LoRa_32_V4/Schematic/WiFi_LoRa_32_V4.2.pdf).
- [Official standard V4.3 R2 schematic](https://resource.heltec.cn/download/WiFi_LoRa_32_V4/Schematic/HTIT-WB32LAF_V4.3.pdf).
- [Heltec RF front-end control table](https://github.com/HelTecAutomation/HeltecWiKi/blob/main/news/lna/lna.md).
- [Pinned Heltec board definitions](https://github.com/HelTecAutomation/Heltec_ESP32/blob/6ab5cf916e01b0930eaa2245323c728f849705c4/src/driver/board-config.h).
- [Espressif ESP32-S3 SPI master documentation](https://docs.espressif.com/projects/esp-idf/en/stable/esp32s3/api-reference/peripherals/spi_master.html).
- [Pinned official Semtech driver](https://github.com/Lora-net/sx126x_driver/tree/a10c5dfdf89788c6ac805e9fe98889de44175aa2).
  Its full Clear BSD license is retained in every vendored file; see `radio/vendor/README.md`.

## Modem configuration (#15)

`config.set` is now the first advertised execution command. It requires ownership,
an initialized idle radio and a non-exhausted configuration revision. Its radio
object uses the shared v2 names/defaults: 902–928 MHz in 1 kHz steps, bandwidth
125/250/500 kHz, SF7–12, coding-rate denominators 5–8, configured SX1262 power
2–20 dBm, preamble 8–32 symbols, explicit header, PHY CRC on, normal IQ, sync word
0x1424 and automatic LDRO (symbol duration at least 16 ms). The initial link accepts
ACK disabled/zero retries only, fragment capacity 16–215 bytes and guard 0–1 s.
Unsupported values, fields and JSON types reject before any SPI transfer.

The driver confirms command status and reads back the LoRa packet type and exact
sync-word register bytes. Other returned fields are a committed record of
successfully applied commands: SX1262 does not offer a general getter for all
modem parameters. They are not measured frequency, bandwidth, antenna power or
RF performance. Applied power refers to the SX1262 setting before the board's
external front end. Physical verification must characterize that complete path.

Success increments `config_revision`; health reports the applied radio/link
objects. Duplicate commands return their cached reply without applying again.
Both success and failure replies are allocated/encoded before touching hardware;
allocation failure cannot silently apply settings. A driver failure invalidates
configuration and withdraws radio readiness, retains the revision, and reports
`INTERNAL_ERROR`. It never claims that a partially applied setting is active.
Reinitialize/reconnect after a fault before issuing new work.

The host requires exact advertised `config.set` support and fresh health, normalizes
typed arguments and validates the applied result. It still refuses arm/start,
fragmentation, retries and security until those handlers are implemented.

Additional checks: `pytest` native cases cover NDJSON round trips and duplicates,
invalid requests preserving revision and SPI count, all 220 pre-acceptance JSON
allocation positions, coding 4/5 → driver enum 1, sync word 14/24, frequency/power/
preamble bounds, representative LDRO boundaries and host stale-health/radio-loss
handling. Physical parameter/antenna measurements remain pending.

## Finite transmission (#19)

`node_radio_tx` accepts one 1–255-byte frame, a nonzero session/frame/message
reference and attempt index 1–6, and a deadline of 1–30,000,000 microseconds.
Acceptance is separate from completion. It programs the exact FIFO bytes, packet
length and finite chip timeout, clears/maps IRQs, selects the transmit front-end
path and records the node-local command time immediately before SetTx.

`node_radio_poll` resolves TX-done, hardware timeout, software deadline or error
once. TX-done time is the observation of DIO1 and the matching TX-done IRQ, not
an assumed airtime or an ISR-edge timestamp. Completion requires standby cleanup;
failed/absent completion never receives an invented TX-done timestamp. Stop emits
cancellation and disables the front end. The hardware timeout is finite even if
the control task is delayed; software observes outcomes on its next poll. BUSY/SPI
cleanup has the separate bounded waits described above, so the deadline is not a
promise of zero scheduling/cleanup latency.

There is one retained terminal-result slot. Polling with a null result advances
the state without consuming that slot; new work/configuration rejects until the
consumer takes the result. This prevents silent loss under consumer backpressure.
Frame identity and attempt index are copied, not regenerated on retry. Packet
construction and retaining original bytes across retries belong above the driver.

Run `uv run --project testbed pytest testbed/tests/test_radio_native.py -q`.
Expected TX cases: exact FIFO bytes and attributed completion; empty/oversize/
zero-timeout rejection; concurrent-start rejection; missing IRQ/deadline, chip
IRQ timeout, unexpected IRQ, I/O failure, cancel, retained result and following TX.
No direct radio-transmit operator command is introduced: `run.start` remains
unadvertised until the finite message engine and receiver are integrated. Later
physical validation must inspect actual IRQ/timestamp/stop behavior and delivered
bytes on two identified nodes with matched antennas.

## Finite reception (#20)

`node_radio_rx` accepts a 1–255-byte software frame ceiling and a finite
1–30,000,000 microsecond window. It programs a finite chip timeout, maps
RX-done/CRC/header/timeout IRQs and enables the receive front-end path. Receive
results use a distinct event kind; sender frame identities remain unknown until
the received header is validated above the driver.

An RX-done result keeps the actual FIFO length, copied valid bytes, observed
RX-done time, PHY CRC state and the same packet's signal status together. RSSI
retains half-dB and signed SNR quarter-dB precision from the raw chip response.
CRC/header errors and oversized/empty input cannot produce a successful receive
result or application bytes. Missing frames, header-only faults and timeout/cancel
carry no invented signal measurement. A FIFO/SPI failure withdraws readiness;
clearing the fault requires driver reinitialization and reconfiguration. Ordinary
timeout/cancel and terminal-result consumption permit rearming directly.

The ISR does no radio/JSON work: this initial driver observes DIO1 from polling
and reads IRQ/FIFO/status in task context. Thus its times are polling observations,
not exact interrupt-edge timestamps. The later timing milestone must measure or
replace that latency before using it for precision timing claims. The retained
result slot and finite hardware window still bound memory and radio activity if
the event consumer is delayed.

Run the native radio checks. Expected cases include valid bytes at a nonzero FIFO
offset with RSSI -86.5 dBm/SNR -1.25 dB, CRC/header rejection, empty/oversize input,
chip/software timeout, cancel, FIFO failure, held result and a subsequent receive.
Physical validation still needs actual frame/IRQ traces and signal checks on two
identified compatible nodes. The host cannot yet start an RF run: frame validation
and execution integration follow in #25/#27.
