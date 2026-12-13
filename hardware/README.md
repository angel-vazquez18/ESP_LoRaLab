# Node hardware and wiring

## Select the assembled node profile

The wiring below remains the legacy V4.2 bench configuration. Homar's final
carrier has a separate opt-in [C5/V4.3 R2 profile](boards/heltec_wifi_lora32_v43_homar_c5.json).
Never load either profile on the other assembly merely because both enumerate
as ESP32-S3 boards. Confirm the printed board revision, carrier revision and
physical connections before deployment. The [reference reconciliation](../docs/tasks/final-hardware-compatibility.md)
records CAD, source fingerprints, deliberate firmware differences and unresolved
assembly questions. Neither profile is a physical qualification certificate.

| Connection | Legacy V4.2 bench | Homar C5 / V4.3 R2 CAD |
| --- | --- | --- |
| Microphone SCK / WS / SD | 4 / 5 / 6 | 4 / 6 / 38 |
| Amplifier BCLK / LRC / DIN | 38 / 39 / 40 | 40 / 41 / 47 |
| Amplifier SD/MODE | Fixed 3V3 | GPIO48, active high, external 1 kΩ pulldown |
| Amplifier VIN | 3V3 | USB VBUS before F1 |
| Amplifier GAIN | 3V3, 6 dB | GND, 12 dB |
| Microphone supply / L/R | 3V3 / GND | 3V3 / GND |
| PTT | GPIO47 to GND | GPIO39 to GND; opt-in firmware |
| RF front end | GC1109, mode GPIO46 | KCT8103L, CTX GPIO5 |
| OLED | 17 / 18 / 21, Vext36 active low | Same reference; opt-in firmware |
| Synchronization | Existing V4.2 proposal only | Unassigned; GPIO41 is amplifier WS |

The active C5 pair is operator-reported working for microphone capture and speaker playback. The default C5 image requires a native USB host for playback. Both supported C5 power configurations require the battery disconnected. GPIO48 must not be high while amplifier VBUS is
unpowered: the saved electrical review identifies a backfeed/absolute-maximum
constraint. The firmware's USB-link check and shutdown sequencing are operational
guards, not a measurement of that rail or proof of safe hot-unplug operation.
`CONFIG_LORALAB_C5_USB_POWER_ONLY` drops the USB-host requirement for nodes
powered only through USB-C (charger or power bank) with the battery disconnected.
Running then implies VBUS. Never connect the battery to such an image. A VBUS
sense divider to a free GPIO would replace this assumption with a measurement.
Confirm the assembled power circuit with Homar before qualification. GNSS stays
disconnected because its pins overlap audio.

![Homar C5 wiring from the electrical profile; assembly unverified](reference/homar-c5-wiring.png)

The matching [Mermaid](reference/homar-c5-wiring.mmd) and [SVG](reference/homar-c5-wiring.svg)
are generated from the C5 JSON. Reproduce them with
`python3 scripts/generate_c5_wiring.py`. On macOS, compile
`scripts/render_wiring.swift` with `swiftc`, then invoke that executable with
the SVG and PNG paths as its two arguments. The renderer uses only local files.

## Legacy V4.2 bench wiring

User-confirmed hardware direction: Meshnology Heltec WiFi LoRa 32 V4 kit,
ESP32-S3, SX1262 / 915 MHz, 16 MiB flash and 2 MiB PSRAM. On December 9 the
operator confirmed both bench boards are marked V4.2. The standard V4.2
GC1109 front end uses GPIO46 for its host-controlled mode, so microphone WS
stays on GPIO5 (J3 pin 16). The GNSS module will remain disconnected. On November 4 the user reported the ESP attached to this
laptop and microphone/amplifier wired to their assigned GPIOs. These connections
have not been independently verified. Speaker/PTT operation still needs confirmation.

All audio modules receive power from the Heltec board; amplifier VIN is 3.3 V.
The speaker is Alrhso, 8 ohm / 1 W. Amplifier: SATUY MAX98357A. Microphone: INMP441.
See `boards/heltec_wifi_lora32_v4.json` for machine-readable planning data.

| Module | Signal | Connection |
| --- | --- | --- |
| INMP441 | VDD / GND | Heltec 3V3 / GND |
| INMP441 | SCK / WS / SD | GPIO 4 / 5 / 6 |
| INMP441 | L/R | User-confirmed GND: left channel |
| MAX98357A | VIN / GND | Heltec 3V3 / GND |
| MAX98357A | BCLK / LRC / DIN | GPIO 38 / 39 / 40 |
| MAX98357A | SD/MODE | User-confirmed 3.3 V: enabled, left channel |
| MAX98357A | GAIN | User-confirmed 3.3 V: 6 dB |
| Speaker | Positive / negative | Amplifier OUT+ / OUT-; neither goes to GND |
| Normally open PTT | Signal / second terminal | GPIO 47 with internal pull-up / GND |
| Onboard SX1262 | NSS / SCK / MOSI / MISO | GPIO 8 / 9 / 10 / 11 |
| Onboard SX1262 | RESET / BUSY / DIO1 | GPIO 12 / 13 / 14 |
| Onboard RF front end | VFEM_Ctrl | GPIO 7 reserved; never use for PTT |
| Onboard OLED | SDA / SCL / RESET | GPIO 17 / 18 / 21 |
| Onboard OLED / Ve rail | Vext enable | GPIO36 LOW enables; standard V4.2/V4.3 R2 reference |

The board also has RF-front-end controls shown in the manufacturer's pin map
(GPIO 2 FEM_EN and GPIO 46 FEM_PA); preserve these when writing the board/radio
module and check the printed revision's schematic. Native USB uses GPIO 19/20.
The optional GNSS interface shares GPIO 38/39/40 used by the amplifier plan.

![Current wiring reference; connections are user-reported](reference/node-wiring.png)

`reference/node-wiring.mmd` is the matching Mermaid source. It records planned
wiring; GPIO labels are not physical header positions. L/R, SD/MODE and 6 dB
GAIN straps are user-confirmed; actual electrical/audio operation remains unverified.
The main-node build embeds the profile file's SHA-256 for provenance. Generated
audio GPIO bindings now consume this profile. Per-board Kconfig enables only the
connected audio paths; exact live capabilities gate the host. Driver completion
is separate from physical hearing/clock/rail qualification; see [finite audio](../docs/node_audio.md).

## Open hardware checks

- Retain a photo of each V4.2 marking alongside its device identity and schematic.
- Confirm the delivered amplifier and microphone breakout resistor/enable wiring.
- Independently check the reported L/R, SD/MODE and GAIN straps before audio bring-up.
- Confirm speaker/PTT physical connections and their operation.
- Validate 3.3 V rail current headroom and voltage stability with radio/audio loads.
  The published V4 table lists 500 mA maximum 3.3 V output; it does not constitute
  measured headroom for this complete node. Speaker 1 W is a rating, not output proof.
- Verify actual peripherals, memory use and audio capture/playback, then retain
  hardware evidence separately from simulator results.

## Sources

- [Heltec V4 pin map](https://heltec.org/wp-content/uploads/2025/09/V4_pinmap-scaled.png)
- [Heltec V4 datasheet](https://resource.heltec.cn/download/WiFi_LoRa_32_V4/datasheet/WiFi_LoRa_32_V4.2.0.pdf)
- [Heltec V4.2 schematic](https://resource.heltec.cn/download/WiFi_LoRa_32_V4/Schematic/WiFi_LoRa_32_V4.2.pdf)
- [MAX98357A datasheet](https://www.analog.com/media/en/technical-documentation/data-sheets/max98357a-max98357b.pdf)
- [Amplifier listing](https://www.amazon.com/dp/B0GF67KXC3)
- [Microphone listing](https://www.amazon.com/dp/B0GFFFMDBW)
- [Speaker listing](https://www.amazon.com/dp/B0GX6GZFJ2)
- [Node kit listing](https://www.amazon.com/dp/B0FRS7H1FT)

Seller descriptions identify planned parts; they are not verified board schematics.

## USB inventory observation

On November 6, 2026, the laptop's USB/serial inventory showed Espressif's
USB JTAG/serial debug unit at `/dev/cu.usbmodem101`, USB serial
`F8:5B:1B:A2:77:44`, VID:PID `303a:1001`. The serial matches the previously
identified device `esp-f85b1ba27744`. This was an inventory-only observation:
no serial port was opened, firmware queried, reset requested or flash written.
The port previously appeared as `/dev/cu.usbmodem1201`; rediscover the port before
future operations. USB enumeration does not establish the running firmware,
printed board revision, memory bring-up or microphone/speaker operation.

## Optional PTT implementation

The planned GPIO47-to-GND input now has an opt-in firmware driver and host-armed
finite capture. It defaults off; no PCB revision, soldering or button operation
was verified by its software/build checks. GPIO7 remains reserved. See
[PTT configuration and physical acceptance](../docs/host_armed_ptt.md). Existing
wiring table/diagram assignments are unchanged.

## Optional OLED status

The standard V4.2/V4.3 R2 references use an SSD1315 128x64 OLED on Vext; GPIO36
LOW enables the rail. Source schematics were inspected; the user's PCB remains
unverified. Profile version 3, table and Mermaid/PNG include that reserved onboard
control. Microphone/amplifier/speaker/PTT wiring stays the same.
[The OLED driver](../docs/oled_status.md) defaults off, reports bounded worker
failures through USB and does not infer physical pixel qualification.
