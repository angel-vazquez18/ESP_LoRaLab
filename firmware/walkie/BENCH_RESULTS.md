# C5 walkie-talkie bench results

**December 12, 2026 · Two assembled Heltec WiFi LoRa 32 V4.3 R2 carriers**

Both receivers recovered the six-tone signal and prerecorded speech over LoRa. Live PTT recording failed on both boards. During the final checks, each three-second recording contained 24,000 zero samples, so the firmware blocked transmission. Neither the physical button travel nor the sound emerging from the speakers has been independently confirmed.

## What was exercised

The [assembly guide](../../local-node-homar/hardware/kicad/heltec_v4_audio_carrier/review/Assembly_Guide_C5.pdf) documents the carrier before the walkie-talkie firmware was installed. The December 12 tests used the fixed [C5 pin assignments](../../local-node-homar/hardware/kicad/heltec_v4_audio_carrier/heltec_pin_mapping.csv) and the radio driver at `4777660`. The main ESP-IDF application and its qualification matrix remain separate.

Run the commands in the [firmware guide](README.md) from this directory. The table records observations from the physical boards. The selected lines below preserve the instrument output without including session material, host paths, recordings or flash dumps.

| Command after `python bench.py` | Observed on the bench |
| --- | --- |
| `pads` and `diag` | Both input matrices selected GPIO38. The ESP32 clock pins showed approximately 512 kHz BCLK and 8 kHz WS. Neither raw I²S slot showed changing microphone data at 8, 16, 32 or 48 kHz. |
| `probe` and `bias` | Both ESP32 inputs followed the weak low, high, low sequence with clocks paused. Each detected five rising edges in the independent bias test and reproduced all 16,800 checked samples. Measurements at the microphone pads are still needed. |
| `self` and `demo --tone` | Each board listened while first its own speaker and then the peer speaker received the tone sequence. Each microphone captured zero of six bursts. Neither raw slot changed. The normal PTT path refused the constant signal. |
| `radio-tone` | Each ESP32 generated a three-second sequence locally. The receiver authenticated and acknowledged all eight fragments without retries. The encoded hashes matched and the receiver recovered all six bursts. Digital speaker data on GPIO47 matched 122,988 predicted rising edges on each receiver. |
| `check` | The electrical switch test, diagnostics, wrong-key rejection, retransmission and replay passed. Live capture failed, so the suite returned exit code 1. The prerecorded speech test deliberately withheld the last ACK. Each sender retried once and the peer played the clip once. The subsequent replay produced 94,724 GPIO47 rising edges per receiver. |

On the earlier December 12 build, `unattended` also verified delivery of prerecorded speech with both serial ports closed during radio transfer and playback. Both nodes remained USB powered. The final build added microphone diagnostics and a generated tone command.

## Selected measurements

The final application readback matched on both devices. SHA-256 of the installed application was `bc36d92850709db30c13683d3fc234dfdf9794800e4791be02cf1bed4dfccca2`. The bootloader, partition table, NVS and OTA metadata matched their respective backups. This digest identifies the tested binary. The host's default recording directory and offline tests were updated afterward.

The following lines come from the December 12 afternoon `check` run. Clock counters measure the ESP32 pads. A physical probe is still needed at U2.

```text
A PAD gpio=4 rises=10013 Hz=511807.4
A PAD gpio=6 rises=163 Hz=7994.9
A PAD gpio=38 rises=0 Hz=0.0
B PAD gpio=4 rises=10013 Hz=511781.2
B PAD gpio=6 rises=163 Hz=7990.2
B PAD gpio=38 rises=0 Hz=0.0
A BIAS CONTROL gpio=38 rises=5 pattern=010110100011101
A BIAS samples=24000 compared=16800 matches=16800 groups=15/15 follows_bias=1
B BIAS CONTROL gpio=38 rises=5 pattern=010110100011101
B BIAS samples=24000 compared=16800 matches=16800 groups=15/15 follows_bias=1
A PTT TEST gpio=39 idle=1 edges=1 OK main_loop=1
A INPUT CONSTANT TX BLOCKED
LIVE FAIL A constant input, no transmission
B PTT TEST gpio=39 idle=1 edges=1 OK main_loop=1
B INPUT CONSTANT TX BLOCKED
LIVE FAIL B constant input, no transmission
REJECT PASS wrong key, no delivery or playback
RETRY PASS skipped final ACK, one duplicate, one delivery, one playback
RETRY PASS skipped final ACK, one duplicate, one delivery, one playback
REPLAY PASS A retained clip, digital speaker output only
REPLAY PASS B retained clip, digital speaker output only
FAILED STAGES demo
```

The separate `radio-tone` run used a generated source. The first and second deliveries each carried 1,200 encoded bytes.

```text
A SOURCE GENERATED TONE
A LINK TX OK msg=1 fragments=8 acks=8 attempts=8 bytes=1200 sha256=3ba80a9f6e36fce95025c0d1d7e876a3cd734370eabd95f2c0eae5cf04fd4282
B LINK RX OK msg=1 fragments=8 authenticated=8 bytes=1200 sha256=3ba80a9f6e36fce95025c0d1d7e876a3cd734370eabd95f2c0eae5cf04fd4282
A MIC RAW gpio=38 rises=0 changed_L=00000000 changed_R=00000000
B DIN gpio=47 expected=122988 observed=122988 match=1 SD48 on=1 off=0 sd_ok=1
GENERATED TONE PASS A -> B 6/6 coded bursts
B SOURCE GENERATED TONE
B LINK TX OK msg=1 fragments=8 acks=8 attempts=8 bytes=1200 sha256=3ba80a9f6e36fce95025c0d1d7e876a3cd734370eabd95f2c0eae5cf04fd4282
A LINK RX OK msg=1 fragments=8 authenticated=8 bytes=1200 sha256=3ba80a9f6e36fce95025c0d1d7e876a3cd734370eabd95f2c0eae5cf04fd4282
B MIC RAW gpio=38 rises=0 changed_L=00000000 changed_R=00000000
A DIN gpio=47 expected=122988 observed=122988 match=1 SD48 on=1 off=0 sd_ok=1
GENERATED TONE PASS B -> A 6/6 coded bursts
```

## Next bench check

With power off, compare U2 against the guide, then check continuity from its SD pad through TP6 to the Heltec solder joint at J3 pin 11. Verify that the microphone VDD path reaches J3 pin 2. With power restored, measure VDD relative to U2 ground and check the clocks at the module. Use the [DC voltage probe procedure](README.md#hardware-checks-for-a-silent-recording) to compare weak input bias at the ESP32 and U2. An undriven input could reflect missing power, an open connection or a microphone fault. These counters alone cannot distinguish them.

After resolving capture, repeat `demo --tone` and `demo`, then confirm a physical PTT press and intelligible speech from the other speaker in each direction.
