# C5 three-second LoRa walkie-talkies

This standalone PlatformIO firmware runs on the two USB-powered Heltec V4.3 R2 boards installed in C5 carriers. The boards do the recording, Codec 2 conversion, encryption, radio transfer, authentication, decoding and speaker playback themselves. A trusted USB host supplies fresh session keys after reset. This target has its own bench console and leaves the main ESP-IDF lab image and dashboard protocol untouched.

**Bench status on 12 December 2026.** Both boards sent locally generated 3-second tones and prerecorded speech over LoRa. The receivers recovered all six tones, and the speaker data pins matched the decoded audio. Both live inputs returned 24,000 zero samples. The firmware blocks a constant recording and shows `MIC NO DATA`. Every PTT press uses the microphone. Audible speaker output and mechanical button travel still need independent confirmation.

See the [bench results](BENCH_RESULTS.md) for measurements and remaining acceptance checks. The [illustrated C5 assembly guide](../../local-node-homar/hardware/kicad/heltec_v4_audio_carrier/review/Assembly_Guide_C5.pdf) predates this firmware. Its PTT note applies to the original audio target. This target enables the soldered button on GPIO39.

## Use one PowerShell window

Open a terminal in this directory and close other serial monitors. Keep both matched LoRa antennas attached as described in the [C5 assembly guide](../../local-node-homar/hardware/kicad/heltec_v4_audio_carrier/ASSEMBLY_AND_BRINGUP.txt). The console identifies both boards by USB serial number and checks the role from the firmware. Port numbers can change.

```powershell
$python = "$env:USERPROFILE\.platformio\penv\Scripts\python.exe"
& $python .\bench.py status
& $python .\bench.py pair
```

Pair once after either board resets. This replaces both session keys and clears access to retained clips. Once both displays show `WAIT PTT`, the console can close. Press and release either PTT, then speak during `CAPTURE`. One press starts one fixed three-second message. Wait for playback to finish before replying. A held button does not repeat. `DELIVERED` means the peer acknowledged the authenticated fragments. The peer automatically plays the complete message and keeps its latest received recording in RAM.

To repeat only the last received message on board B, run `& $python .\bench.py replay --direction B` before pairing again. A power cycle clears the recording.

## Automated checks

Run `python -m unittest -v test_bench` here for the offline analyzer checks. The console and tests use Python 3 with pyserial. Test fixtures exercise the analysis only.

By default the console saves waveforms and logs in the Git-ignored `firmware/walkie/measurements/` directory even when launched from the repository root. If you specify `--output`, keep the files private and outside version control.

Run `& $python .\bench.py check` with the units near each other. The suite takes about one minute with silent inputs. It exercises both boards, plays test audio, and writes per-stage logs and WAV files under `measurements`. It continues after a live failure and exits nonzero if any stage fails. Each retry or reference test uses a separate session and replaces the saved demo clips.

| Command after `bench.py` | Evidence |
| --- | --- |
| `pads` | Reports the input-only startup tests, GPIO38 matrix selection and raw variation at 16 kHz and 8 kHz with the amplifier and radio inactive. |
| `probe --direction A` | Stops mic clocks on A for a low / high / low weak pull test at SD. Each phase lasts five seconds. Clocks resume automatically. |
| `self` | Each node plays tones on its own speaker while recording its own microphone. It writes WAV files and a score for each node. No radio transfer occurs. |
| `radio-tone` | The sender generates six alternating 750 and 1,250 Hz bursts on the ESP32. The board encodes and encrypts them and sends them over LoRa. USB supplies the command only. The receiver must recover all six bursts. The return microphone is assessed separately. |
| `button` | GPIO39 stays an input. A 12 ms pulse should be rejected and a 125 ms hold should trigger once. No switch is mechanically moved. |
| `diag` | Isolated startup, pad directions, independent clock and data samples, and both I²S slots at 8, 16, 32 and 48 kHz. Restores 8 kHz. |
| `bias` | Uses only the weak pull resistors during a three-second capture. `follows_bias=1` means the input followed every checked bias sample. No test pattern is transmitted. |
| `local --tone` | Each board listens while the peer plays alternating bursts. Saves raw microphone samples. |
| `demo` | Simulates the GPIO39 press through the normal main loop. A peer speaker provides the acoustic stimulus. Only the microphone recording can enter the sender codec. |
| `reference` | Sends a known speech clip to the transmitting board over USB. The receiver gets the message over LoRa. Checks the reassembled hash, digital output and acoustic return separately. |
| `unattended` | Uses prerecorded speech and closes both serial ports during transmission and playback. Reopens them to check counts and retrieve the decoded clip. |
| `reject` | Uses a deliberately different receive key and checks for failed authentication with no new delivery or playback. Restores pairing. |
| `retry` | Omits one final acknowledgment and checks one duplicate, one delivered clip and one playback. |
| `replay` | Checks the retained clip and speaker data without another radio transfer. |

Use `--direction A` for A to B or `--direction B` for B to A in audio transfers. Both directions run by default. For `replay`, the letter identifies the speaker. Use `reference --tone` for alternating 750 Hz and 1,250 Hz bursts, or pass `--source` with a three-second 8 kHz mono PCM16 WAV. The default [reference speech](../../local-node-lora-test-homar/input/source.wav) is scaled to a peak of 18,000 before transfer.

`analyze.py` compares signal levels and frequency-band envelopes in the test directory. The reference and decoded clips should track even though the codec is lossy. The return recording is acoustic evidence only if a working microphone captures it. Digital speaker checks count data edges at GPIO47 and verify the enable level at GPIO48. These measurements end at the ESP32 pads.

## Hardware checks for a silent recording

With power off and the USB connector toward the top, compare U2 to the [module photo](../../local-node-homar/hardware/kicad/heltec_v4_audio_carrier/sources/user-inmp441-dimension-image.png). The acoustic hole faces up. Left to right, the upper row is SCK, WS, L/R and the lower row is SD, VDD, GND.

Check supply voltage directly at U2. To trace microphone data using a meter, use DC volts with the black lead on board ground and the red lead on the microphone module's own SD solder pad. Run `& $python -u .\bench.py probe --direction A` for COM6 or substitute B for COM7. The console prints each five-second phase. A connected, released line should fall, rise, then fall as the weak pulls switch. Other loads can reduce the high voltage. Compare the pattern at J3 pin 11 and TP6 if it is absent at U2. A matching pattern verifies a DC path only. Power down before any resistance or continuity check.

Use `& $python -u .\bench.py self` for a same-board acoustic test, `demo --tone` for the peer speaker and microphone PTT test, and `radio-tone` for the separate generated radio signal. A failed microphone test exits with code 1 and preserves the capture and analysis. The `MIC RAW` fields count rising edges and bit changes in both full 32-bit slots. The `bias` control deliberately generates five rising edges when the input is completely undriven. That control never sends audio over LoRa.

With the board idle and powered over USB, reference the meter or scope to a board GND pad. Check directly at U2 as well as the test points. Never connect a scope ground clip to a speaker terminal.

| Signal | C5 location | Expected |
| --- | --- | --- |
| Microphone supply and channel | TP2 and U2 VDD, U2 L/R | About 3.3 V and 0 V respectively |
| Microphone SCK and WS | GPIO4 at TP4, GPIO6 at TP5 | 512 kHz and 8 kHz, 64 clocks per frame |
| Microphone data | U2 SD, TP6, J3 pin 11 at GPIO38 | Data during the low WS slot. Trigger on WS falling. |
| PTT | GPIO39 at TP11 | High released, low pressed |
| Amplifier supply and enable | TP3 and GPIO48 at TP10 | USB 5 V supply, SD low at idle and high during playback |
| Speaker I²S | GPIO40, GPIO41 and GPIO47 at TP7, TP8 and TP9 | 512 kHz BCLK, 8 kHz WS and changing DIN during playback |

If U2 SD is active but GPIO38 stays flat, compare TP6 with J3 pin 11. If U2 SD is flat, check the supply, clocks and six module labels at U2. Both boards can show the same symptom without sharing the same physical fault. See the [INMP441 timing and interface](https://product.tdk.com/system/files/dam/doc/product/sw_piezo/mic/mems-mic/data_sheet/inmp441.pdf#page=11) and the [C5 pin assignment](../../local-node-homar/hardware/kicad/heltec_v4_audio_carrier/heltec_pin_mapping.csv).

## Build and transport

Run `& "$env:USERPROFILE\.platformio\penv\Scripts\pio.exe" run -e carrier_c5` here. The tested environment is PlatformIO Espressif32 8.0.0, Arduino-ESP32 3.3.12, QSPI PSRAM and the 16 MB default partition layout. The console needs Python 3 and pyserial. The two expected base MACs are `8C:FD:49:B5:B7:8C` (A) and `44:1B:F6:6F:99:E4` (B). Preserve the board-specific flash backup and verify identity, partition map and active OTA slot before any future app-only update.

The microphone uses I²S0 and the amplifier uses I²S1, both with 32-bit stereo slots. Capture takes the top 16 bits of the left channel. Firmware removes clip DC, limits gain, and encodes 150 frames of 160 samples into 1,200 bytes. Seven fragments carry 160 bytes each and the final fragment carries 80 bytes. Each 40-byte header is authenticated with AES-128-GCM and a 16-byte tag. Acknowledgments also use authenticated headers. The eight-byte session ID and the sender's four-byte sequence form the nonce. Data and ACKs share a sequence counter within each direction, with a distinct key per direction. A retry reuses the exact sealed bytes. Only complete authenticated messages reach the decoder.

The radio uses 915 MHz, 500 kHz bandwidth, SF7, CR 4/5, a 16-symbol preamble and a 2 dBm SX1262 setting. This is a bench configuration. It does not measure radiated power or range. USB is a trusted lab interface that can supply keys and read clips. Keys stay in RAM. Logs and exported WAVs may contain private audio and are excluded from Git.

The target reuses the lab's [Codec 2 1.2.0 component and license notices](../lora_node/components/loralab_codec2/README.md), [Semtech SX126x driver and Clear BSD license](../lora_node/main/radio/vendor/README.md), display renderer, PTT debounce logic and RF header implementation. GPIO assignments come from the C5 carrier profile. The older generated PTT pin in the lab configuration is not used by this image.
