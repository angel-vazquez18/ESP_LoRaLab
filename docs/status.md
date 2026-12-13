# Consolidated implementation status

## Current engineering candidate

The in-scope software ledger covers **22/22 procedures and 76/76 case families**. The operator reports that both C5 nodes work. **0/22 procedures have full physical qualification**. SEC-02 is ready for authorized physical acquisition; its two-node results so far are software results. TIME-02 remains visible for reference and saved-evidence review. TIME-01 stays in scope.

The scope-change `make check` result is pending. The completed walkie-image regression below applies to its earlier candidate. See the [physical validation index](physical_validation/README.md) for the outstanding bench work.

## December 13 — Final report overhaul

The [final report draft](../Documentation/Final_Report/README.md) spans 118 pages
and 17 appendices. Appendix B opens with separate operating guides for the testbed
and the standalone walkie-talkies. The guides follow the controls at `584d84d` and `a600077`,
respectively. The previous-work comparison includes Project OWL's ClusterDuck
Protocol. Appendices M and N cover the development timeline and integration plan.

The report traces four hardware iterations, includes illustrated assembly guides
and estimates power, battery life and the materials cost for two radios.
The archived tests for those builds show successful prerecorded speech transfer
and constant samples on both PCB microphone inputs. The later operator report
below describes working microphones and speakers after resoldering. That
observation remains separate from the archived tests and formal qualification.

Appendix L evaluates the existing radio profile and an internal dipole for the
unmodified enclosure lid. The antenna proposal still requires physical and RF checks.
The reviewed grants retain their 20 cm condition. The report establishes no
handheld authorization or hardware qualification.
Section L.10 compares operating conditions in Germany, Ireland and the UK.
Figure 40 models a direct 869.525 MHz link and counts the airtime each radio
uses for voice packets and acknowledgments. This profile remains a proposal.

The deployment diagram in B.6 maps each build to the host and radios.
C.3 and C.4 trace a withheld acknowledgment and the bytes that identify a retry.
N.4 locates microphone faults, and O.1 separates modeled RF time, playback and
sender holdoff. The new diagrams use the pinned sources and add no device trials.

Appendix O maps the original 23 procedures. The current catalog retains TIME-02
for saved evidence and counts 22 procedures toward qualification.
The report distinguishes host trials from standalone timing and defines
the voice, security and measurement controls. A separate [independent review](../Documentation/Committee_Review/Committee_Review.pdf) identifies the evidence
still needed for each claim.

The LaTeX build resolved all references, and all 1,120 internal PDF links resolve.
The report folder includes editable
figures, a reviewed PDF and instructions for automatic preview in VS Code.
Section 9 proposes a smaller PCB with a switched 5 V boost converter for
battery-powered playback. Figure 8 in Section 9.3 shows how the radios could
pair without a computer and reconnect with fresh session keys after a reset.
The current firmware still requires USB pairing. Other proposals cover grip,
nylon 12 and polycarbonate trials, LoRa relays and GPS location reporting.
Acknowledgement, Result and Conclusion remain blank.

## December 13 — TIME-02 descoped by the operator

TIME-02 (calibrated one-way delay) needs shared 3.3 V pulse wiring and a timing instrument that this bench does not have, and the C5 carrier has no timing pins. The operator therefore descoped the whole procedure. `catalog.DESCOPED` keeps TIME-02 visible (catalog `descoped`, reason shown in the dashboard). The matrix preview blocks every case with the reason, matrix start and C5 reset recovery refuse it, and saved timing evidence review remains. The dormant TIME-02 code is retained. Its own test modules lift the gate through `time02_scope.py`, and the 321 TIME-02-related tests pass. A new public-API test checks the descoped gate. AGENTS.md and the project brief now say 22 in-scope procedures. With SEC-02 restored, software coverage is 22/22 in-scope procedures and 76/76 in-scope case families. Physical qualification remains open for all of them.

## December 13 — SEC-02 live C1/C2 execution restored; TIME-02 C3 blocked on hardware

SEC-02 had been held as saved-evidence review only. With the user's direction to finish the case families, the planner and start blocks were removed. SEC-02 now runs through the existing `fault_series` lab path: before control, then one fresh-session case with `tx_after_protect` `xor_byte` on a ciphertext (C1) or tag (C2) byte, then after control. Native two-node checks with the real control core, GCM and radio driver pass for C1 and C2 in both directions. Each asserts matched controls, confirmed mutated TX, a CRC-valid arrival with the mutated digest, an authentication-stage `authentication_failed` rejection, a changed digest, zero receiver deliveries and no keys in the wire record. Saved-review checks (39) still pass. Software coverage is now 22/23 procedures and 80/81 families. The C5 images on 99:E4 and B7:8C include `LAB_FAULTS`. No physical SEC-02 case was run.

TIME-02 C3 remains the one unimplemented family. It requires a physical missing or extra edge at B with an independent instrument receipt (`time02_pulse_intervention_v1`). The C5 carrier also has no assigned timing source or capture pins, since GPIO41 is amplifier WS, which blocks all TIME-02 cases on C5. Both need a wiring and instrument decision with Homar; no simulated intervention is credited.

## December 13 — operator report: microphones and speakers working, on and off the host

After the B7:8C pad diagnostic, the operator reported that both microphones and speakers work, both with the host connected and on non-host USB power. This is an attended operator observation. No new host capture or walkie log evidence was collected for it. The operator's fix was to unsolder the microphone module and resolder it with slightly looser contact, so it no longer sits tight against the carrier. That fits the earlier evidence: pressure-dependent capture, clocks present at the pads, SD never driven. Likely causes are mechanical stress on the INMP441 breakout's die joints, or module underside pads or vias touching the carrier. Design follow-up for Homar: mount U2 on a header or standoff with clearance, and add a silkscreen orientation/pin-1 mark. B7:8C was then restored to the normal walkie image `5f6ea636…` by one app-only write over `2859d6b0…`. The first connect failed before any write; it was reconciled and retried. The node enrolled idle, still paired (`b68c75d2…`), with OLED `ready`. Evidence: `local/hil/homar-c5-deploy-m9q1t87l/restore-walkie-v2-B78C/`. Hardware qualification is unchanged.

## December 13 — B7:8C microphone: ESP32 clocks present, SD never driven

The user reported that the microphone joints and power look good, but capture still read constant −4 (raw slots all ones). With the user's choice, B7:8C received a diagnostic image `2859d6b0cabece55f569035e91dd469390c5ffe395fd0f19351490bb01f5d1be`. It is identical to `5f6ea636…` plus `CONFIG_LORALAB_MIC_PIN_DIAGNOSTIC`, which enables input on the SCK/WS pads and burst-samples GPIO4/6/38 during capture. It was flashed as one app-only write; pairing was retained. Two 1 s captures each took 112,000 pad reads. SCK showed about 77,600 transitions and WS about 2,300, while SD showed 0 transitions and 0 low reads with the SD pull-up enabled. The ESP32 drives both microphone clocks, and the SD line is never pulled low. The fault therefore lies between the pads and the INMP441 die: module power or clock at the die, orientation, or a failed module. The next step is a swap with 99:E4's working module. The third node B7:80 is also reported silent; it has no captures recorded yet. Native tests for the extended progress struct passed (232). Evidence: `local/hil/homar-c5-deploy-m9q1t87l/mic-pin-diag-B78C/`.

## December 13 — third C5 node B7:80 installed with the walkie image

A third board, `8C:FD:49:B5:B7:80`, was found running an Arduino image (`arduino-lib-builder`, IDF 5.1.4, Arduino partition table `148b959c…`). The user identified it as a Heltec V4.3 on a C5 carrier and approved a full backup and install. Two complete 16 MiB reads matched (SHA-256 `d3b21c20d1fc92cd4161af9c7931cd968239c74490478f1633420fe4ee0ee206`) and are retained privately. Then the walkie USB-power-only bootloader, partition table and app (`5f6ea636…`) were written with hash verification. The Arduino NVS and otadata area 0x9000–0xFFFF was erased so the lora_node NVS initializes cleanly. The node enrolled as `esp-8cfd49b5b780`: board manifest `17f9ce73…`, `audio_io_homar_c5_v4`, walkie `unpaired`, OLED `ready`, idle. It then released ownership. The first two attempts stopped during the backup read, before any write, and were reconciled by a read-only ROM check. On native USB, changing esptool's baud rate broke bulk reads; the working run kept the default and read in 256 KiB chunks. No RF, recording or playback occurred. The battery must stay disconnected (USB-power-only image). Evidence: `local/hil/homar-c5-deploy-m9q1t87l/new-node-B780/`. The user later set B7:80 aside as not needed; its walkie image is unpaired, and its original Arduino backup remains with the evidence.

## December 13 — C5 USB-power-only playback for walkie off the computer

On a charger or power bank, a node heard nothing: the C5 driver refuses playback, and stops it mid-clip, unless a USB host is enumerated. The host link stands in for amplifier VBUS because GPIO48 high without VBUS backfeeds the amplifier. With the user's choice, the new `CONFIG_LORALAB_C5_USB_POWER_ONLY` option removes both host-link checks. It is valid only while the board is powered solely through USB-C with the battery disconnected, so running implies VBUS. The default image keeps the guard. A new native DMA variant checks that the default C5 still refuses playback without a host and that the option plays. The audio DMA and RX checks passed 68 tests. Build `5f6ea63694816d09eaf31892c221d937f6de900cd08e8dd445c826cb1372690c` (walkie-v1 config plus this option, zero warnings) was flashed on authorization to B7:8C, then 99:E4 once replugged, each as one app-only write over `e8a2690a…`. As before, each first esptool connect failed before any write; each was reconciled and retried once. Both enrolled idle, still paired (`b68c75d29df48e1f`, NVS unchanged), listening, with OLED `ready`. No RF, recording or playback was exercised by the host. Battery operation remains unsupported until a VBUS sense or separate amplifier supply is reviewed with Homar. Full `make check` on this final tree passed: 2,747 tests, 1 skipped, plus lint, frontend, contracts, repository and Codec 2 checks. Evidence: `local/hil/homar-c5-deploy-m9q1t87l/walkie-v2*/`.

## December 13 — standalone walkie-talkie mode (`walkie_v1`) on both C5 nodes

New optional firmware mode (`CONFIG_LORALAB_WALKIE`). Hold PTT to record up to 3 s; release sends Codec 2 voice to the paired node. The peer plays the message when it has every fragment. It works with USB unplugged. Frames use 917.0 MHz, SF7, 250 kHz, CR 4/5 and 14 dBm, each sealed with AES-128-GCM. The nonce is sender ID, NVS boot count and frame counter; the whole 40-byte header is AAD. Receivers reject replayed, tampered and foreign-key frames. Walkie pauses synchronously for any node operation, RF run, loaded session keys, clock or memory observation, and for 10 s after any non-read host command. It restores the host's radio settings and frees its clip buffers. Pairing (`walkie.pair`) stores a host-generated random key in the separate NVS namespace `walkie`. That key never enters records or API output, and `walkie.clear` erases it. Health carries a compact `resource_limits.walkie` marker, and `walkie.status` returns counters and last-message stats. The backend logs each new sent or heard message, the dashboard has a Walkie-talkie panel in the Voice workspace, and the CLI adds `walkie-status`, `walkie-pair` and `walkie-clear`. The OLED shows a walkie screen. See [walkie](walkie.md).

Verification: 5 native two-node checks (real control core, radio driver, Codec 2 and GCM) and 3 host/API/CLI checks, including a scan of every saved backend file for the key. Related focused suites passed 303 tests; lint, contracts, repository check and dashboard build/format passed. ESP-IDF 6.0.2 C5 build `e8a2690af99c68b8e63e849c26aaff13bb45af72871c818d018db714ae32f9a4` (walkie digest `5d55634a…`) had zero warnings and 47% app space free. On user authorization it was flashed to both nodes as one app-only write each over `a6154154…`. The first esptool connect to each node failed with serial noise before any write; each was reconciled unchanged and retried once successfully. Both enrolled idle with OLED `ready`. They were reconnected as A = B7:8C and B = 99:E4 and paired through the backend (pair ID `b68c75d29df48e1f`), and both report `listening`. No walkie transmission, recording or playback has been exercised by the host. Button-to-speaker operation, range and audio quality are physically unverified. Evidence: `local/hil/homar-c5-deploy-m9q1t87l/walkie-v1*/`.

## December 13 — push-to-talk voice to the other node; PTT and OLED images on both C5 nodes

Host: the secure voice workflow now accepts `trigger:"ptt"` with a microphone source. The sender capture uses the existing host-armed `ptt.arm` capture. The run shows stage `waiting_ptt` until a fresh press, then continues unchanged: Codec 2 encode, AES-128-GCM RF, receiver decode and playback. Preflight requires the sender's exact `ptt_io` capability. CLI `voice-start --ptt`; the Voice workspace gains a "Capture start" selector, an "Arm push-to-talk voice" action and a waiting-for-button notice. There is no browser-side re-arm loop. One arm sends one fixed-length 1–3 s clip. Three new native-fixture cases cover the PTT voice flow, PTT blockers and CLI routing.

Firmware: C5 images now enable `CONFIG_LORALAB_PTT` (GPIO39) and `CONFIG_LORALAB_OLED`. The first image `d138c46f…` and a power-sequencing variant `be676ebb…` both reported OLED `io_failed` on both boards. Root cause: the 5 ms I2C transaction timeout rounded to 0 ticks at `CONFIG_FREERTOS_HZ=100`, so ESP-IDF returned before every write completed. The timeout is now 20 ms, with a compile-time two-tick guard; the OLED policy digest is `7c966241…`. Setup now holds reset low while Vext ramps and waits 100 ms. Build `a615415484a7fb7b2b4c173090dbc44af6d59d59710c9648e6273662f12bf4de` (app `oled-r3`, same partition table, zero warnings) was flashed on user authorization to `esp-441bf66f99e4` and `esp-8cfd49b5b78c`, each as one app-only write over the previous step with all guards. The first esptool connect to 99:E4 failed with serial noise before any write in each of the three rounds; each was reconciled (unchanged build, idle, released) and retried once successfully. Both nodes enrolled idle with `ptt_capture_homar_c5_v2` and OLED `ready` (complete I2C frame acknowledged, not observed pixels). No RF, capture or playback occurred. Evidence: `local/hil/homar-c5-deploy-m9q1t87l/ptt-oled*/`. Button operation, screen content and PTT voice over the air remain physically unverified.

## December 13 — B7:8C microphone intermittent; pressure-sensitive fault

Three dashboard captures on B7:8C (v4 build `5c104440…`) gave three different line states within three minutes. `906a542f…` recorded signal (RMS 1,846, 29 clipped samples). `bb918147…` was all zero. `e4dac7c9…` was constant −4, which is SD undriven at the pull-up. The operator reported that pressing the mic sometimes restores capture and that resoldering did not help. The same firmware records speech on 99:E4 (`2c5d9de5…`, RMS 10,952), so the cause is a mechanical connection on B7:8C, not firmware or the testbed. Reading the states: all zero fits the module losing VDD while SD is clamped low. Constant −4 fits an open SD, or a floating L/R that moves the module's output to the right slot. Pressure sensitivity after resoldering points to a cracked joint under the MEMS package on the INMP441 breakout or a header/socket contact, more than to the carrier joints. 99:E4 also gave one constant −4 capture (`e4dac7c9…`, 10:52) before working ones. Next: swap the INMP441 modules between nodes to see whether the fault follows the module. Qualification unchanged.

## December 13 — second C5 node B7:8C flashed with gain-v4

On user authorization, `esp-8cfd49b5b78c` received one app-only write of the same v4 image as 99:E4 (`5c10444067b844b3670bdc463eaeb6a10b49d78ef1805de2cfbd65130f1cc837`). It replaced the C5 v2 RX0 comparison build `addf1dce…`, confirmed live by enrollment before the write. The current-app, ROM MAC, partition and built-in write hash guards passed, with no bootloader, partition or NVS change. The node enrolled idle, reporting `audio_io_homar_c5_v4`, and released ownership. This image also enables the TX32 and SD pull-up diagnostics that B7:8C did not have before. The node was disconnected from the backend, the backend was stopped for the window and restarted at loopback 8000. No playback, capture or RF occurred. The full `make check` for the v4 change passed. Evidence: `local/hil/homar-c5-deploy-m9q1t87l/gain-v4-B78C/`.

## December 13 — C5 microphone fault analysis (software and design review only)

Dashboard capture `50c1e036…` on v4 build `5c104440…` completed 24,000 samples. Both raw I2S slots were `0xFFFFFFFF` in every frame, and the PCM was constant −4 (−1 × the ×4 input gain). The flashed image includes the SD pull-up diagnostic, so SD sits at the pull-up level, undriven, as in every earlier C5 capture, including the legacy reference driver at 16 kHz. The firmware capture path (I2S1 master, Philips 32-bit stereo, 512 kHz BCLK, left slot, 4,800-sample warm-up) is identical to the V4.2 path that recorded speech, apart from pins. The testbed records that undriven line faithfully. The Heltec V4.3 schematic routes GPIO38 (`RX_GPS`) only to the unpopulated GNSS connector P3 and header JP5, and GPIO4/6 only to the header, with no pulls or loads. The carrier J3 map matches JP5.

Design finding: U2's orientation note "MIC / ACOUSTIC FACE UP" is only on F.Fab, and the footprint has no silkscreen pin labels or pin-1 marker. Correct assembly requires the module's label/port face up with SCK over the carrier SCK pad. Three of the four possible insertions leave the mic undriven or unpowered. A 180° rotation, or a chip-side-up flip about the long axis, fits the observed 0 (no pull) and all-ones (pull-up) readings. So does a correctly placed but non-working module. A chip-side-up flip about the short axis would ground the module's GND pin only through ESD clamps and would more likely read low with the pull-up. The earlier V4.2-bench captures do not establish that these modules work. Prior VDD/SCK/WS readings and continuity were not recorded against the module's printed pins. Next: verify the module's printed-pin continuity and orientation, then try a known-good INMP441 on flying leads. Qualification unchanged.

## December 13 — C5 full-scale output profile v4 (flashed on 99:E4)

Added `audio_io_homar_c5_v4`, with C5 output 1/1 (0 dB software attenuation) and capture still ×4 saturating. The host still admits installed v3 (`64f571e8…`, 1/2) and v2 (`83e24c8a…`, 1/8); both digests are pinned in tests. Legacy `audio_io_v1` is unchanged. Rationale: speech became intelligible only when normalized to about −6 dBFS, the v3 maximum. Full scale gives 6 dB more headroom for ordinary recordings. At 12 dB amplifier gain on 5 V, full-scale output can exceed a 1 W speaker; the replacement 3 W/8 Ω speakers are within rating. ESP-IDF 6.0.2 builds passed with zero warnings: the C5 deploy image `5c10444067b844b3670bdc463eaeb6a10b49d78ef1805de2cfbd65130f1cc837` (installed v3 sdkconfig, same partition table) and V4.2 audio (`audio_io_v1`). On user authorization, it was flashed to `esp-441bf66f99e4` as one app-only write over v3 `38d44651…`. The current-app, ROM MAC, partition and built-in write hash guards passed, with no bootloader, partition or NVS change. The node enrolled idle, reporting `audio_io_homar_c5_v4`, and released ownership. The backend was stopped for the window and restarted at loopback 8000. No playback, capture or RF occurred. Evidence: `local/hil/homar-c5-deploy-m9q1t87l/gain-v4/`.

## December 13 — first intelligible C5 speech playback (normalized WAV)

On 99:E4 build `38d44651…`, a derived copy of the unchanged `webcam-3s.wav` was played once. It was scaled 3.552× without clipping, to peak 32,000 and RMS 4,133, about −6 dBFS peak at the amplifier. The operator reported the speech as understandable. The same content at about −17 dBFS was inaudible earlier. Playback level was the dominant cause of the unheard and unintelligible C5 output. The earlier beep-like artifact did not recur on the fixed driver. A marginal connection remains suspected because of the intermittent tone at −9 dBFS. This is one attended host-source listening observation, not VOICE qualification. ESP microphone capture remains non-functional (undriven SD). Evidence: `local/hil/homar-c5-deploy-m9q1t87l/gain-v3-listening/webcam-wav-norm-r1/`.

## December 13 — repeated C5 tones: intermittent, then clearly audible at −6 dBFS

On 99:E4 build `38d44651…`, a 1 kHz tone was played as 15 back-to-back 3 s operations, four times. Every play completed 24,000 samples with zero underflows. During run r3 the board dropped off USB at cleanup. Artifact delete returned `ARTIFACT_NOT_FOUND` after the reset, and the bench was reconciled after reconnection on the same build, idle. At source peak 24,000 (about −9 dBFS at the amplifier) the operator heard intermittent output. At source peak 32,000 (about −6 dBFS, the v3 maximum for a sine) the operator heard it clearly. That jump is much larger than the +2.5 dB level change. Together with the intermittent result and the USB drop, it points to a marginal mechanical or power connection in the amplifier, speaker or USB path rather than gain alone. No meter readings were supplied. Speech intelligibility is untested at this level. No capture or RF occurred. Evidence: `local/hil/homar-c5-deploy-m9q1t87l/gain-v3-listening/`. Fixed three lint line-length errors in the new tests. Full `make check` now passes: 2,717 tests, lint, frontend, contracts and repo checks.

## December 13 — gain-v3 listening on 99:E4: faint tone, silent speech

On build `38d44651…` (`audio_io_homar_c5_v3`, output 1/2), one 3 s 1 kHz sine was played. Source peak was 24,000, about −9 dBFS at the amplifier. The same retained `webcam-3s.wav` followed (peak 9,008, about −17 dBFS). Both completed 24,000 samples with zero underflows, verified upload and confirmed cleanup. The operator reported the tone as faint or barely audible and heard nothing from the WAV. The V4.2 bench was clearly audible at about −21 dBFS with 6 dB gain at 3.3 V. The C5 path is therefore roughly 20 dB or more quieter than expected. Earlier pad readback confirmed correct I2S frames at the ESP32 pins, so the remaining loss is in the amplifier, carrier or speaker path. The software gain change does not compensate for it. The earlier beep-like artifact was not observed. No capture or RF occurred. Evidence: `local/hil/homar-c5-deploy-m9q1t87l/gain-v3-listening/`. Next: physical isolation of amplifier input pins, output voltage and speaker. Qualification unchanged.

## December 13 — C5 gain-v3 image flashed on 99:E4

User authorized the reflash. Device `esp-441bf66f99e4` received one app-only write of build `38d44651f07d0b4a96d56c94bf36004f82d1c9457484285a482962017413bfca` (app SHA-256 `cbf6cd02…`). The image carries the `audio_io_homar_c5_v3` gains and the integrated speaker DMA fixes. The installed TX32 SDK configuration was retained, with the new RX-task option off. ROM MAC, partition map and built-in write hash checks passed. No bootloader, partition or NVS change and no separate readback. The node enrolled idle on the new build, reporting v3, and released ownership.

Correction: the image replaced was not `41e29d56…` as recorded above. A live descriptor read showed `00cac9fb…` ("c5-unit-audio", `audio-unit-debug/integrated-pad`, with RX-task and TX pad diagnostics). Also, the earlier `41e29d56…` image had been built from the pre-fix driver (`esp32_audio.c` `1e93363d…`). The first attempt stopped at the current-app guard before any write. The bench was then reconciled after re-enrolling on the unchanged build. The Codex-launched backend was stopped for the window with user approval and restarted at loopback 8000. No playback, capture or RF occurred. Evidence: `local/hil/homar-c5-deploy-m9q1t87l/gain-v3/`. Next: authorized loud-tone and webcam-WAV listening. Qualification unchanged.

Test fixture fix: the native ctypes `AudioPort` mirror lacked `playback_start_error`, shifting every later `node_platform` field. Native nodes therefore appeared to lack radio and Codec 2, which broke the RF, codec and voice native suites (770 failures, 237 errors in `make check`). A repo copy with the gain change reverted reproduced the same failures.

## December 13 — C5 audio gain staging (software only, unflashed)

Audio evaluation found that every C5 playback was attenuated to inaudible levels. The fixed 1/8 output (−18 dB) combined with low-level sources: 800 Hz tones at peak 2,500 and the boosted webcam clip at RMS 1,164 reached the amplifier at roughly −40 to −47 dBFS. The V4.2 bench showed the same pattern: a low tone went unheard while peak 24,000 was clearly audible. Added versioned C5 profile `audio_io_homar_c5_v3`: output ÷2 (−6.0206 dB) and capture ×4 saturating (`signed_high_16_bits_gain_4_saturating`, +12.04 dB). Gains come from generated profile macros. Legacy `audio_io_v1` is byte-identical. The host still admits the installed `audio_io_homar_c5_v2` (digest unchanged, 1/8 output and unity input) until nodes are reflashed. Enrollment and current health must agree.

This does not explain the reported high-pitched tone from the exact webcam WAV, which still needs the authorized replay. It also does not address the C5 microphone's undriven SD line. The unverified U2 module orientation (a mirrored mount puts module SCK on the L/R ground pad) and a known-good INMP441 comparison remain the next physical checks. ESP-IDF 6.0.2 builds of C5 USB bench and V4.2 audio passed with zero warnings; the C5 image embeds the v3 strings. No flash, port access, playback or capture occurred. Qualification unchanged.

## December 13 — reviewed speaker fix and TX32 comparison flashed on99:E4

User renewed authorization to flash the reviewed candidate. Device `esp-441bf66f99e4` passed live installed-build/C5-profile/idle checks; backend and port ownership were released. Independently rehashed214 reviewed source inputs and both original matching16MiB factory backups. The C5 lab SDK configuration differs from installed4170f3ef… only by enabling the explicit32-bit TX diagnostic. One app-only write installed build `41e29d567b6b6f789777cbbdb42cf139f3c3736760efdb8850ba31c2e7b3d3d6`, appSHA-256 `64f3d1f0696dd757980a6551b75d2dafbe2635eb972e9a4f78ab652b2d6ff2af`. ROM MAC/old-app descriptor/partition guards and built-in write hash passed. No bootloader/partition/NVS update or separate flash readback. The board enrolled on the expected build, idle and unkeyed, then released ownership.

Backend restored at loopback8000, PID65340/session23399. No microphone capture, playback or RF occurred in this flash window; acoustic fidelity remains unverified. Other node unchanged. Exact source/config hashes, authorization and deployment receipts: `local/hil/homar-c5-deploy-m9q1t87l/speaker-fidelity/deployment-tx32/`. Next: authorized replay of the same retained private webcam WAV, with operator intelligibility assessment. Qualification unchanged.

## December 13 — speaker DMA and terminal-mute defects fixed in software

Operator confirmed exact `webcam-3s.wav` is clear on the Mac but becomes a high-pitched tone on C5 node99:E4. Reconstructed all47put/47get chunks from original wire evidence: CRCs, offsets, archive hash and all48,000PCM bytes match the WAV exactly. No container header is sent. User selected further software checks only; no physical operations occurred in this batch.

The deployed driver reproduced false success/zero underflows after a skipped DMA EOF. Independent review also reproduced retained stale buffers after a fault, no detection when callbacks cease, and controller stop→poll re-enabling GPIO48 after I2S deletion. Integrated the reviewed bounded fixes: completed-buffer order/size checks, SDK clearing before refill, atomic wrap-safe callback watchdog, and an enabled-channel guard on amplifier activation. Added a default-off C5 explicit32-bit DMA comparison retaining existing16-bit staging and identical wire slots/clocks/pins/gain. It is a diagnostic, not a proven acoustic repair. Existing root edits and private source snapshots remain intact.

Verification:36 real-driver DMA fixture cases passed independently;95 focused integrated checks passed with zero skips and one dependency warning; Ruff/format/whitespace passed. Final ESP-IDF6.0.2 ESP32-S3 builds passed for C5 default, C5 TX32 and V4.2, and the integrated root C5 source recompiled successfully. The default installedMacOS27SDK initially failed native linking; the successful run explicitly used installedMacOS26.5 and the failed log is retained. Full regression was not repeated for this isolated firmware change. The source and artifacts are uncommitted and unflashed; acoustic cause/fidelity and qualification remain unresolved. Evidence, exact patch78933a24…, source hashes, red/green results and build artifacts: `local/hil/homar-c5-deploy-m9q1t87l/speaker-fidelity/`. Next: separately authorized exact-WAV candidate comparison; instrument physical I2S if distortion remains.

## December 13 — host webcam-to-C5 speaker diagnostic, intelligibility failed

Operator requested a host-recorded clip to isolate ESP microphone capture from playback. MacBook built-in recording was all zero with lid closed, despite microphone permission/mute-off/input volume0.749; original private file retained. Operator explicitly chose1080P Pro Stream webcam microphone. Its private8kHz16-bit mono recording had nonzero samples (retained24,000-frame original peak563/RMS72.72). Playback copy applies documented16× digital gain without clipping (peak9008/RMS1163.56); original WAV/PCM remain unchanged. Both source/upload hashes and gain were independently checked without listening/transcription.

On sole connected node99:E4/build4170f3ef…, one3s800Hz tone and one3s webcam clip each completed verified upload and driver playback, with zero reported underflows and confirmed idle/disconnection cleanup. Operator reported no sound for the tone. For webcam playback, the initial “heard and understood” response was immediately corrected to audible beep-like output with no understood speech. Current assessment is audible output only, intelligibility failed; no speaker fidelity or qualification claim. No RF, flashing or ESP microphone capture occurred. Evidence: `local/hil/homar-c5-deploy-m9q1t87l/laptop-mic-speaker/`; recordings remain private. Next discriminating check is original webcam WAV on host before any further ESP playback.

## December 13 — operator pull-up captures: constant −1 with microphone connected

Operator confirmed the microphone was connected during dashboard captures `cbc154dd-069e-4815-b44a-90caafb515a6` and `ba9c384d-55f6-4d21-be27-3dee03a1d480` on the pull-up build. Both completed24,000 samples with peak1/RMS1, both raw OR masks0xFFFFFFFF,24,000 nonzero samples per raw slot, zero reported overflow and confirmed idle cleanup. Independent local WAV-byte inspection found every signed PCM sample exactly−1 in both files (PCM SHA-256 `9e42cb47c8874f4fd1a939da79541e5ca186aca364c186c428d060df0ad1f6af`). Thus near-silence represents constant samples, not captured speech. Raw OR masks alone do not prove every32-bit word all ones. The biased input now reads high compared with prior zero baseline, but microphone/clock/interface root cause remains unresolved. No new capture, playback or serial operation was initiated during analysis. Evidence: `pullup/operator-capture-analysis.json`. No qualification credit.

## December 13 — SD pull-up diagnostic flashed on C5 node99:E4

User authorized flashing. Prepared a separate dirty source snapshot on installed baseline `79d5168e4e21043f7a1d4409d26645a4464f0d37`, retaining input-only GPIO38 setup and I2S1. Exactly three of213 inputs changed (22 added lines); SDK configuration adds only the pull-up diagnostic. Build and independent source/ELF/artifact review passed. Installed app build `4170f3ef5158fe75006f17231d707ca3d75f8d6eb7d05f5187d8786dc9730887`, SHA-256 `4a99dca0d74a7160a63601395f8c6cf2ab7fea4832a667e3c6dd399ba017d6e8`, on device `esp-441bf66f99e4`. Live preflight and ROM MAC/installed-descriptor/partition guards passed; both original device-matched factory backup hashes were rechecked privately. One app-slot write passed built-in hash verification; no separate readback, bootloader/partition/NVS update, recording, RF or playback. New build enrolled idle and released ownership. NodeB7:8C remains unchanged.

Backend restored at loopback8000, PID13181/session20866. Evidence, exact dirty input hashes and deployment receipts: `local/hil/homar-c5-deploy-m9q1t87l/microphone-analysis/pullup/deployment-bundle/` and `pullup/deployment/`. Flash scope completed; microphone comparison remains pending and receives no qualification credit.

## December 13 — opt-in C5 microphone SD pull-up diagnostic prepared

Added default-off `LORALAB_MIC_SD_PULLUP_DIAGNOSTIC` and a separate defaults overlay. Capture enables the SD pull-up immediately after standard-I2S initialization and releases it during cleanup, including setup failure and cancellation. Integrated RX1 and all existing pins/format/warmup remain unchanged. ESP-IDF 6.0.2 C5 build and final incremental build passed; 15 existing electrical-profile tests and scoped whitespace checks passed. Independent source/compiled-ELF review accepted setup and teardown order. Earlier Python-environment and sandbox-process-inspection build failures are retained. No flash, port access or capture occurred.

Candidate, hashes, build logs and bounded comparison guidance: `local/hil/homar-c5-deploy-m9q1t87l/microphone-analysis/pullup/`. A deployment must preserve the chosen device's RX0 or input-only diagnostic baseline to isolate the pull-up variable. Raw slot OR=all ones is not proof that every sample is all ones; weak pull-up settling can make the unused slot inconclusive. Previous partial task-reader work remains preserved and held. Coverage and qualification unchanged.

Updated December 12, 2026. The host is now physical-only by user decision, replacing
the earlier simulation-first direction. All 23 CDR procedures, including voice,
remain required. See the [checklist](experiment_implementation_checklist.md).

## December 13 — RX-controller comparison, negative result

The operator approved one USB-only app update and one private three-second capture on `esp-8cfd49b5b78c` (B7:8C). The isolated clean release `4ce636dfa209c0940ee89bb8a9b15c4faf8a61e3`, build `addf1dcedbb47b10637c072b0e8f4e53aee2fb6bdc14a892c3f3f8207c65d5d5`, changes only C5 RX1 to RX0 relative to its original 0189 build. Pins, clocks, slots, format, warmup and legacy RX1 are unchanged. This node does not include the separate input-only patch tested on99:E4. Software build and independent review passed; the clean release preserves all213 reviewed input records. The app-only write used short ROM identity/partition checks and built-in write verification, with existing backups retained and no separate full-flash readback.

Capture `53b94723-2de1-416b-91b3-6cfde4f47d73` completed24,000samples/48,000bytes, but PCM and both raw slots remained all zero. The controller change did not restore microphone data. Independent evidence review confirmed identities, all six release artifact hashes, private WAV hash and cleanup. Signal assessment remains inconclusive; neither firmware nor module failure is proven. A backup-note correction records that inherited interrupted-read wording belongs to the earlier99:E4 packet; this RX0 window did not attempt a fresh app-slot backup. All original records remain preserved.

No RF or playback occurred. The single approved write/capture scope is consumed and closed; USB ownership is released. Backend PID60772/session32894 remains running. The other node99:E4 keeps its input-only diagnostic build. Evidence is `local/hil/homar-c5-deploy-m9q1t87l/microphone-analysis/rx0-attended/summary.json`, `independent-evidence-review.json`, correction and metadata `SHA256SUMS`. Private audio/backup bytes remain outside the index. Main integrated firmware/source and qualification counts are unchanged:21/23 implementations,78/81 families,0/23 physically qualified. Next meaningful physical comparison requires a known-good microphone/interface or a separately bounded reference-driver test.

## December 12 — attended microphone input-only diagnostic, negative result

The operator reported microphone VDD approximately 3.3 V, SCK 512 kHz with a 3.08 V high level, WS 8 kHz with a 3.03 V high level, and visually near-zero low levels. SD remained flat at TP6 and the module pad. Unpowered SD–GND showed OL; SD→GPIO38, SCK→GPIO4 and WS→GPIO6 all had continuity. No calibrated scope traces were retained.

A separately approved 15-minute USB-only diagnostic on `esp-441bf66f99e4` installed one app-only update from isolated local commit `79d5168e4e21043f7a1d4409d26645a4464f0d37`, build `1fd07f09f01319fb486da20bd02e69fa1ec1d03ebfbd44ada601bb735ba21ff8`. Only C5 microphone GPIO38 pad normalization changed; pins, I2S1, clock, format and warmup stayed unchanged. The ESP-IDF v6.0.2 build and independent source review passed. All 213 release inputs match the reviewed candidate. Main integrated source and the other node remain unchanged. Nothing was published.

The initial fresh app-backup read was interrupted before any write. Its log, the original verified factory backups and prior app image remain private. A recovery using short ROM identity/partition checks wrote once with built-in verification and no separate post-write/full-flash readback, as requested. New-build enrollment, idle/unkeyed state and port release were confirmed. Separate physical flash contents were not independently read back.

The single diagnostic capture `d4779d3a-9a3a-4801-8b13-726a38c2af39` completed 24,000 samples / 48,000 bytes but remained all zero, including both raw I2S slots. Independent evidence review confirmed matching identities, artifact hashes, WAV hash and cleanup. The signal assessment remains inconclusive; this is neither a confirmed fix nor proof of a defective microphone. No RF or playback occurred. The authorized scope is consumed and closed; the USB port is released. Backend PID 34647 / session 82170 remains running.

Evidence is in `local/hil/homar-c5-deploy-m9q1t87l/microphone-analysis/input-only-attended/summary.json`, `independent-evidence-review.json` and metadata `SHA256SUMS`. Private audio and backup bytes are excluded from the index. The next discriminating physical test is a known-good microphone/interface comparison or independent module enable/data isolation under new bounded authorization. Software coverage remains 21/23 and 78/81; full physical qualification remains 0/23.

## December 12 — new Homar PCB nodes provisioned and local speaker smoke

The operator reported two HTIT-WB32LAF V4.3 boards on Homar C5 assemblies, with batteries disconnected, and authorized firmware installation followed by one local speaker tone per node. Both received the clean isolated firmware snapshot `12abda636473b6ff4d5870b86945e99d8bb29c42`, profile `homar-c5-lab`, build ID `0189c974ba7a4c5d46aa5887391cd62577b16c391c350130d758aff021397dcb`. The integrated working checkout and its existing edits remain intact; nothing was pushed. Timing remains disabled without approved pins/preset.

New identities are A `esp-8cfd49b5b78c` and B `esp-441bf66f99e4`. Each has two matching private 16 MiB factory backups. ROM writes completed with built-in image hash checks. Independent readback attempts suffered serial-stream interruptions; the operator explicitly waived further separate flash readback. This limitation and every failed attempt remain retained. Initial provisioning replaced the factory OTA boot/application map; retired OTA metadata may be reused by the new NVS allocation during normal boot. Private full images preserve original bytes.

The existing backend then uploaded the same hashed 800 Hz, one-second PCM tone to each node and completed one speaker operation each: 8,000 samples, DMA complete, zero reported underflows and confirmed runner cleanup. Operator listening is pending; driver completion does not establish audible output or full VOICE qualification. No RF or microphone capture occurred. Both USB ports were released; the backend remains running at loopback port 8000, session `34328`, PID `56093`. Private deployment evidence is `local/hil/homar-c5-deploy-m9q1t87l/`, with `provisioning-summary.json` and `evidence-SHA256SUMS`; flash backups are excluded from the metadata index. Software coverage remains 21/23 and 78/81; full physical qualification remains 0/23.


Speaker follow-up: operator reported speakers disconnected during the first tone. Original evidence is unchanged and receives no acoustic credit. An already-started one-second repeat completed, followed by the requested three-second tone on each node (24,000 samples, DMA complete, zero reported underflows, runner cleanup confirmed). Listening remains pending; both ports released. Evidence: `local/hil/homar-c5-deploy-m9q1t87l/speaker-smoke-three-seconds/summary.json`; session23587. No RF/microphone use or full qualification credit.


Speaker listening outcome: operator reports no audible output after the three-second tones and replacement speakers rated3W/8ohm. Stored as a failed acoustic observation; original DMA-completion records unchanged, pre-listening summary/index preserved. No new physical operation or qualification credit. Next: confirm amplifier OUT+/OUT− wiring and obtain discriminating amplifier-power/enable/I2S observations.

## December 12 — final software closure candidate (21/23, 78/81)

Independent review now accepts MODEL-01 C3 and VOICE-03 C2, bringing complete software implementations, live host paths and dashboard workflows to **21/23**, with **78/81 case families**, three generic campaigns and **0/23 physical qualification**. Current progress and evidence references are in `local/sync-20261209/execution-readiness/final-node-integration/procedure-progress.json`; prior release ledgers and their original checksum indices remain unchanged.

VOICE-03 has an actual owned receiver-demand reader, original sender-origin schedule, bounded terminal journal, independent actual slot hashes and V3 activation-chain replay. Both native directions independently verified the fixed schedule's 19 underflows alongside 20 eventual deliveries and a separate 3,200 bit/s application-delivery window. These are software-fixture findings, not physical performance. Archive occupancy is explicitly retained published/unconsumed storage, including expired demands. Missing independent demand remains inconclusive; peer/clock failure preserves surviving receiver records. MODEL-01 reuses the existing controlled-retry runner with original bracketing controls; signed independent timing is still required for assessed physical results.

The two remaining incomplete procedures are SEC-02 (live acquisition unavailable under the execution safeguard; attended sealed saved-evidence review/export is supported) and TIME-02 C3 (no production independent pulse-intervention controller for an identified instrument). C5 timing pins and condition-specific calibration also require Homar and instrument review. Supplemental generated loaded TIME-02 invalidity cases remain unsupported and uncredited. No fixture, imported record or inferred pulse substitutes for a live missing/extra pulse observation.

The final applicable regression is pending against the integrated candidate, with all 138 historical excluded IDs enforced. C5 managed preset-bound compilation and targeted compatibility checks passed. All physical work is deferred; the compile-only clock preset is not approved wiring or a deployment candidate. The first failed native consumer attempt retains a failure log/readback hashes, but its transient raw files are unavailable; it is excluded from acceptance. Successful originals and all earlier physical evidence remain retained. See `final-node-integration/closure-review/REVIEW.md` and the physical guide index.

## December 12 — final-node reviewed integration checkpoint

Software-only work has increased independently accepted coverage to **19/23 complete implementations, live host paths and dashboard workflows, with 76/81 case families**. Three generic campaign workflows remain complete; physical qualification is **0/23**. The current procedure ledger is `local/sync-20261209/execution-readiness/final-node-integration/procedure-progress.json`; the previous 15/23, 69/81 ledger is retained byte-for-byte under `final-node-integration/previous-ledger/`. The 81-family requirement and all 23 procedures are preserved. The final combined-source regression is pending.

Independent review accepted PKT-02 C3/C4, PKT-03 C3, SEC-03 C1/C2, VOICE-04 C3 and the fixed processing workload for TIME-02 C2. It independently ran all 18 timed microphone slots and six reference-upload paths, checked activation chains and original evidence hashes, and accepted the C5 carrier-policy, historical audio-profile and symmetric timeout-custody repairs. Details and exact source identities are in `local/sync-20261209/execution-readiness/final-node-integration/review-final/REVIEW.md`. GitHub implementation issues #49, #96, #101 and #106 and their Project cards were completed under the user’s reconciliation authorization. No commit, push or merge occurred, and the source remains an uncommitted integrated candidate. Physical qualification issues stay open.

VOICE-03’s actual independent receiver reader and MODEL-01’s matched original control handoff are being integrated and verified separately. TIME-02 still lacks a production C3 instrument-intervention provider; generated supplemental loaded invalidity variants are not credited. SEC-02 has a checked attended saved-evidence import/review/export, while live acquisition remains unavailable following an execution safeguard. Hardware is deferred until Homar’s final nodes are available. C5 battery-disconnected USB-only power and unassigned timing pins remain explicit prerequisites; GPIO41 belongs to amplifier LRCLK. Final-node guide corrections are under `docs/physical_validation/`. No fixture result qualifies physical hardware.

## December 12 — Homar C5 software integration

Physical validation is deferred by user instruction until Homar's final nodes
are available. The two earlier voice attempts and all USB/RF evidence remain
private and unchanged. The first A→B clip delivered exact protected encoded
bytes and played, but was heard as unintelligible. The separately requested
fresh capture also completed transport/playback; its listening gate expired
without a result. Both runs verified idle cleanup and released ports.

An opt-in Homar C5/V4.3 R2 profile now follows the carrier CAD: microphone
GPIO4/6/38, amplifier GPIO40/41/47, active-high shutdown GPIO48 with external
1 kΩ pulldown, USB VBUS amplifier supply, GAIN to GND (12 dB), and PTT39.
Legacy V4.2 defaults and existing audio/PTT fingerprints are preserved.
Versioned C5 audio/PTT supplements gate host commands and retain actual job
fingerprints. Shutdown sequencing and native-USB playback guards are implemented;
these do not prove rail safety or support battery playback/hot-unplug. Timing
pins remain unassigned; C5 amplifier WS occupies the old GPIO41 pulse proposal.
See [hardware compatibility](tasks/final-hardware-compatibility.md).

Three isolated ESP-IDF builds passed: C5 USB playback, C5 capture/PTT/OLED,
and legacy V4.2 audio. The firmware worker ran 179 native checks with zero
skips. Focused host audio/PTT/voice checks passed 78 tests, and the audio
qualification helper passed 22. Generated legacy schemas still match their
original fingerprints. Integrated review and final regression remain pending.

The dashboard worker verified exact timing/voice/model and linked-evidence
controls in three isolated WebKit fixtures, alongside production build and
formatting checks. PKT-02 duplicate/reorder cohorts retain 48 passing authored
slots and 480 linked child archives, plus the initial inconclusive attempt.
That fixture exposed a terminal-summary timeout path retaining a committed
source artifact; correction and nested export integration are still pending.
No affected family is counted complete merely from the successful rerun.

[Physical validation guides](physical_validation/README.md) retain all 23
procedures and distinct outstanding studies. Implementation totals remain
15/23 and 69/81 families until current integration and independent review
support a change. Full physical qualification remains 0/23.

## December 12 — Physical matched SEC-04 study

The attended matched run stopped during B's second 16-byte repetition
when its cumulative telemetry-drop count increased from zero to one.
It retained 14 diagnostic exports and all partial control/recovery
observations. Both devices remained idle and unkeyed on their original
boots, with zero diagnostic reservations and allocation failures.
The backend released both USB endpoints before the approved deadline
and preserved quarantine for the failed closeout assertion.

Independent review found the observed node A internal heap did not
return to the sealed pre-active envelope after its completed cases.
Full SEC-04 qualification remains open. Original evidence and the
earlier 96,000 timed operations are preserved. Angel approved bounded
USB reconciliation and one intentional reset per device followed by
fresh enrollment/build checks, 30 seconds idle and cleanup before the
already approved MEM-01 codec window. Fresh-boot recovery passed on December 12: Angel pressed each RST once,
then exact identities/build, 30 seconds of idle observations, zero drop counters
and released ownership were independently verified. The separately approved
MEM-01 C3 codec study completed all 12 authored encode/decode cases with
passing assessments and verified idle cleanup and released USB ownership.
Independent verification matched all 79 acquired files and 7,953 memory samples.
This codec subset does not
qualify the full MEM-01 procedure.

## December 11 — Retained model evidence and next memory scope

VOICE-04's host can mount a reviewed paired clock provider for an
authored microphone case. The protected session opens before capture.
Both clocks stay associated with the same child through protected
transport, verified RF key retirement and receiver playback. Clock
Stop precedes session close, and the study export retains the original
partial clock custody after Stop. A stale timed readiness selection
blocks the start. Native lifecycle checks and a Firefox dashboard
fixture passed. The timed microphone result still needs verified
paired mapping coverage, an approved installed provider and actual
physical audio observations.

MODEL-01's ordinary signed timing review now reopens the original source
and recovered payloads, verifies equality and the retained fingerprints,
and reports the current verified member count beside the recorded case
assessment. All 360 ordinary signed members in 36 retained cases
reverified. An isolated damaged copy lost one verified member while its
stored assessment was preserved. Controlled-retry cases still need
independently signed timing and the original matched controls.

The next attended MEM-01 local subset is the authored C3 encode and
decode cases, three repetitions on each board. It uses the fixed silent
PCM fixture, one stage observer per case and two verified idle native
USB connections. The subset remains a proposed physical scope.

## December 11 — Clock installation receipts and managed idle-memory checks

Negotiated TIME-02 clock installs now return the node-local commit
tick and previous mapping identity. The host verifies the original
correlated reply, orders the receipts through each role's mapping
chain, and binds both lookups to the retained custody. Legacy command
replies and archives keep their existing encoding. The dashboard
can show retained voice mapping handoff evidence when a cross-node
delay is unavailable. A reviewed provider and independently verified
paired coverage across capture, RF transport and playback remain
necessary for a calibrated VOICE-04 result. Installed firmware and
board profiles are unchanged.

The managed MEM-01 C1 programmatic path bounds a USB-only acquisition
to three 30-second idle observations per named node. It retains the
original memory observer IDs and verifies cleanup and connection
identity. The separately authorized window completed all six cases.
Each case retained 301 raw samples, covered all 30 one-second slots,
and verified zero dropped or missed samples and confirmed cleanup.
Both native USB ports were released. Other MEM-01 groups remain
physically open. The SEC-04 matched baseline and calibrated RF
investigation use separate prerequisites and approval blocks.

## December 11 — Managed hardware and voice instrumentation

The designated V4.2 boards passed the renewed three-cycle serial diagnostic
and 30-second idle check on the recorded installed build. All four
protected 64-byte crossover cases delivered exact bytes on their first
attempt. Both paired RSSI differences were 86 dB. The comparison needs an
independent calibrated reference to distinguish transmitter, receiver and
readout causes. See the [RF worksheet](tasks/rf-directional-diagnosis.md).

The separate managed SEC-04 USB-only matrix completed all 24 cases on the
same installed build. The retained exports contain 96,000 timed operations
and 96 separate distributions. Both managed runs verified idle and
released USB ownership and port 8000. SEC-04 timing and diagnostic cleanup
passed. Full memory recovery remains unverified. Final available internal
heap was 976 bytes below the initial reading on A and 972 bytes below on B.
The retained observations do not identify the allocator owner. SEC-04 full
qualification remains open.

The managed SEC-04 programmatic action reserves one exact USB-only matrix.
The current host gates each case on the live managed lease and deadline
and requires explicit unkeyed idle and linked diagnostic cleanup.
The hardware run used the preceding tested managed action. The
subsequent lease and cleanup refinements passed focused software checks.

MODEL-01 saved review distinguishes verified signed timing from missing or
invalid original control custody for each retry. The clock controller now
records the exact serialized local mapping installation tick and predecessor
for each accepted map. VOICE-04 needs versioned acknowledgements and a
trusted owner spanning capture through playback. The independent VOICE-03
receiver reader is retained as a tested firmware slice awaiting live
scheduling, capability readback, and verified clock ownership.

## December 11 — Reset recovery and terminal evidence

TIME-02 C5 now saves a calibrated pre-reset control before prompting the
operator. The original run preserves the decoder failure and the surviving
peer's clock and RF fence. Explicit enrollment of the same board on a new
boot, plus the original IF-01 proof, gates a fresh protected session. The
dashboard links the two stages and exposes the eight invalidated one-way
members and the verified fresh control. All 12 normal-load native cases
passed across reset roles, directions and repetitions. The current ledger
records 15/23 complete procedures and 69/81 complete case families. Physical
qualification remains 0/23 and needs the approved clock fixture, provider
and attended reset window.

VOICE-04 retains and re-verifies node-local capture and playback endpoints
in saved microphone runs. A capture-only Stop keeps its original capture
evidence and leaves playback and one-way timing unavailable. Normal-rate
continuous calibration across the audio stages remains open.

MODEL-01 checks archived controlled retries against original payload and
wire bytes, matched controls and signed timing. Sixty retained retries
across six historical cases had no matching signed timing and no paired
controls. The saved passive verdict remains inconclusive. The four
dashboard formatting failures were resolved. No physical qualification
changed.

## December 11 — Coordinated timing and assessment continuation

TIME-02 C4 completed the six authored normal-load software cases
through the numbered radio path and selected-case evidence export. One
protected session spans the ten members. Both timing intervals were
verified for members 1 and 10. Members 2–9 retained matched RF
observations with one-way timing excluded, and the original expired
epoch and fresh capture were verified independently. A stale-capture
control stayed inconclusive and cleaned up. C3 software now verifies both
missing- and extra-pulse recovery from native inputs. A board-specific
instrument provider is still needed to execute C3 on the bench. C2 and C5
remain open. Loaded recovery needs the C2 load authority.

VOICE-03 can replay a trusted saved receiver-window receipt from the
original wire and an independently retained verified clock epoch.
An in-process clock owner now pins live fixed-source terminal evidence
and fences both clocks before radio teardown. Native fixture replay
recovered 19 in-window deliveries out of 20 eventual deliveries at
3,200 bit/s. Three deliveries during handoffs had provable in-window
order on the receiver's own clock and no cross-clock timestamps. The
original receipt still replays unchanged. The stock process needs a
trusted board-specific provider, and the independent consumer-demand
case remains open. VOICE-04 still needs continuous calibration across
capture and receiver playback, plus authorized physical listening.

MODEL-01 persists the ordinary C3 case verdict after the signed host
and sender evidence settles. Tests exercised a pass, a definite budget
discrepancy and a missing member. The controlled-retry evidence still
lacks current independent timing custody and exact linked controls.

SEC-02 exposes saved-case review with no matrix Start. Ordinary protected
positive controls and the original retained receiving evidence have
separate roles. See the [attended evidence guide](tasks/sec02-attended-evidence.md).

Implementation coverage is 15 of 23 complete procedures, live host
paths and dashboard workflows, with 68 of 81 case families complete for
the authored baseline. Full physical qualification remains 0 of 23.

The attended December 11 protected-data window verified one exact 64-byte
transfer in each direction using AES-GCM at 915 MHz, SF7, BW125 kHz, CR 4/5
and +2 dBm. Both reached idle after one DATA attempt and the operator
disconnected both nodes. The independent readback verified the two original
private archives. The receiver reported −102 dBm A→B and −17 dBm B→A.
The 85 dB directional difference is unresolved. The two results are bounded
physical positive controls; the full qualification count remains unchanged.

## December 11 — RF clock and saved rejection verification

TIME-02 C1 completed all six authored native software cohorts. Each
protected session carried 100 numbered members. Verified installed
clock fits covered both receive phases for all 600 members, and
independent archive replay reproduced every result. A separate Stop
case retained member 1 and cancelled member 2 before RF preparation.
The previous partial capture remains in the evidence with zero final
timing credit. C1 still needs approved wiring, instrument bounds and
physical qualification. C2–C5 remain open.

The SEC-02 dashboard can review saved rejection evidence and include
the same report in a selected-case ZIP. It checks the receiver's
observations, the before and after controls, and the original wire and
manifest digests. Missing or unsupported original archives produce an
inconclusive result. The software fixture used inert saved records.
The two live case families remain open.

MODEL-01 C3 accepts independently signed timing declarations after
enrollment supplies the actual connection identities. Native software
verification exercised admission, revocation, retained authority and
saved dashboard results. A Stop during private admission prevents RF
dispatch. Existing verified acquisitions retain their original authority
for replay. Real independent prediction and calibration records and the
full authored software case set remain open.

TIME-02 C4 can verify the retired clock fit from the original expired
epoch, its terminal pages and the independently retained receipts.
Native software fixtures verified natural mapping age and rejected
uncertainty-limited expiry. The live recovery sequence still needs
fresh-arm ordering, proof of no valid map for the eight dependent
members, and a calibrated recovery control.

Implementation coverage is 15 of 23 complete procedures, live host
paths and dashboard workflows, with 67 of 81 case families complete.
Three generic campaign workflows are complete. Physical qualification
remains 0 of 23.

## December 11 — Software-first prequalification

TIME-02 C1 now connects the normal protected numbered radio owner to a
privately prepared clock supervisor. Both role bindings and applied
settings are confirmed before the first member. Original child data and
wire events are checkpointed before RF disposal. The clock fence settles
before either RF cleanup path and final clock credit comes from replay
of the stopped verified archive. The dashboard shows the paired-phase
count and excluded members. The joined native workload delivers all 100
members, but the timing assessment remains inconclusive across clock
installation gaps. Actual timing-enabled hardware and instrument custody
are still required.

A trusted local MODEL-01 C3 provider now pins the two independent origins,
records committed selection before acquisition, and binds terminal capture
to each original saved child's wire. Real independent prediction and
calibration registrations remain pending. VOICE-04 saved review can
diagnose mapping handoffs from the independently retained ACK digest
while preserving the original timing exclusion. VOICE-03 still requires
the trusted receiver-window observation.

The attended USB diagnostic passed three cycles on both boards after an
operator-confirmed role correction. It establishes partial IF-01 evidence.
The implementation totals remain 15/23 and 66/81 case families. Full
physical qualification is pending for every procedure.

## December 11 — Trusted timing and voice evidence

TIME-02 can accept a privately prepared C1 capture through the procedure
service. It verifies the owned protected session and current clock epoch,
retains observer custody and preserves partial capture evidence on
cancellation or failed cleanup. The dashboard shows verified and partial
capture receipts and exports the selected case. The standard backend still
requires an installed trusted supervisor, reviewed wiring and instrument
inputs. C2 also needs authenticated load evidence for the active epoch.
The authored 100-observation RF cohorts and attended C3–C5 cases remain open.

VOICE-04 review and export report capture-to-playback timing and uncertainty
for an exact microphone case only when its original audio endpoints match
verified TIME-02 custody. Missing or unreadable custody leaves timing
unavailable and retains local stages and listening evidence. A native
normal-rate fixture showed that verified coverage breaks across current
mapping replacements. That gap still prevents a calibrated result for the
prescribed three-second capture. VOICE-03 saved window review verifies the
uploaded archive and preserves numerical delivery bounds. Assessment credit
requires an independently retained receiver-window receipt.

MODEL-01 C3 reads preacquisition declarations and original host timing
through a trusted local provider. The dashboard reports separate nominal
agreement and worst-case budget checks and exports a selected case receipt.
Without authenticated prediction, calibration and original capture from a
configured provider, C3 remains inconclusive. C2 retains its existing path.

Coverage remains 15 of 23 complete implementations, live host paths and
dashboard workflows, 66 of 81 complete case families, three complete
campaign workflows and no fully qualified physical procedures.

## December 11 — Procedure closure follow-up

MEM-01 now has all five software-verified case families. The C2 native
matrix completed all 36 authored cases, with independent source and
recovered bytes, 72 role observations and at least 300 samples after
confirmed cleanup in every observation. The C5 native matrix verified
all 12 cancellation and failure recovery cases on the original pair,
then verified fresh 64-byte delivery. The dashboard inspects each role's
observations, bounds, and archived evidence. The named campaign compiles
96 cases in 22 bounded batches. Nine native representative cases across
all five families and a separate Stop verified dispatch and export.
The full campaign and physical qualification remain open.

MEM-01 C3 now verifies distinct encode and decode commands, measures
stage memory from the pre-allocation baseline, and compares samples
taken after confirmed cleanup with the original idle recovery bounds.
All 36 authored cases passed with 30-second observation windows in the
native fixture. Their 36 case ZIPs and 48 observer exports verified.
The dashboard shows the retained heap and named-buffer observations by
role and stage. Shorter transient peaks remain unavailable.

The VOICE-04 software fixture executed all 36 reference and microphone
acquisitions. Listening review now requires verified encoded bytes and a
protected radio child on both original node connections. The dashboard
shows distinct host and sender-local RF intervals and receiver-local
reassembly. The same 18 reference slots passed in a second configuration.
Actual listening and calibrated capture-to-playback timing are pending.

TIME-02 excludes receiving phases beyond an unpaired pulse and requires
a fresh RF session after an observed reboot. The native and host fixtures
verified invalidation and recovery on both roles. Live command and
telemetry binding and instrumented pin calibration are still required.

RF-01 uses one numbered DATA session per authored cohort. The protected
100-message fixtures verified complete delivery and a separate case with
99 deliveries plus one confirmed absence. The independent software checks
covered both modes, all six factor values, baseline controls and Stop.
The dashboard exposes sampled RF distributions and saves the attended
baseline declaration, with a linked matching rerun for material changes.
RF-02 reuses numbered DATA and adds 100 strict matched TIME-01 echoes
per ordinary full-size case. Two isolated full-size cases at 250 and
500 kHz retained verified payloads, a confirmed absence and complete
echo evidence. Closed condition blocks retain ordered baseline evidence.
The RF baseline export accepts the largest tested full-size linked record
and preserves the existing RF-01 and RF-02 revision hashes.

RF-03 uses the same numbered workload and matched echoes for coding rates
4/5–4/8. Short native blocks exercised all four rates in both directions
and restored 4/5 with same-boot idle resource receipts. A full clear cohort
verified 100 payloads and echoes. A full protected cohort verified 99
payloads, one confirmed absence and 100 echoes. Each retained case
includes its original child evidence. The dashboard presents memory
recovery and attaches an exact separately acquired rerun when required.

RF-04 keeps the receiver at 2 dBm while sweeping the selected sender.
Both selected 100-message native cases retained separate sets of 100
matched round trips. The final control verifies paired idle 2 dBm
driver readback. The dashboard retains separate operator evidence for
the board mapping and receiver operating range.

MODEL-01 schedules all three C2 repetitions and retains observed DATA,
ACK and retry frames with distinct modeled bounds and host scopes. A
case-bound frame marker or predeclared software uncertainty can be
attached and verified independently of the original measurement.
The C3 dashboard presents four verified host timing intervals and the
observed whole transaction separately from sender-local RF. C3 remains
inconclusive until an independent prediction and capture bounds match
that host scope. Calibrated marker observations remain open.

PKT-01 C1 and C2 previews show planned session and fragment totals,
payload bounds and the sum of configured RF windows. Measurements and
host elapsed time retain their separate meanings. Native fixtures
verified all 44 boundary combinations and two 100-message cases. The
dashboard presents receiver-local duration, sender-window goodput and
separate prepared-stage and in-phase memory samples. WebKit exercised
exact PKT-01 case selection, run and export, and the RF-04 result and
baseline controls against the isolated Native backend.

OPS-01 C6 retains sampled dashboard resource counts alongside same-boot
node and host observations. The native loopback workflow ran an exact
24-second case in WebKit and verified its exported resource samples. The
formal physical stability windows still require an attended bench run.

SEC-01 now shows the independently checked public vectors for each
owned node, matched clear and protected transfer results, and
before/after recovery for both negative controls. The isolated Native
fixtures verified 1,600 positive messages across the prescribed sizes
and both directions, and all 12 C3 cells. WebKit verified the selected
positive and negative results and their three case exports.

PKT-03 now reports measured attempts, timeouts and recovery for the
intact and receiver-side drop cases. Selected case ZIPs retain the exact
children and separately named controls. The isolated Stop check keeps
the cancelled child distinct from undispatched cases. Both directions
verified legitimate ACK suppression. Invalid or wrong-reference ACK
coverage remains open. SEC-03 provides saved long-window assessment
and JSON export through the dashboard. Its live long-window case
remains unavailable.

SEC-01 C3 can run as a named campaign of 12 negative-control cases
in five bounded batches. The Native fixture verified every child
assessment, selected rerun and export. C1/C2 retain their standalone
100-message sessions and current campaign scheduling blocker.

IF-01 campaigns use one already-owned role and transport. Each scoped
plan contains 67 cases in three linked batches. Three reconnect and
three prior/current boot cases per scope require separate attended
execution. Selected native health and compatibility cases preserved
the connection. A Stop retained the active child's partial evidence,
skipped the queued case and confirmed idle cleanup. Campaign starts
can select exact case IDs from an immutable saved plan.

PKT-02 C1 and C2 completed all 48 authored native sessions across
four fragment widths, both directions and all repetitions. Each
session used the authored +14 dBm setting and 120-second configured
member watchdog. Of 480 messages, 456 matched the known payload bytes.
All 24 prescribed drops yielded the exact missing index, receiver-local
failure bound and idle evidence, followed by seven successful messages.
Duplicate and reordered fragment coverage remains open.

TIME-02 previews the 42 normal and undeclared-load cases. A declared
audio or processing profile expands the plan to 72 cases, retaining
the 100-observation performance cohorts, directions and repetitions.
The dashboard shows the required attended steps and still supports
saved timing review. Live capture needs a trusted acquisition
supervisor, reviewed board wiring and condition-specific instrument bounds.

VOICE-03 now reads a separately negotiated sender demand journal from
the original terminal run. It preserves the actual empty-pull episode,
continuation and recovery observations. The dashboard distinguishes
confirmed counts from ambiguous or incomplete windows. A failed
supplementary readback preserves the source and receiver assessments.
This does not define receiver queue demand or establish calibrated
receiver delivery. All four target firmware profiles compiled.

The follow-up ledger has 15 complete implementations, live host paths
and dashboard workflows, and 66 of 81 complete case families. Three
full procedure campaign workflows passed software verification. All 23
physical qualifications remain open. The
[local follow-up evidence](../local/sync-20261209/execution-readiness/procedure-closure-20261211)
retains the scoped regressions and worker receipts.

## December 11 — Complete procedure dashboard workflows

IF-01 lets the operator select the enrolled role and its reported
transport. Its stale-boot control requires a previous boot observed on
the same device and transport. The archive retains observed periodic
health events separately from the ten command exchanges. The native
fixtures completed all 292 cases across both roles and transports and
verified each case ZIP.

IF-02 presents each requested link profile and workload bound in its
preview. Its case ZIP links the exact numbered session or refusal and
recovery children to the matrix evidence. The dashboard's standalone and
generic campaign paths each completed the authored 30 cases in software,
including 24 separate 100-message sessions and six refusal-and-recovery
cases. The campaign ZIP retains the linked procedure records.

The VOICE-01 local workflow associates capture, codec, playback and
listening with their saved case. It exposes verified stage measurements
and artifact downloads. The case-bound instrument form uses the saved
phase identity and retains a hashed private trace when approved. Default
exports include the trace receipt. The isolated full matrix exercised
72 cases and 198 distinct audio jobs. See the [operator workflow](local_voice_matrix.md).

TIME-02 can inspect a sealed capture against an exact saved RF run,
including both boot and connection identities and the reported fit,
uncertainty, exclusions and phase-specific delay. Live operation remains
pending the versioned command/telemetry binding, reviewed pins and
instrumented calibration.

VOICE-02 now exposes the exact protected voice run, matched DATA controls
and verified receiver playback in each dashboard case. Native fixtures
verified all 18 reference and 18 microphone cases, 108 protected child
sessions and case ZIP integrity. The finite audio firmware supplies
controller-local capture and playback endpoints. Four ESP-IDF profiles
compiled and verified. Idle memory boundaries and observed phase timing
are retained separately from physical listening and acoustic timing.

PKT-01 C3 uses the selected receiver's advertised limit and retains
its scoped refusal and matched recovery. PKT-01 C1/C2 requires verified
receiver fragment and reassembly evidence for every passing member.
TIME-01 clear and protected cohorts verify radio readbacks and
requester-clock attribution. Normal drain cutoff preserves the
verified reply or the bounded timeout. The original 98-of-100 case
passed all 100 members after the repair, and all twelve size, security
and direction combinations passed the isolated check. TIME-01 case
exports include bound radio children. RF sweep drift
comparison requires comparable applied baseline profiles, scopes and
security. Historical measurements keep their original provenance.

MEM-01 C4 now verifies refusal against the selected receiver's bound
capacity and records separate idle heap readbacks around refusal and
after the verified recovery. Six native cases observed both checks
within their declared bands. Missing or stale readbacks remain explicit.

The current progress ledger credits seven complete implementations, live
host paths and dashboard workflows, including required attended actions.
All 23 physical qualifications remain open. Software fixtures verified
the new workflows and exports. Browser verification was interrupted by
the browser environment. The [private release evidence](../local/sync-20261209/execution-readiness/procedure-delivery-20261210)
retains procedure results, source manifests and verification limits.

## December 10 — Experiment completion sprint

IF-03 now treats each 100-message workload as one numbered clear-DATA
session. The complete default native baseline verified all 600 messages,
six separate sessions and cleanup. Isolated checks covered boundary pause,
cancellation, preflight rejection, browser-event continuity, active and
paused restart, selected rerun and hash-verified export. Restart requires
an operator to restart the host and explicitly recover through fresh
ownership of the original devices. The dashboard lets the operator choose
the ordered C7 rerun subset before accepting the preview hash.

IF-02 keeps each ordinary known-data case in one numbered session. Its
native tests verified both 100-message directions, matched pre-arming
rejection and recovery, and a confirmed non-delivery followed by a
verified delivery in the same session. PKT-01 now exports receiver-local
reassembly timing and measured buffer snapshots where available.

Named SEC-04 campaigns use the same full matrix as the standalone
dashboard. A fixture verified 24 local benchmark operations and an archive
with the matrix plus 24 linked diagnostic records. OPS-01 C7 records
observed batch bounds and keeps its 100-case baseline separate from
the witnessed Stop control. The full software fixture exercised four
batches and verified the two exports.

VOICE-02 requires inspected, linked playback before accepting receiver
listening evidence. VOICE-04 now has a 36-case acquisition plan, guarded
case selection, evidence review and hash-verified JSON export. It reuses
the ordinary voice service. One isolated reference case exercised the
full HTTP acquisition and export path. The clock collector and saved RF
timing projection retain node-local phases and explicit exclusions.
Physical TIME-02 requires reviewed pins, capture commands and instrument
bounds before the voice study can produce calibrated cross-node delay.
The isolated SEC-01 positive comparison verified 400 fragmented messages
across both directions and protection modes. MEM-01 C1 retains the idle
status and reset cause associated with its 30 one-second observations.

The follow-up handles matrix Stop at both sides of radio child
registration. MEM-01 C5 now refuses recovery credit for a foreign
workload or overlapping cleanup samples. TIME-01 C2 independently binds
before, timeout and after evidence to fresh sessions on the same two
boots and displays both measured requester-local controls. The dashboard
can prepare VOICE-01 C1/C2 microphone, codec and playback evidence for an
exact node, utterance and repetition. MODEL-01 C1 is a numerical-only
campaign phase with all 90 vectors and a linked evidence archive.

The earlier source-pinned check passed 1,466 tests and all static checks.
The next broad regression passed 1,618 tests with zero skips. Its lint
stage identified two test import-order errors. The final isolated delta
corrects those imports, handles Stop before the queued starter can run,
and adds case-bound VOICE-01 C3 listening to the existing dashboard and
evidence ZIP. The original saved procedure record retains its initial
assessment. The later changes have separate verification records.
The isolated dashboard loaded in Firefox. Component
interaction fixtures and HTTP tests cover actions whose browser
verification was interrupted. All 23 physical qualifications remain
open. The current source, builds and requirement deltas are retained in the
[private completion evidence](../local/sync-20261209/execution-readiness/experiment-completion-20261210).

## December 10 — Experiment execution readiness audit

The frozen integrated checkout has three complete core procedure workflows,
18 partial procedures and two saved-evidence-only procedures. Generic campaigns
run selected child workloads and leave all complete procedure references gated.
All 23 physical qualifications remain open. See the
[audit, case ledger and implementation backlog](tasks/experiment-host-controllability-audit.md).

## December 9 — Engineering continuation

USB teardown now settles in-flight I/O and preserves ownership when a handle
cannot close. Shared cleanup still checks the peer and saves the initiating
error. OPS-01 saved reset review matches the stale-boot rejection to a later
idle, unkeyed readback on the new boot. IF-02 now offers a supplemental
receive-only timeout case with a separate verified recovery transfer. An
active Stop retains the sender's stop reply and both nodes' idle readbacks. Physical
USB enrollment reset causality and on-air cessation still need an attended
trace.

PKT-03 native fixtures cover invalid-tag and wrong-reference ACK rejection,
exact retry, valid ACK receipt and unique delivery. Saved ACK evaluation
matches each result to its receipt and DATA attempt. SEC-03 C2 now has two
native 132-original session cases and an offline evidence check that requires
exact replay rejection and same-session fresh delivery. The invalid-ACK RF
cases and the live C2 retained-frame runner are still unavailable.

The portable timing capture core compiled on ESP-IDF v6.0.2. The saved
evaluator now fits up to 120 seconds after the first 32-edge calibration.
The live GPIO, mapping and instrument evidence remain pending under
[the timing handoff](tasks/live-timing.md). MODEL-01 exports an isolated-frame
residual only under a case that registered the child run. VOICE-04 saved
review now covers all 18 fixed-reference slots and preserves reviewed,
missing and inconsistent archives. Physical speech, microphone cohorts and
calibrated delay remain open. Saved voice inspection verifies the role,
device, boot, action and decoded playback association before it attributes
stage results or accepts a listening update.

The earlier broad run recorded 1,383 passing tests, one incomplete-voice
fixture failure and zero skips. Its wait could expire before the configured
RF deadline. The integrated rerun passed those voice cases and recorded
1,418 passing tests, one MEM-01 fixture failure and zero skips. One periodic
memory sample became due between the simulated serial feed and its timer
tick. The saved record retains the inconclusive assessment and confirmed
cleanup. The test now uses the same paced clock as the paired fixtures, and
focused checks cover the corrected case and both missed-period negatives.
Ruff, the production dashboard build, generated contracts, repository/GPIO
checks and pinned Codec 2 passed separately. The historical 1,305 passing
software cases retain their original source and zero skips.

The clean V4.2 lab bundle and the later integrated V4.2 audio and lab
build bundles passed offline verification. See the
[23-procedure audit](tasks/procedure-readiness.md) and the
[directional RF investigation](tasks/rf-directional-diagnosis.md). All 23
physical procedure qualifications remain open. The next bench prerequisite
is renewed approval and preflight for protected known data in both directions,
followed by live microphone-to-remote-speaker verification both ways.

## December 9 — Issue reconciliation and sprint readiness

GitHub verified 106 completed and 43 open issues. This audit closed 72
implementation-only issues, including capabilities that depend on open PR
#274 in the synchronized checkout. All 23 procedure qualification issues
remain open. The focused software rerun passed 66 tests with one
deprecation warning. Four isolated worker worktrees are clean at
`0b4201bb7c1d`. The execution gate still requires a renewed bench policy.
See [the sprint handoff](tasks/synchronized-sprint-baseline.md).

## December 9 — Coordinated software execution

Software work proceeded in four scoped worktrees at `0b4201bb7c1d`. The
physical gate remains separate. USB enrollment now closes a handle returned
after cancellation and releases a submitted control claim before closing.
Fixtures confirm the existing DTR/RTS order and stable ownership on the
enrolled boot. The cause of the physical reset at USB enrollment still needs
an attended observation.

PKT-03 suppressed-ACK assessment now requires the initial timeout, exact
retry without reinsertion and a matching ACK observed at both nodes.
SEC-03 C1 now ties an immediate replay rejection to the second matching
arrival after a single insertion. The long-window C2 runner remains open.
VOICE-04 saved review preserves usable clips when another selected run
cannot be inspected. Saved-clock fixtures cover the inclusive freshness
and uncertainty limits and each one-unit overrun.

The [V4.2 pulse plan](tasks/live-timing.md) is ready for Homar's #46 pin
review. The [release handoff](tasks/release-evidence.md) maps the retained
artifacts to #108 and all 23 open procedure qualifications. Its 16 checked
V4.2 RF exports are clear known-data runs. The first V4.2 protected-data
and live remote-speaker demonstrations still require an approved operator
window and current bench preflight.

The combined software check covered 1,305 passing tests without skips.
The initial run reached its time cutoff after 821 passes in completed
modules. The continuation passed the remaining 484 cases with the
existing Starlette warning. Ruff, production dashboard build, generated
contracts, repository checks and pinned Codec 2 resource checks passed.

## December 9 — Weak RF direction followed the physical nodes

After swapping the host's A/B roles, all four 64-byte checks passed. The
original physical A-to-B direction stayed 77–78 dB weaker even though the
host labeled it B-to-A. A's transmit path and B's receive path are follow-up
diagnostics if the weakness blocks a required workflow or measurement. The
current delivery priority is protected data in both directions followed by a
secure microphone-to-speaker demonstration. See the
[logical role swap evidence](radio_driver.md#december-9-logical-ab-role-swap).

## December 9 — Antenna comparison and V4.2 local audio

All eight 64-byte RF checks passed byte comparison on their first attempt.
The A-to-B path was 84 dB weaker before the detachable antennas were exchanged
and 69 dB weaker afterward. The weak direction stayed A-to-B. See the
[antenna comparison](radio_driver.md#december-9-detachable-antenna-comparison).

The operator heard both speaker reference tones. Each microphone produced
a three-second clip with nonzero signal and zero clipped samples. Both
local Codec 2 round trips passed verified encode/decode and readback.
The serial ports were released after cleanup. See the
[attended audio evidence](node_audio_workflows.md#december-9--v42-local-audio-bench-check).
Full RF, VOICE-01, and remote voice qualification remain open.

## December 9 — V4.2 deployment and radio smoke passed

Both bench nodes run the V4.2 GC1109 image `0b4201bb7c1d`, build
`cb18b0f4e9c1`. The managed app-only write and USB health check passed on both.
The four 64-byte and 215-byte bidirectional radio checks passed exact-byte
comparison and cleanup at 915 MHz. Node B reported −104 to −105 dBm on
A-to-B reception, while A reported −28 to −29 dBm on B-to-A. Track that
directional gap in subsequent RF work. Audio tests and full IF-02 remain open.
See the [V4.2 run record](radio_driver.md#december-9-v42-deployment-and-bidirectional-checks).

## December 9 — Both bench boards identified as V4.2

The operator confirmed that A and B are both marked V4.2. Earlier bench records
retain the V4.3 profile selected in their firmware. For the confirmed V4.2 board
the RF front end uses GPIO46, so the existing INMP441 wiring remains GPIO4 for
SCK, GPIO5 for WS and GPIO6 for data. Remove the V4.3 microphone pin reassignment
from the current bench plan.

The clean `v42-audio` image built and passed bundle verification at
`0b4201bb7c1d`. Its manifest is in
`local/sync-20261209/v42-audio/manifest.json`. Deployment and physical audio/RF
validation remain separate approval and evidence steps.

## December 9 — Synchronized sprint baseline

The local development branch `dev/coordinated-implementation` includes fetched
`origin/main` at `584d84dfdca9`, the approved PR #274 changes and the managed
bench checkpoints. The upstream was already an ancestor. The
[synchronization handoff](tasks/synchronized-sprint-baseline.md) records Homar's
merged contributions, remaining procedure and release evidence, and proposed
worker assignments. Updated physical authorization remains an execution gate.

## December 9 — Multi-agent and managed bench software pilot

PR #274 head `47776604ec5f` is the approved integration base. The lead integrated
native Codex roles, four-worker task claims, isolated firmware provenance and one
managed bench owner through the existing backend. Parallel Desktop work and a
CLI spawn-and-wait smoke succeeded. The CLI did not expose custom role selection
in that smoke. The 1,247-test host suite, 44 tooling tests, static checks,
dashboard build and isolated ESP-IDF v6.0.2 V4.3 playback build passed. See the [pilot record](tasks/multi-agent-pilot.md)
and [operator runbook](multi_agent_operations.md).

Both USB endpoints enumerated. The existing backend reported ownership errors.
The cached firmware identity is `30717ed`; fresh device health, managed
deployment and restore still require attended validation. No physical project
qualification was added by the software pilot.

## December 9 — Attended USB-only pilot

Managed enrollment verified both devices on build `30717ed`. Both completed
three serial health cycles with advancing uptime and stable ownership on their
enrolled boots. Partial IF-01 run `ea9a4f3d-7a02-42a3-aeb5-e633cc65ecb7` passed,
and all four exported evidence members matched their SHA-256 checks.
The managed backend released both ports and restored the normal dashboard.

Both nodes reported USB resets during enrollment and remained on the new
boots throughout the measurement. Boot-preserving enrollment, full IF-01
qualification and managed deployment remain open. See the
[pilot record](tasks/multi-agent-pilot.md#attended-usb-pilot).

## November 27 — Merge-review cancellation corrections

Global Stop now cancels the owning procedure before its nested lab trial, so a
stopped trial cannot advance to another RF case. Procedure-stop endpoints release
the bench lock before awaiting nested cleanup. Repeated Stop calls cancel the
procedure once and shield cleanup from cancellation of an HTTP caller.

Four isolated cancellation regression cases pass. The Windows review host used
import-only placeholders for unavailable POSIX modules; these cases do not use
file locking, resource accounting, serial ports or firmware fixtures. The full
host/native suite and ESP-IDF target builds remain unverified on this host because
their POSIX/native toolchain prerequisites are unavailable. Lint, dashboard build
and formatting, generated contracts, repository invariants and pinned Codec 2
resource checks pass. No physical qualification or flashing was performed.

## December 9 — Bidirectional RF bench check

The first 64-byte run exposed the ESP32-S3's 64-byte SPI transaction limit
without DMA. Firmware now uses DMA for the full SX1262 buffer command.
Both physical V4.3 nodes passed 64- and 215-byte known-data runs in both
directions at 915 MHz. The testbed verified CRC, exact bytes, export member
hashes and idle cleanup for all four runs. See the
[bench record](radio_driver.md#december-9-bench-check). These results cover
single-frame transfer. Full IF-02 qualification remains open.

## November 27 — Radio readiness and board profiles

Two USB-connected boards reported firmware `b96c0ca-dirty` with radio
unavailable and no RF execution profile. The matching source tree predates
the radio driver. The Bench overview and RF preflight now surface the
reason for an unavailable radio. Firmware distinguishes an unselected
profile, driver startup failures and an absent driver. Explicit build
defaults select the V4.2 or V4.3 R2 profile. Both bench boards electrically matched
V4.3. Measuring Node A exposed a second blocker. Its SX1262 reported RC standby
with status 1, which the startup check rejected. Build `9910695` accepts the
measured response and reports the failed step on future startup errors.

Both physical devices run the corrected build. The testbed preflight passed, both
returned the applied 915 MHz configuration from standby, and the dashboard
showed two ready radios with the correct USB ports. The V4.3 build supports speaker
playback. Microphone capture needs the WS wiring moved off RF control GPIO5.
The [radio bring-up notes](radio_driver.md#review-and-verification) record the
test settings and remaining antenna and RF verification.

## November 27 — Shared-session packet matrix

The PKT-02 runner now uses one protected session per case and preserves
frame-sequence ranges and exact readback for every numbered message.
Native matrix checks verify a drop and successful follow-up in the same
session, deliberate duplicate and reorder observations, and session
cleanup when cancelled between messages. Physical execution requires
matching v7 images and remains open.

## November 27 — Numbered messages in one protected session

Firmware accepts an opt-in sequence of bounded known-data preparations under
one security session. Native checks cover ten messages in each direction at
16, 64, 160 and 199-byte fragment capacities, including a dropped fragment in
message 3, intact recovery in message 4, and preserved replay state.

## November 27 — Rolling clock evidence

TIME-02 can now assess rolling 32-edge fits from one saved continuous capture.
Each frame records the window available at its TX command. A newer ineligible
fit excludes its dependent frames. Live pulse acquisition remains open.

## November 27 — Replay window continuity

SEC-03 C2 plans 132 originals per case. The isolated firmware test verifies a
continuous receive window, one explicit too-old result and fresh delivery
under the same session state. The physical retained-session runner remains open.

## November 27 — Protected ACK rejection

The sender distinguishes authenticated ACKs with a wrong DATA reference from
bad-tag input and retains the receive timestamp. Native checks verify the
outstanding DATA, original deadline, exact retry and matching ACK recovery.

## November 27 — Reordered fragment evidence

PKT-02 C4 now checks the complete planned order across confirmed sender
attempts, matching CRC-valid arrivals, and receiver insertions.

## November 27 — Duplicate fragment evidence

The PKT-02 duplicate case now requires exactly two arrivals of the selected
frame, its original insertion, and a rejection tied to the later arrival.

## November 27 — Missing fragment evidence

ACK-disabled drop assessment now verifies the source archive fingerprint,
every other accepted index, the exact missing report and the receiver timeout.
A confirmed partial delivery fails the case.

## November 27 — Intact packet evidence

PKT-02 C1 now independently rechecks both archived byte artifacts and the
observed fragment lengths at four fragment capacities. Per-message records
include separate session identities. Same-session cohorts remain open.

## November 27 — Saved clock evidence review

TIME-02 accepts saved pulse and frame evidence in the dashboard and
CLI. The report keeps the exact file fingerprint, separate receiver
phases, and reasons for excluding samples. See
[the timing review](clock_analysis.md).

## November 27 — Microphone-origin RF voice review

VOICE-02 C2 reviews protected microphone-origin runs in both
directions. It checks the saved capture, receiver bytes and playback,
independent matched data transfers, and the operator listening record.
See [the two-node voice matrix](voice_matrix.md).

## November 27 — Local microphone, codec and recovery cases

VOICE-01 reviews saved raw and codec playback against the original
microphone bytes and an explicit listening record. The negative
controls verify malformed input, cancellation, fresh capture and
restored idle state. See [the one-node audio matrix](local_voice_matrix.md).

## November 26 — Matched protected transfer measurements

SEC-01 compares DATA frame sizes, unique-original delivery and verified
payload goodput in matched unprotected and AES-GCM runs. The saved
comparison counts missing pairs and timing windows. See
[the comparison procedure](content_series.md).

## November 26 — Dashboard navigation and reload

IF-03 C5 records dashboard navigation and reloads during its active
campaign and verifies continuity against the retained trial and radio
records. See [dashboard continuity](integration_matrices.md#if-03-dashboard-navigation-and-reload).

## November 26 — Full campaign restart review

IF-03 C6 previews the prescribed campaign for each active/paused restart.
Its saved review checks the plan and case order, protects the interrupted
history, and verifies an explicit fresh transfer. See
[IF-03 restart](integration_matrices.md#if-03-active-and-paused-campaign-restart).

## November 26 — Board reset and stale boot review

OPS-01 C2 joins an interrupted protected transfer, raw stale-boot and
idle-state readbacks, and a fresh protected transfer with independent
keys and bytes. See [board reset and stale boot](ops_matrix.md#board-reset-and-stale-boot).

## November 26 — USB interruption review

OPS-01 C1 retains serial I/O failure evidence for the exact owned
connection, confirms bounded peer cleanup, and verifies the saved bytes
from an explicit fresh transfer. See [USB loss and reconnect](ops_matrix.md#usb-loss-and-reconnect).

## November 26 — Active and paused host restart review

OPS-01 C3 links an interrupted campaign and an explicit selected-case
rerun across a host restart. It checks fresh ownership and preflight,
re-verifies archived radio data, and preserves the original checkpoint
and cleanup outcome. See [restart review](ops_matrix.md#active-and-paused-host-restart).

## November 26 — Missing receive evidence

OPS-01 C5 verifies that one missing host observation leaves an explicit
sequence gap and excludes the child from RF loss and rate accounting.
The case also verifies the saved bytes and a fresh transfer. See
[the telemetry-gap procedure](ops_matrix.md#missing-receive-observation).

## November 26 — Recovery after control rejection and timeout

OPS-01 C4 now runs invalid-configuration and withheld-reply cases in
both directions. Each verifies a known-data transfer before and after
the control, and confirms preserved settings and idle state. See
[control recovery](ops_matrix.md#control-rejection-and-timeout-recovery).

## November 26 — Idle and loaded bench stability

OPS-01 C6 collects raw 1 Hz health events from both owned nodes,
schedules a bounded known-data transfer each minute in the loaded
case, and retains partial evidence on stop. See
[the stability procedure](ops_matrix.md#idle-and-loaded-stability).

## November 25 — Saved voice listening review

VOICE-04 now exposes coded playback, checked WAV waveforms, listening
ratings and downloadable review evidence in the dashboard. Stage plots
group node-local durations by source, direction and radio/link setting.
See [saved voice review](voice_quality.md) for the evidence workflow.

## November 25 — Finite transfer rates

Known-data and RF sweep records now keep unique accepted bytes and verified
message bytes as independent numerators. Each rate requires a reconciled
sender transfer window. Host elapsed time remains separate. See
[transfer-rate definitions](radio_execution.md#finite-transfer-rates).

## November 25 — Airtime residual review

MODEL-01 saved frame and message observations now support a separate
predicted/observed and residual view with configuration filtering and a
hashed CSV. The report preserves the two capture bases and leaves
instrumented agreement pending. See [airtime model review](model_series.md).

## November 25 — Sustained encoded voice runner

VOICE-03 now uses the common radio lifecycle to run the finite producer
from a verified encoded reference. The saved result joins the sender's
3,000 frame observations and queue history with the independently checked
24,000-byte receiver archive. Native tests cover the host workflow and
missing worker preflight. Full bench repetitions and calibrated in-window
delivery still require physical evidence. See [VOICE-03](sustained_voice.md).

## November 25 — Round-trip comparisons for RF sweeps

RF sweeps can now run companion echoes with matched per-role settings.
The saved dashboard and CSV keep requester-local RTT, verified samples
and excluded timeouts separate from delivery and transmit measurements.
RF-02 through RF-04 include the companion series in their default plans.
See [RF sweep timing](rf_sweeps.md#matched-round-trip-delay).

## November 25 — Controlled echo timeout

TIME-01 C2 stops the prepared responder before arming and waits for the
requester's real bounded timeout. Two intact echoes bracket the case
and prove recovery. The timeout is retained with unavailable RTT. See
[round-trip case instructions](timed_series.md).

## November 25 — Firmware packet-size rejection

PKT-01 C3 now checks the firmware's max-plus-one reply in the selected
security profile. Saved cases retain proof of idle state and a verified
64-byte recovery transfer. The protected case retires the original
session before allocating fresh keys for recovery. See
[packet boundary procedures](content_series.md).

## November 25 — Memory cleanup after cancellation and failure

MEM-01 C5 now stops an allocated transfer before arming and exercises a
known missing fragment on lab firmware. Pre-session and post-cleanup
memory samples establish whether both nodes returned to declared bounds.
A verified 64-byte transfer checks recovery on the same pair. See
[the recovery procedure](memory_matrix.md#c5-cancellation-and-failed-workload-recovery).

## November 25 — Oversized request memory check

MEM-01 C4 now sends the pair's advertised maximum plus one to the
limiting firmware, requires `RESOURCE_LIMIT` before arming and verifies a
fresh 64-byte transfer. Native checks passed in both directions. See
[the refusal procedure](memory_matrix.md#c4-oversized-preparation).

## November 25 — Audio stage memory

MEM-01 C3 now records local capture, codec and playback memory, plus
paired reassembly and integrated voice. Observations link each stage to
its command or radio run and calculate sampled heap changes against the
preceding baseline. Native checks cover reassembly without receiver
playback, integrated playback and capture cancellation. See
[sampled memory procedures](memory_matrix.md#c3-audio-stages).

## November 25 — RF comparison and baseline review

Saved RF sweeps now expose each direction and repetition, the metric
range and median, and paired before/after baseline changes. The CSV in
the procedure archive preserves each repetition and its case reference.
Native tests checked missing evidence and matched controls, and the
browser verified metric switching and baseline details. See [RF sweeps](rf_sweeps.md).

## November 25 — RF delivery and unresolved observations

RF-01 through RF-04 now retain independently proven delivery and
bounded non-delivery. The testbed reports a complete-cohort delivery
ratio, useful bits per active TX second and the available signal
sample count. Missing evidence stays unresolved. A native fixture
verified one dropped and two intact RF-02 settings. See [RF sweeps](rf_sweeps.md).

## November 25 — Selectable UART control

The firmware has a separate UART0 build at 115200 8N1. IF-01 reads the
actual declared transport before a case and saves it in the ledger. The
dashboard and CLI preview native USB and UART independently. See
[transport setup](integration_matrices.md#serial-transports-for-if-01).
Physical transport qualification remains open.

## November 25 — Packet retry exhaustion

PKT-03 C4 now schedules each permitted receive drop in a single trial.
The firmware reports sender ACK timeouts and the host reconciles them
with exact transmissions, retained drops and receiver missing ranges.
The native workflow covers no ACK and stop-and-wait with zero, one and
two retries. See [packet fault matrices](fault_matrices.md) for physical
bench instructions.

## November 25 — Stale-boot rejection

IF-01 C5 now uses two observed boots of the same device to verify that
the current firmware rejects commands aimed at the prior boot. Native
checks passed all 15 default one-role reply cases across two boot
identities. Physical resets, UART support and transport qualification
remain open. See [integration procedures](integration_matrices.md).

## November 25 — Serial health watchdog recovery

IF-01 C6 now exercises all nine default one-role cases. The deliberate
silence fixture retains suppressed event sequences and verifies stale
health, watchdog disconnection and a fresh connection to the same boot.
The native firmware fixture passed all three watchdog repetitions.
See [integration procedures](integration_matrices.md).

## November 25 — Serial compatibility gate

IF-01 C4 now runs the production handshake against isolated wire version,
contract version and schema digest mismatches. All nine default one-role
cases rejected the expected mismatch and closed the fixture port before
claim. See [integration procedures](integration_matrices.md).

## November 25 — Correlated reply perturbations

IF-01 C5 now verifies one dropped reply, delayed delivery, an exact
mutating retry and conflicting command identity using the normal host
command and receive paths. Native checks confirmed one diagnostic result
per case. Controlled stale-boot recovery and physical qualification
remain open. See [integration procedures](integration_matrices.md).

## November 25 — Competing ownership and lease expiry

IF-01 C6 rejects a competing client, observes the actual unowned idle
health after absent keepalive and establishes a fresh claim. The native
one-role fixture verified all six supported default cases and restored
control after cancellation. Deliberate health silence and physical
qualification remain open. See [integration procedures](integration_matrices.md).

## November 25 — Serial configuration rejection

IF-01 C2 now compares radio/link settings and configuration revision
before and after a firmware-rejected setting. A native one-role
run verified all 12 default C2 cases. Without a compatible radio, the
three configuration-case repetitions remain blocked while the command-error
checks remain available. See [integration procedures](integration_matrices.md).

## November 25 — Campaign restart evidence

Host restart now preserves the active or paused campaign checkpoint
and a hash of the retained interrupted radio trace. Native child
processes exercised active transmission and a pause after a verified
child, with exact archive hashes and fresh connection checks. The
supervised restart matrix and physical cleanup checks remain open.
See [integration procedures](integration_matrices.md).

## November 25 — Serial framing recovery

IF-01 C3 now runs nine framing variants with three default repetitions
per selected USB role. It records exact write lengths and hashes,
correlated status replies, rejection counter deltas and the host
decoder's every-byte split result. The native C fixture verified all 27
cases and cancellation during a partial write. Physical USB and UART
qualification remain open. See [integration procedures](integration_matrices.md).

## November 25 — Saved voice timing and listening review

VOICE-04 now pairs verified source and decoded audio, preserves the
original clock domain for each available stage, and exports seeded
clip codes and five-point ratings. A rating must match the clip's
PCM hash. The same review is available through the CLI and API.
Full `make check` passed 1,155 tests with no skips, plus lint, build,
contracts and repository checks. Both standard and lab ESP-IDF builds
passed. See [saved voice review](voice_quality.md). Attended references,
valid calibration and the complete physical study remain open.

## November 25 — Offline clock evidence

TIME-02 now fits the saved paired pulses with exact rational arithmetic
and separately projects TX-command to receive and application timing.
It rejects malformed pulses, changed identities, expired samples and
uncertainty beyond the declared bound. The 37 focused clock/echo tests
and all shared non-test checks passed. Live pulse wiring, instrumented
capture and mapping installation remain open. See
[offline clock evidence](clock_analysis.md).

## November 25 — Local reference audio matrix

VOICE-01 C3 now runs a saved reference through one node's verified codec
and playback path and preserves unrelated device artifacts. The 41
focused audio/voice tests, lint, dashboard build and contract and
repository checks passed. See [local reference audio](local_voice_matrix.md).
The microphone schedule, full negative cases and physical listening
remain open.

## November 25 — Linked recovery campaign

OPS-01 C7 uses the shared runner to plan 100 uniquely identified cases
in linked batches with per-batch time and size bounds. The native
quick check executed ten mixed local/paired cases and independently
verified its archive and 26 child records. The 43 focused campaign/API
checks, lint, dashboard build, and contract and repository checks passed.
See [linked recovery campaign](ops_matrix.md).

## November 25 — Reference voice transport matrix

VOICE-02 now selects saved reference clips and keeps exact encoded
readback, local stage evidence, and matched 1,200-byte and 64-byte
known-data comparisons. Native fixtures verified the reference path,
readiness, comparisons and failure handling across 19 focused tests.
Lint, dashboard build, contracts and repository checks also passed.
Attended microphone runs and listening qualification remain open.
See [reference voice procedures](voice_matrix.md).

## November 25 — Grouped packet and security lab cases

PKT-02/03 and SEC-02/03 now preview and run supported laboratory cases
through the shared ledger. Targeted faults retain the independent before,
fault and after controls. The linked packet series records which workload
was targeted and the exact missing-index evidence. The standard profile
still runs intact checks. Full regression passed 1,137 tests. A separate
native check verified the targeted third workload. Long-window replay,
multi-attempt exhaustion and hardware qualification remain open. See
[grouped lab cases](fault_matrices.md).

## November 25 — Airtime and delivery model matrix

MODEL-01 now checks the pinned reference and worksheet numerically, then
links exact frame evidence and sender-local duration to calculated runs.
The delivery cases retain no-ACK, ACK and observed one-retry costs
separately. Full `make check` passed 1,134 tests, including all 90 numerical
vectors and native RF/ACK evidence. The TX interval is a software
measurement. Instrumented airtime tolerance and physical qualification are
still open. See [airtime model procedures](model_series.md).

## November 25 — Stage memory matrix

MEM-01 now runs per-node finite idle baselines and paired data observations
with complete readback, matched radio run/observer identities and post-run
idle measurements. Each observer saves raw events and observed allocation
lifetimes. Cancelling an idle check stops its own observer. Full
`make check` passed 1,130 tests and all repository checks. See
[sampled memory procedures](memory_matrix.md) for supported cases and
the audio, allocation-rejection and deliberate recovery cases.

## November 25 — Dashboard matrix controls

The Experiments dashboard now previews and runs supported procedure
matrices using the same service and records as the CLI. It retains
case blockers, active progress, run-specific stop and saved case
evidence. A changed plan hash requires previewing again. The software
fixture browser run verified completed IF-01 evidence, navigation and
a fully blocked group. All four exported file hashes matched. The regression suite passed 1,126 tests. Lint, build, contract and repository checks also passed.
See [shared procedure controls](integration_matrices.md).

## November 25 — Round-trip and local crypto matrices

TIME-01 now runs matched exact-byte echo cohorts under both protection
profiles, with requester-local timestamps and explicit exclusions. The
controlled missing-reply follow-up is described above. SEC-04 now runs a single
role or both, keeping checked timings for encryption, decryption,
invalid-tag rejection and copy in distinct distributions.

The regression suite passed 1,125 tests. Lint, the dashboard build,
contract generation and repository checks passed after an evidence-link
line wrap. Physical qualification remains separate. See
[round-trip and crypto procedures](timed_series.md).

## November 25 — Packet boundaries and paired protection

PKT-01 and SEC-01 now share the matrix executor. Packet cases retain exact
fragment sizes, negotiated limits and host max-plus-one rejection with a
subsequent valid control. Protection cases compare matched unprotected and
AES-GCM content and actual frame lengths. Separate negative cases verify
a matching CRC-valid wrong-key arrival rejected at authentication, and
a peer profile mismatch rejected during preflight. Both keep intact controls
and secret-free evidence.

The 17 focused content, sweep and integration checks passed on isolated
native firmware. Full `make check` passed 1,122 tests, lint, dashboard build,
and contract, repository and vendored-resource verification. The above-limit
gate is a host result. Board-side limits,
physical performance and hardware qualification remain open. See
[packet and protection procedure notes](content_series.md).

## November 25 — Grouped RF sweep execution

RF-01 to RF-04 now use seeded factor order, matched direction/repetition source
seeds, before/after baselines and finite per-setting budgets. The testbed
verifies applied modem settings, keeps RF-04 receiver power fixed and saves
per-case matched signal/timing observations and raw child links. The 13 focused
RF/integration checks passed on isolated native firmware. Full `make check`
passed 1,118 cases without skips and all shared checks. Bench qualifications,
comparison plots and full performance assessment remain open. See
[radio setting sweeps](rf_sweeps.md).

## November 25 — Shared integration matrix runner

The testbed derives stable case plans for IF-01, IF-02 and IF-03 and uses one
procedure ledger for their serial, radio and campaign evidence. Confirmed
serial coverage includes claim/release/reclaim and three structured errors.
IF-02 executes the four declared payload sizes in both directions and verifies
mismatched applied settings before arming, followed by known-data recovery.
Campaign execution reuses the existing owner for baseline, pause/resume,
cancellation, configuration failure, selected reruns and export verification.

The executor retains blocked variants and verifies the complete linked campaign
graph, including file transfer children. Five dedicated cases and the combined
45 regression cases passed in the isolated C/radio fixture. Full `make check`
passed 1,110 tests without skips and all shared checks. Full serial framing
and reply perturbation, campaign navigation and process restart, and physical
acceptance remain open. See [integration procedure runner](integration_matrices.md).

## November 25 — Matched lab trials and evidence (#85)

The testbed runs one selected fault between matched intact controls under one
bench owner and the same bound node connections. The fault child preserves
planned/applied targets, confirmed TX, CRC-valid RX digests, exact rejection
or insertion evidence, node-local times and independent file verification.
The assessment distinguishes a proven negative result from partial evidence.
The dashboard and CLI share readiness, execution, stop and saved evidence.

Ten focused tests cover live native-pair host orchestration, CRC/gap exclusions,
firmware gating, stop and API preflight. Full `make check` passed 1,105 tests
without skips and all shared checks. The isolated browser fixture completes
a drop/retry trial, retains its child evidence after reload and exports eight
hash-verified members. See [controlled lab trials](lab_trials.md). Timing views
and complete experiment matrices remain separate work.

## November 25 — Laboratory fragment and ACK controls (#77)

Execution v6 adds receiver drop before insertion, ACK suppression after
acceptance, exact duplicate transmission and prepared reverse blocks up to 32
frames. A drop does not commit the replay window. A suppressed ACK leaves the
accepted-frame retry path intact. Lab trace digests and receive timestamps
support reconciliation with actual arrival, acceptance and rejection records.

The 77 focused native/contract checks pass. Native cases include byte-identical
recoveries, one delivery across duplicates/retries, protected reversal at capacity
and the exact missing index after a controlled loss. Full `make check` passed
1,095 tests without skips, plus lint, dashboard build, contract, repository and
vendor checks. ESP-IDF v6.0.2 builds passed in the standard (492,123 bytes)
and lab (492,127 bytes) configurations. See
[laboratory checks](lab_frame_faults.md) for commands and bench checks.

## November 25 — Laboratory protected-frame checks (#76)

An explicit build option adds bounded session-scoped post-protection checks and
one-shot retained-frame controls for generated known-data. The controls default
off. They preserve the original retry bytes, report nonsecret frame digests and
clear retained data on cancellation, ownership loss and close. Execution v5
coordinates the new commands, events and bounded health records.

Full `make check` passes 1,077 cases without skips and all shared checks. The
59 focused cases pass. ESP-IDF v6.0.2 builds succeed with the standard
(488,395 bytes) and isolated lab (488,399 bytes) configurations. CRC and radio
observations in the native fixtures still require on-air qualification.
See [laboratory checks](lab_frame_faults.md).

## November 25 — Repeated DATA run artifact retirement (#210)

A native six-message probe reproduced the fifth ordinary DATA run failing with
RESOURCE_LIMIT because committed source/recovered objects filled all four slots.
Generated known-data runs now reuse echo's initial-listing/fresh-ID and verified
readback retirement policy. Host bytes, transfer records and exports remain;
pre-existing files and failed-readback objects are preserved. Encoded references
and recovered voice objects retain their existing downstream lifecycle. An
artifact retirement failure still attempts both bound session closes and remains
an unsuccessful cleanup, rather than blocking the other node's stop.

Six dedicated cases and the combined 20 DATA/echo cases pass: six consecutive
messages in each direction/security combination with user files preserved, exact
readback/export hashes, recoverable readback failure and explicit retirement
failure with both sessions closed. Full `make check` passes 1,038 cases without
skips and all lint/frontend/contracts/repository/vendor checks; formatting passes.
The existing Starlette/httpx deprecation remains. Host-only: no firmware/wire/profile change,
new IDF build, physical port, reset or flash. Physical acceptance remains open.
See [retention policy, walkthrough and review checks](physical_radio_runs.md).

## November 25 — Shared physical echo runs and independent RTT reports (#83)

The common physical radio lifecycle now runs finite echoes in either direction,
with the existing bench owner, fresh bound sessions, receiver-first arm/start,
source/request readback, stop/cleanup and durable raw evidence. The coordinated
execution v4 revision returns bounded actual reply bytes. The host independently
compares all three byte sources and matches request/reply identities, references,
confirmed transmissions, receive observations and one captured acceptance instant.
An end-to-end test exposed a second serialization-time timestamp; both published
records now use the original acceptance instant.

Timing reports retain valid n, median and nearest-rank p95, raw local intervals,
reason-coded exclusions and separate overall host monotonic transaction time.
Role, both devices/boots, settings and schema define separate cohorts. Missing
replies retain completed finite timeout observations with null statistics;
stopped/interrupted, inconsistent or incomplete evidence cannot create samples.
Saved-file integrity is checked again before aggregation. Selection/count/byte
and rejection projections are bounded; all original rejection rows remain in raw
records. One tracked worker keeps hashing off control requests and joins through
cancellation/shutdown. Campaign exports reuse that worker implementation.

API/CLI share the existing owner; dedicated dashboard controls follow #89.
Twenty-eight dedicated accounting/API/CLI/worker cases pass, including both actual
C/PSA directions/profiles, corrupted evidence, dropped request/reply/result,
cancel/disconnect, store-safe worker shutdown and six consecutive runs preserving
pre-existing files. Verified fresh echo artifacts retire after readback; failed
readback remains recoverable, and retirement failure still closes both sessions
with an explicit unsuccessful finding. Full suite passes 1,030 cases without
skips; final 75 echo/radio/campaign recovery cases and all lint/frontend/contracts/
repository/vendor checks pass. The existing Starlette/httpx warning remains.
ESP-IDF v6.0.2 build/size succeeds (480,067-byte
image). No physical port, reset or flash; all 19 original files remain unchanged.
See [commands, walkthrough and physical follow-up](physical_echo_timing.md).
Full TIME-01, pulse review/capture and physical qualification remain open.

## November 25 — Verified echo firmware and requester-local timing (#65)

The main node now supports one owned, single-fragment known-data echo request per
run in either direction, plain or GCM protected. Replies must match session,
roles, request reference and exact bytes before replay commitment or RTT. The
responder reserves its own fresh source sequence. Only confirmed request TX
command and accepted reply timestamps on the requester enter the interval;
peer clocks and USB arrival times remain separate. Missing replies produce a
finite timeout with null latency; duplicate/late/invalid frames cannot add samples.
Pending buffers retire on stop, ownership loss or deadline, without auto-resume.
Committed artifacts retain their normal independent lifecycle.

Execution advances to exact `finite_message_execution_v4`, with coordinated typed
intent, result, optional summary and generated metadata. Other wire profiles are
unchanged, including the diagnostic digest. Echo capability follows actual radio
availability. No operator echo stub is added: host collection/accounting is #83,
and the full TIME-01 procedure and physical qualification remain open.

All 37 dedicated echo cases pass, covering actual C/PSA nodes in both directions,
independent clocks, exact capacity, altered/tagged/reference/session/protection
rejections, duplicate suppression, timeout/fresh-run recovery, unconfirmed TX and
stop/lease/disconnect cleanup. The combined full-capability regression passes
73 cases. Full `make check` passes 1,004 cases without skips, plus lint, frontend,
contracts and repository/vendor checks. ESP-IDF v6.0.2 build/size succeeds for the
existing local configuration: image 479,571 bytes. No physical port, reset or
flash. The existing Starlette/httpx deprecation remains. See
[policy, walkthrough and expected checks](verified_echo_rtt.md). Next #83 adds
shared host RTT correlation; hardware pulse review #46/#49 remains separate.

## November 24 — Shared physical campaign dashboard (#115)

Campaigns now exposes saved settings/imports, current requirements, bounded case
pages and the existing shared owner. Explicit start/pause/resume/stop, linked
selected-case reruns, child/identity/cleanup inspection and verified ZIP downloads
use the same services as the CLI. Selected plan/execution IDs survive refresh and
navigation; browser reads never start work. Backend disconnect disables controls,
and interrupted restart history stays interrupted with unconfirmed prior cleanup.
Legacy histories remain readable. All 23 full procedure references remain in scope.

Three dedicated public/native view cases and the full 967-case check pass without
skips, plus all lint/frontend/contracts/repository/vendor checks. Final frontend
build/format pass; a nullable-type-only adjustment leaves identical JS assets.
Interactive browser fixtures verify pause/refresh/navigation without duplicate
children, resumed saved order, stop/partial/skipped cases, parent-linked rerun,
settings import, verified download, cold restart and mobile/light/dark layouts.
The actual downloaded ZIP independently retained one case, one child, two files
and seven hash-matching members. Six total unique fixture diagnostic starts stayed
six after restart/reload. Final captured console is clear and 390-pixel layout has
no page overflow. Original 19 files are unchanged. No physical port, reset, flash,
firmware change or target build. Physical #132 and pulse-pin review #46 remain
hardware-dependent; continue independently with verified echo/RTT firmware #65.
See [workflow, observed evidence and physical instructions](campaign_dashboard.md).

## November 24 — Linked campaign reruns and verified bundles (#107)

Terminal campaigns can now create explicit selected-case executions without
changing originals. Selection keeps original plan order/settings/seeds/batch
links, uses fresh bindings/readiness and records parent/snapshot links. New
header/case hashes guard the saved ledger. Active or paused cold restart retains
interrupted history without reopening ports or resuming RF; rerun is a new owner.

Bounded ZIP exports retain the complete selected execution, original plan and
reachable diagnostic/procedure/audio/radio/voice/transfer records, traces and
saved files. Independent saved length/hash/manifest checks reject corruption;
offline verification checks member/count/order/link integrity without extraction.
Older/interrupted files lacking finalized hashes retain explicit export-time-only
scope. Radio finalization now fingerprints saved files, and fingerprint failure
preserves cleanup and terminal error instead of leaving the record running.
Shared API/CLI include rerun, verified exclusive export and offline verification.
One tracked export worker keeps file work off the control loop, rejects concurrent
exports and joins through cancellation/shutdown before storage closes.

Twenty-seven dedicated cases pass, including real native DATA/voice traversal,
actual active/paused process exits, original preservation, partial serial records,
corrupt files/archives/ledgers, ownership and CLI/archive limits. The campaign/radio
regression also covers unreadable trace finalization and preserved cleanup.
Full check passes 964 cases without skips and all shared checks; formatting and
CLI help pass. Existing Starlette/httpx deprecation remains. Host-only: no
wire/firmware/IDF build or physical port/reset/flash. All 19 original files remain
unchanged. Physical acceptance is open. See [policy, walkthrough and expected
checks](campaign_reruns_evidence.md). Next #115 exposes these shared controls in
the dashboard; physical #132 still needs applicable boards and peripherals.

## November 24 — Memory and source history views (#88)

Results now plots immutable memory/stage/buffer and source/backlog observations
through a bounded actual-row projection, with separate boot/sample/workload
minima, unknown true peak, absent PSRAM, visible gaps and coherent-clock guards.
The source view separates startup, nominal [3,60)-second assessment and bounded
drain, exposes overload as a valid negative finding and keeps receiver delivery
and independent clocks distinct. Stage/buffer pages are bounded at 32 rows;
full hash-checked evidence downloads retain every stored observation. Compatible
finite memory observer controls share the backend and current connection binding.
Saved chart histories never grow after disconnect or invent future observations.

Nine focused native/ASGI cases pass, including a 3,001-sample injected-clock window
with a one-sample peak, paging, missing tails, mixed clocks and corrupt records.
Full check passes 937 cases without skips and all shared checks; UI formatting
passes. Interactive browser checks used a clearly labelled isolated software
fixture, including observer collection/disconnect, long records, full download,
light/dark and mobile layout, with no captured console warnings/errors. Download
hash/count checks retain 3,000 source frames and 451 audits. Existing Starlette/
httpx deprecation remains. All 19 original files are unchanged. No physical port,
reset, flash, firmware/wire change or new IDF build. Physical qualification and
full MEM-01/VOICE-03 procedures remain open. See [views, checks and physical
instructions](workload_plots.md). Next #107 adds linked selected-case reruns and
verified campaign evidence exports; #115 adds campaign controls to the dashboard.

## November 24 — Owned physical campaign execution (#87)

Saved plans now execute through the existing diagnostic, partial serial, audio,
known-data and secure-voice services, with a separate atomic execution/case ledger
and exact saved order/batch/child links. Local work supports B alone. The campaign
holds one bench owner across active and paused states; other runs and connection
changes reject. Pause finishes the current case, resume retains its queue, and
cancel/failure preserves partial children and reason-codes unstarted cases.
Connections are enrolled by device/boot/host connection ID; same-boot reconnect
cannot resume old work or let old cleanup close the replacement.

Diagnostic reservations are linked before acceptance, and actual stopped results
remain available. Missing acceptance can expire the lease and force disconnect;
that produces interrupted/unconfirmed evidence, never an invented accepted ID or
idle claim. Final outcomes stay pending until cleanup finishes. A stop during
final cleanup waits rather than leaving a finished campaign cancelling. Startup
interrupts unfinished records without opening ports or automatically resuming RF.
All 23 full procedure references remain recorded as blocked while unavailable.

Full check passes 928 cases without skips and all lint/frontend/contracts/
repository/vendor checks; final 13 campaign cases, UI formatting and CLI help
pass. The final cases independently check actual payload order 2048/512/1024 for
the saved shuffle and nondefault reverse-direction data settings, plus local/
voice byte readback, lifecycle faults and restart/shutdown. Existing Starlette/
httpx deprecation remains. All 19 original files are unchanged. Host-only: no
wire/firmware/profile change, new IDF build, physical port, reset or flash.
See [controller walkthrough, commands and physical checks](physical_campaign_execution.md).

The verified next issue is #88, memory/source-history plots. Selected-case reruns
and exports are #107, and campaign dashboard controls are #115; earlier handoffs
that called #88 the campaign UI had the wrong issue number. Physical campaign
qualification and all full CDR matrices remain open.

## November 24 — Observed workload assessments (#82)

The host now saves typed raw source/queue and stage-memory evidence with immutable
hashes and source/schema fingerprints. Byte balances, complete-message masks and
actual frame traces reconcile independently. Startup, nominal [3,60)-second
cohort and bounded drain remain distinct; sent bytes never become delivery.
Optional receiver reference/archive verification checks every delivered slot and
zero hole. Cross-node delivery bitrate remains unavailable without calibration.
Missing frames/audits, pacing failures, telemetry loss and inconsistent counters
prevent a capacity pass; a completed overloaded source can retain a valid
infeasibility finding. Partial overflow bytes do not invent complete drops.

Memory reports retain actual preparation/workload/idle segments, sampled heap/
block minima, separate boot/window minima and observed buffer lifetimes. True
peaks and exact frees remain unknown, absent PSRAM stays unavailable and sampled
recovery deltas do not automatically qualify leak behavior. Shared API/CLI save
imports as unverified, collect durable observer events and read owned terminal
source pages before close. Bound readback retains partial failures/cancellation;
shutdown joins collectors before database close. Observation can surround an
existing local workload without taking its bench ownership.

Full check passes 915 cases without skips, plus lint/frontend/contracts/repository/
vendor checks. All 25 dedicated native/ASGI assessment cases pass, UI formatting
and CLI help pass; the existing Starlette/httpx deprecation remains. Host-only:
no wire/profile/firmware change, new IDF build, physical port or flash. All 19
original-checkout files remain unchanged. Full procedure execution, plots and
physical qualification remain separate; see [policy, commands, code walkthrough
and physical checks](workload_assessments.md). Next #87 executes saved campaigns.

## November 24 — Persistent physical campaign plans (#81)

Typed physical plans now save selected workloads, exact settings, repetitions,
directions, matched source seeds, stable seeded order and case/batch links before
execution. Local cases require one selected role; RF requires two distinct device
identities. The planner reuses current data/voice/diagnostic request models and
retains all 23 CDR procedure references with explicit unavailable-matrix blockers.
Large totals split into linked batches of at most 64 cases/1,800 declared seconds
without dropping cases. Oversized atomic cases and plans above 4,096 cases fail
before any partial save. Plans and schema/source/document fingerprints remain
immutable; cached readiness never authorizes later connection reuse.

API/CLI preview/save/list/reload work offline and preserve historical interrupted/
blocked campaigns in their original storage. Historical campaign expansion and
matched-seed rules were inspected; artificial packet-pacing estimates/execution
are not imported. The verified mixed example expands nine cases and a 600-second
planning reserve. Execution is still #87 and campaign dashboard integration #115; saving a
plan starts no hardware work.

Full check passes 889 cases without skips and all lint/frontend/contract/repository/
vendor checks. Final 24 planner cases, including the added documented example,
and a final 86-case planner/lifecycle/hardware-gate check pass; final lint,
contracts/repository and UI formatting pass. Existing Starlette/httpx deprecation
remains. Host-only: no wire hash or firmware change, no new IDF build, physical
port or flash. See [planner policy, example and checks](physical_campaign_plans.md).

## November 24 — Shared bound physical lifecycle (#75)

Radio, audio, files and local diagnostics now share one adapter for requests and
cleanup, bound to device, boot and a new host USB connection ID. Same-boot
reconnect cannot resume old work or let old cleanup close the fresh connection.
Cleanup attempts remain independent: a failed stop reply does not skip close or
fresh idle/key confirmation. Primary errors and per-step cleanup errors remain
separate; missing evidence cannot become a silent pass. Existing domain runners
retain their actual preparation, receiver-first arm and content checks.

Memory probes and crypto benchmarks now have durable host jobs, terminal results,
bounded hashed command traces and API evidence, with the existing device operation
ID plus a host_run_id. Active restart/shutdown is interrupted without resume;
shutdown joins acceptance writes before closing the port/store. Cancelled callers
retain bench ownership through cleanup. Failed audio readback preserves a
committed capture for explicit retrieval/deletion, while private unfinished work
retires and failed clips remain unavailable.

Twenty-one dedicated public adapter/Host/ASGI cases pass, including twelve RF
stage/following-work cases with and without a second cleanup fault. Final full
check passes 866 cases without skips and all lint/frontend/contract/repository/
vendor checks; a final 63-case recovery/provenance check and UI formatting pass.
The Starlette/httpx deprecation remains. This is host-only: no wire hash or firmware
change, no new IDF build, physical port or flash. Procedure fingerprints include
the actual shared sources without rewriting historical evidence. Physical
acceptance remains separate. See [common lifecycle and checks](common_physical_lifecycle.md).

## November 24 — Independent encoded source and bounded RF queue (#74)

A dedicated reserved task now produces eight encoded bytes per 20 ms for sixty
seconds, independently of RF/USB work. Four payload slots include partial and
active immutable borrows within 4,800 bytes. Whole-message overflow masks, actual
frame times, 5 Hz snapshots, missed intervals and bounded drain/discard accounting
remain readable until close. Terminal cleanup retires payload memory while
retaining bounded evidence metadata; an unjoined worker retains all dependencies,
reports SOURCE_STOP_FAILED and blocks new work until cleanup succeeds.

The same owned protected session carries up to twenty real 1,200-byte messages
with fresh sequences and retained exact retries. Receiver reassembly reuses its
prepared reservation after per-message failures. Sender completion and independent
receiver delivery remain distinct. A hashed 24,000-byte known-data evidence
archive preserves explicit holes; it is never a playable incomplete codec file.
The exact finite_message_execution_v3/08e34008… profile adds typed run.source
readback. Current numeric limits and immutable enrollment declarations keep fully
configured records within the existing 4 KiB bound.

Seventeen dedicated source cases and the full 845-case check pass without skips,
plus lint/frontend/contracts/repository/vendor checks and UI formatting. A final
32-case source/memory check covers the pre-release inventory ordering. Selected
V4.2/32 KiB IDF build passes: 0x73c50 bytes, 55% app free, 74,097 static DIRAM
bytes. The existing Starlette/httpx deprecation remains. All 19 original user
files still match their saved hashes. No physical port or flash was used.
Common host lifecycle #75, sustained-source procedure/assessment #105 and physical
qualification #136 remain distinct following work. See
[source walkthrough, accounting and physical instructions](fixed_rate_source.md).

## November 24 — Named sampled memory observations (#73)

A finite optional observer now records actual 100 ms periodic and additional
stage entry/exit snapshots, separate boot/measurement/workload minima, known
nonoverlapping requested buffers and observed lifetimes. Actual address regions
are classified as internal/PSRAM/unknown; addresses and payload bytes never enter
JSON. Provider/DSP/DMA/task/JSON internals and between-sample peaks remain explicitly
untracked. Missed periods, serialization/queue drops, allocation failures and host
history truncation remain visible. Owner loss stops observation without resume;
run close can leave it owned for a recovery window. Primary cleanup survives
observation allocation failure.

The independently gated stage_memory_observation_v1/4004d780… supplement adds
memory.start/status/stop and typed events through NodeSession. Static radio board
and IRQ references remain in enrollment, retaining current driver errors and
exact typed gates within 4 KiB. Configured all-peripheral tests include active RF,
a retained error and wide boot/clock fields. The procedure/plots follow #82/#88;
the full execution run-spec memory flag remains unsupported.

Twenty dedicated cases pass, including explicitly clocked 30-second idle/recovery
windows; final full `make check` passes 828 cases without skips, lint/frontend/
contracts/repository/vendor checks and frontend formatting. Selected V4.2/32 KiB
IDF build passes: 0x711a0 bytes, 56% app free, 73,841 static DIRAM bytes. No flash,
physical heap/stack/sampling-cost measurement or recovery qualification. Other
wire hashes and all 19 original user files remain unchanged. See
[memory reading order, limits and physical checks](memory_observations.md).

## November 23 — Reserved finite run lifecycle (#69)

Known data and committed encoded voice now reserve source/artifact/sender/
reassembly/ACK work before preparation completes. Receiver arm does not allocate
another work buffer. Both roles arm explicitly; sender start requires a fresh
five-second local arm, and the host checks receiver-first sequencing on its own
conservative clock. Preparation/run/reporting deadlines release resources even
under full telemetry. Failed driver arm/start retires the session. Stop/close/
lease/disconnect retire working buffers and keys while preserving committed files.
Initiating timeout/error/cancellation and cleanup errors remain distinct. Forced
ID-collision rollback now preserves an existing file it did not create.

Thirty-seven dedicated native/host cases pass. Final `make check` passes 808 cases
without skips, plus lint/frontend/contracts/repository/vendor checks and frontend
formatting. Selected V4.2 / 32 KiB-main-stack IDF build passes: 0x6f000 bytes,
57% app free, 73,841 static DIRAM bytes. Execution becomes the breaking
`finite_message_execution_v2` profile, SHA 04f50ab…; other wire identities stay
unchanged. No flash or physical qualification. All 19 original user files retain
their hashes. Clock calibration remains unavailable, with no retained calibration
state to claim invalidated; its later implementation must bind session cleanup.
See [lifecycle walkthrough and physical procedure](run_lifecycle.md). Named memory
observations and fixed-rate source remain following work under #73/#74.

## November 23 — Optional actual-state OLED (#37)

A fixed nonsecret node view now follows ownership/USB, finite capture/codec/play/
diagnostics and RF phases. An optional one-slot worker owns GPIO reset/Vext,
original text/bitmap rendering and bounded I2C writes; core serial control never
waits for display I/O. Failed writes stop without retry and report worker failure,
while recorded error symbols remain distinct from current state. Passive exact-
profile host observations reject incompatible/stale readiness; ready is an I2C
completion fact, never physical pixel qualification.

Eighteen dedicated C/serial/API cases cover the display. After rebasing onto
current main, full `make check` passes 771 cases without skips, plus lint/frontend/
contracts/repository/vendor and frontend formatting. The integration run exposed
a native test-port write after close; a subprocess regression reproduced the
crash, and the port now rejects writes under its lifetime lock before entering
destroyed C state. This changes the isolated fixture, not production USB handling.
Both V4.2/32 KiB IDF builds pass: normal OLED disabled
0x6ed10 (57% app free, 73,841 static DIRAM bytes), isolated audio/PTT/OLED enabled
0x73530 (55%, 75,661 bytes). Declared worker stack/queue are additional runtime
resources; physical high-water/serial/bus measurements remain open. Board profile
v3 adds reference-only GPIO36/Vext and SSD1315 metadata; matching table/Mermaid/PNG
and native bitmap were visually checked. Board SHA 1da5acc…; passive OLED SHA
e57d4c…; existing wire identities unchanged. Normal controls stay off; no flash.
See [OLED walkthrough and physical checks](oled_status.md). PCB prerequisite #1
and physical screen qualification remain open.

## November 23 — Host-armed finite PTT capture (#30)

Optional GPIO47 polling now starts only one explicitly host-armed fixed-length
capture after a stable release and press. Stop/lease/disconnect/deadline outrank
pending input; held rearm and duplicate commands cannot restart work. No DMA is
started/stopped while only armed. API/CLI reuse the ordinary bench/audio ownership,
PCM verification, WAV and cleanup. The exact `ptt_capture_v1` supplement is gated
independently; its fixed policy is fingerprinted to keep bounded enrollment.

Twenty dedicated native/API/CLI cases pass, including 80 admission allocation
failure positions with recovery, mismatched current/identity fingerprints and a
fully configured radio/audio/codec/PTT hello. The serial fixture no longer inflates
compact records with whitespace. Full `make check` passes 729 cases without skips,
plus lint/frontend/contracts/repository/vendor checks and frontend formatting. Both V4.2/
32 KiB IDF profiles build: PTT disabled 0x6e880, isolated microphone/PTT enabled
0x6e930, each 57% app free with static DIRAM 73,841 bytes. Normal configuration
remains off. No flash; PCB/GPIO47 switch acceptance remains unverified under #1.
Other wire fingerprints are unchanged. See [PTT walkthrough](host_armed_ptt.md).

## November 23 — Voice stage dashboard (#72)

The Voice page now controls the common reference/microphone workflow and inspects
verified source/encoded/recovered/decoded files, waveform/identity/counts, local
stage clocks, protected RF findings, comparisons and physical listening notes.
One-way latency and absent stage intervals remain unavailable. Saved-file
integrity is checked separately from historical delivery. Failed/cancelled work
retains its errors and never claims partial receiver playback.

Three new API inspection cases pass. Full `make check` passes 709 cases without
skips plus shared checks. Final file-identity/duration presentation changes also
pass the three inspection cases and frontend build/formatting. Browser acceptance with isolated native nodes covered both sources/
directions, loss/stop, navigation/refresh, notes, both themes and a 390 px layout
without page overflow. No console warnings/errors. No firmware/wire/build/flash
change or physical qualification. See [dashboard checks](secure_voice_workflows.md).

## November 23 — Shared secure voice workflows (#68)

Host/API/CLI now compose reference upload or microphone capture, verified local
codec preparation, common protected receiver-first transfer, separate receiver
decode/play and two labelled data comparison bases (equal encoded bytes versus
standard 64 bytes). Common radio readbacks occur after observed RF completion;
each RF child provisions fresh source keys through the existing private owner.
Job-created node artifacts retire after evidence retention; preexisting files are
preserved. Child-owner release and terminal-after-cleanup ordering prevent stage
races, and a cancelled stop caller cannot prematurely release the bench.

Twelve dedicated cases include both source types/directions, unavailable speaker,
source/RF failures and following-work recovery, API/CLI integrity/listening and
active shutdown without resume. Full `make check` passes 706 cases without skips,
plus lint/frontend/contracts/repository/dependency checks. Host-only;
no firmware/wire change or flash. See [secure voice workflow](secure_voice_workflows.md)
for reading order, comparison interpretation, commands and physical checks.
Dedicated dashboard follows #72; physical voice qualification remains #80.

## November 23 — Protected encoded message content (#64)

Committed encoded artifacts now use the existing protected message/retry/replay
path, with exact source metadata preflight, immutable borrowing, private receiver
output and complete hash-gated publication. Received codec manifests preserve
source ID/sample/frame metadata. Explicit decode/play remain separate; incomplete,
tampered and hash-mismatched content cannot publish playable input. Both-direction
lost-ACK retry delivers one complete clip. Source borrow and transfer/decode/play
cancellation recover cleanly.

Nineteen dedicated cases and final full `make check` pass: 694 total cases, no
skips, plus lint/frontend/contracts/repository/dependency checks. Selected V4.2/
32 KiB IDF build is 0x6e520, 57% app free; static DIRAM remains 73,841 bytes.
Execution SHA changes to b029707…; other wire identities stay unchanged. See
[protected voice content](protected_voice_content.md) for reading order, migration
and physical checks. No flash/physical acceptance. Next #68 adds common host voice
orchestration and clearly labelled matched data comparisons; #72 adds its UI.

## November 23 — Local codec provenance workflow (#45)

Shared host/API/CLI now retrieve and verify source, encoded and decoded artifacts
under one bench owner, retaining node stage results/timings and linked transfer
records. Explicit playback links require the same role/device/boot and full source
manifest; source-capture links also require hash agreement under artifact ID reuse.
Cancellation/failure preserves verified earlier files without round-trip success.
Codec results stay separate from existing audio DMA result fields.

Full `make check` passed 675 cases without skips, plus lint/frontend/contracts/
repository/dependency checks. Coverage includes 13 new codec and 25 existing audio
cases. No firmware source/build/flash changes in this issue. Matching #41
codec firmware remains required; physical voice, RF and instrument checks remain
open. See [workflow, reading order and physical checks](codec_provenance.md).

## November 23 — Complete-artifact codec decoding (#41)

Added finite fresh-state decoding into a separate hash-published recovered PCM,
explicit final-padding trimming, typed host tracking and before/ready/after heap
snapshots. A reproduced upstream process-global phase generator now belongs to
each codec context through a recorded vendor patch; repeated/interleaved contexts
are independent. Cancellation, ownership loss, timeout, allocation/final-hash
failure and duplicate commands preserve bounded cleanup and a following valid
clip. No implicit playback or lossless PCM comparison.

Focused 152 and full 662 cases pass without skips; selected V4.2/32 KiB IDF build
0x6def0, 57% app free. Exact codec supplement changed; other wire digests remain
unchanged from #36. See [decoding walkthrough and checks](codec_decoding.md).
No flash or physical codec/voice qualification. B remains on its original audio
image; A/printed PCB revisions and a successful deployment backup remain pending.
Next #45 adds shared API/CLI codec workflow with saved three-file provenance.

## November 23 — Finite committed-PCM encoding (#36)

Added a portable one-frame-per-step encoder with fresh Codec 2 state, immutable
source borrowing, separate hash-published output, partial counts/timing and bounded
stop/lease/disconnect/deadline/acceptance-failure cleanup. The shared serial session
negotiates the new compact codec profile and tracks its typed terminal result;
GUI/CLI workflow controls and decoding remain separate issues. Full/partial
reference clips match a separate public-library encoder; 24,000 samples produce
150 frames/1200 bytes and repeated fresh-state clips match.

Final `make check` passed 625 cases without skips plus lint/frontend/contracts/
repository/dependency checks; the focused command passes 141. Selected V4.2/32 KiB
IDF build: 0x6d870 bytes, 57% app free, +3840 bytes above corrected #29. Artifact
manifest compatibility changes; codec uses its own exact supplement fingerprint.
Existing control/diagnostic/audio/RF identities remain unchanged. See
[encoding review and physical checks](codec_encoding.md). No flash or physical
codec/voice qualification. B remains on the original audio image after the failed
backup attempts; A and printed PCB revisions remain unobserved.

## November 23 — Pinned Codec 2 mode 3200 (#29)

The main image now builds the pinned 1.2.0 codec/DSP subset and queries its actual
160-sample/64-bit/8-byte frame format once at startup. Safe capability metadata
reports the dependency version/revision/options and library readiness; codec
operations remain unavailable pending #36/#41. A recorded local patch corrects
partial-constructor leaks/asserts without changing signal processing/codebooks.
All eleven actual allocation failures release temporary state, then permit a
fresh query. Sources, codebook generation and LGPL/KISS FFT notices are retained.

Final `make check` passed 604 cases without skips plus lint/frontend/contracts/
repository/resource-hash checks; focused codec/control checks passed 94. The
selected-board IDF build passed: image 0x6c970, 58% app partition free, 29,936 bytes
above #63. Whole-image static DIRAM use is 73,841 bytes; native constructor peak
is not target heap evidence. No flash. See [Codec 2 review and checks](codec2_dependency.md).
The target compiler reports an 8272-byte constructor frame; the default main-task
stack is now 32 KiB with an enabled-codec build guard. The old 8192-byte cached
profile correctly fails; the 32 KiB V4.2 rebuild passes with unchanged image size.
The attempted 16 MiB backup failed twice at12,288 bytes, so no image was installed;
B reconnected at boot104 with the original audio fingerprint.

Static transport/workload bounds and codec source details are now enrolled only
in hello, keeping configured audio+RF health within 4096 bytes. Current flags,
operative profiles, applied settings, errors and measurements remain in health.
The direct missing-reply regression and full 604-case suite pass.

Physical backend8000 now identifies B `esp-f85b1ba27744:104` running the original
local-audio build (`a5ecf08a…`), with RF disabled. A has not appeared in USB inventory;
printed PCB revisions remain unknown. No physical RF/codec qualification claimed.

## November 23 — Protected host sessions (#63)

The shared GUI/CLI backend now provisions fresh independent source keys, retires
its private owner after setup, records allowlisted setup facts and rejects
secret-bearing metadata at storage/export/API boundaries. Protected messages use
the existing receiver-first/readback/cleanup path. Observed RF arrivals, node
reported authenticated fragments, rejection stages and accepted ACKs remain
separate. Explicit accepted-ACK events require the new execution fingerprint.

Full `make check` passed 587 cases without skips, lint, production frontend,
contract and repository checks; formatting passed. The selected-board ESP-IDF
image built (0x65480 bytes, 60% app free), without flashing. Isolated native-C
browser acceptance verified A→B 321 bytes with three authenticated fragments and
three accepted ACKs, B→A 161 bytes without ACKs, exact readback and idle cleanup.
Mobile width 390 had no horizontal overflow; the console had no warnings/errors.
These are software fixtures, not physical RF results. The delivered-drain clock
race and repeated schema generation during live polling were reproduced and
fixed through public regressions. See [review and checks](protected_host_sessions.md).
Physical #67 and board revision/installation checks remain pending.

## November 21 — Radio execution contract (#3)

The selected execution commands now have explicit per-command capability metadata,
exact host compatibility checks, shared literal lifecycle/settings/timestamp
examples and generated firmware metadata. New work requires current radio-ready
health; declared cleanup remains available after failure. Existing control,
diagnostic, artifact and audio digests remain unchanged. RF handlers are not yet
advertised. See [radio execution](radio_execution.md) and
[batch handoff](tasks/milestone_3_to_8_batch.md). No board is connected; physical
RF acceptance remains open. `make check` passed 366 tests with no skips, lint,
frontend build, generated-contract and repository checks.

## November 21 — SX1262 initialization (#12)

Added the pinned Semtech driver, bounded portable GPIO/SPI/time boundary, explicit
V4.2/V4.3 board selection, real status-based availability and standby/front-end
shutdown on failure. Default builds leave RF pins untouched. V4.3 plus the old
GPIO5 microphone capture profile fails at build time. Native checks cover actual
driver calls, absent/stuck/failing buses and repeated recovery; physical radio
qualification remains pending. See [driver details](radio_driver.md). Full `make check` passed 373 tests without
skips; an additional command-rejection native case passed afterward. Default and
V4.3 ESP-IDF builds passed; V4.2 selection is also checked before publishing.

## November 21 — Applied modem settings (#15)

Firmware now advertises only `config.set` from the execution profile. Strict
radio/link validation precedes all SPI effects; status-confirmed settings and a
revision are returned and reported in health. Exact sync-word/type readback,
invalid-request atomicity, duplicate handling, allocation-failure safety and
failed-driver availability withdrawal are covered through the real C core. Host
requests require fresh advertised support and typed applied results. Full
`make check` passed 378 tests without skips; the ESP-IDF build passed. No RF hardware or radiated-power measurement was
performed. [Details and later checks](radio_driver.md#modem-configuration-15).

## November 21 — Finite transmit driver (#19)

Added bounded exact-byte frame transmission, copied original/attempt references,
node-local command/TX-done observation times, finite chip/software deadlines,
retained one-shot terminal results and standby/front-end cleanup. Native cases
cover completion, missing/unexpected/timeout IRQs, I/O failure, cancellation,
consumer pressure and following transmission. Full `make check` passed 384 tests
without skips; ESP-IDF build passed. These are driver boundaries; operator
`run.start` is still unavailable pending RX and message integration. No board or
RF measurement was used. See [finite transmission](radio_driver.md#finite-transmission-19).

## November 21 — Finite receive driver (#20)

Added finite RX windows, exact valid FIFO bytes/offsets, RX-done polling observation,
PHY CRC/header state and fractional RSSI/SNR. Bad/oversized/empty frames remain
failed observations; missing frames have no signal values. Timeout/cancel,
retained-result pressure and rearm are covered; SPI failure withdraws readiness
until reinitialization. Native radio cases passed 24 scenarios and the ESP-IDF
build passed (0x4d630-byte image, 70% app headroom). Full `make check` passed 393
tests without skips, lint/frontend/contracts/repository checks. No board was
connected. Operator RF run support is still unavailable pending frame/execution
integration. See [finite reception](radio_driver.md#finite-reception-20).

## November 21 — Single-fragment DATA and finite node lifecycle (#25)

Added explicit-endian header/source-vector matching and exact once-only known-data
validation, plus real session/prepare/arm/start/stop/summary routing. The initial
node limit is one unprotected known-data message, one fragment (at most configured
capacity, 215-byte ceiling), within 30 seconds. Source/recovered artifacts reuse
verified RAM storage; bad frames cannot publish a delivery. Ownership loss clears
incomplete work and sessions. The physical serial reader accepts only negotiated,
known-run RF observations. [Current behavior and checks](radio_execution.md#implemented-single-message-subset-25)
explain the limits; host workflow/dashboard and physical qualification are pending.
Full `make check` passed 408 tests with no skips; ESP-IDF built successfully.
The original checkout's 19 preserved files still match their saved SHA-256 values.
No ESP was connected.

## November 22 — Receiver-first host radio workflow (#27)

Added a shared physical backend/API/CLI for one-message known-data bring-up. It
requires distinct compatible peers, matching applied settings and complete
preparation, arms RX before TX, retrieves actual files and independently verifies
bytes/hashes. Raw records, summaries, source fingerprints, linked readback traces
and hashed exports preserve partial outcomes. Verified bytes and missing telemetry
remain distinct. Stop/cleanup races and uncertain session-open recovery are covered;
restart never resumes. `make check` passed 424 tests without skips, including 16
new host-radio cases, lint/frontend/contracts/repository checks. No board access
occurred; physical qualification and dashboard controls remain pending. See
[operating/review guide](physical_radio_runs.md).

## Current source capabilities

- November 8 GitHub planning setup: repository labels, eight capability milestones
  and a private development/validation Project organize remaining work. The setup
  branch adds issue/PR forms, the scoped backlog snapshot and an optional status
  reconciliation tool/workflow. See [GitHub workflow](github_workflow.md). These
  are planning resources; no new firmware behavior or physical qualification is
  established. Seven focused status-sync tests, Ruff/format checks, form/workflow
  YAML parsing, all-23 coverage/dependency checks, local documentation links and
  repository/GPIO checks passed. Automation needs a dedicated Project credential
  after merge. No board access, firmware build or experiment execution occurred.

- November 8 commit checkpoint: at the user's request, the Milestone 1 software,
  native checks, host/dashboard integration, agent cleanup and modular firmware
  layout are recorded in separate Conventional Commits. Earlier "uncommitted"
  notes below describe the implementation checkpoints before this request.
  The previous 147-test and firmware-build verification applies to this source;
  physical acceptance remains open. No push or hardware action is part of committing.

- November 8 instruction/layout cleanup: consolidated nine AGENTS.md files into
  five (root, firmware, testbed, frontend and contracts), merging unique guidance
  and removing duplicate documentation/hardware/test/main-target copies. The agent
  workflow now maps authoritative documents rather than repeating project rules.
  Main firmware has `platform/`, `transport/`, `control/`, `protocol/` and
  `generated/` modules; its 16-line entry composes them. CMake, native test paths,
  generated-header output and live documentation were updated together. All shared
  schemas, vectors/defaults and generated digest contents remain byte-identical.
  `make check` passed **147 tests** (74 native firmware cases), lint, frontend build,
  contract generation and repository checks; the ESP-IDF build passed with image
  size 0x3a560 and 77% app-partition headroom. Documentation links and Git whitespace
  checks passed. No physical port access, flash, reset or commit was performed.
  See [architecture](architecture.md#main-firmware-layout) for the implemented tree.

- November 8 delegated Milestone 1 implementation: main-node source now provides
  strict bounded NDJSON, generated control-profile identity/health, correlated
  errors/replies, five-second ownership, duplicate-command caching/high-water
  fences and an actual bounded asynchronous memory probe with cancel/deadline/
  disconnect/lease cleanup. USB output has one writer, bounded priority queues
  and explicit counters; ordinary application logs are silenced after setup.
  The host recognizes exact diagnostic or main-control schemas, retains observed
  operation results and exposes shared GUI/API/CLI start/cancel controls. Existing
  partial IF-01 checks also accept the main-control profile. No RF/audio/security
  capability is advertised. See [review and acceptance](milestone_1_review.md).
  No flash, reset or physical serial access occurred. These changes remain
  uncommitted and are not the image observed previously on boot 46. Hardware
  acceptance and printed revision remain open.
- November 8 final software verification: `make check` passed **147 tests**
  (including 74 native firmware cases), Ruff, production frontend build,
  generated-contract checks and repository checks. Frontend formatting and Git
  whitespace checks passed. ESP-IDF v6.0.2 built the final main target successfully:
  image size 0x3a4f0 bytes, 77% of its 1 MiB app partition free. The local/default
  main-task stack is 8192 bytes and cJSON depth is eight. One existing
  Starlette/httpx deprecation warning and upstream Kconfig notes remain.
  Final interactive browser QA used a temporary native-C fixture only, with
  fixture-only ports, and verified bounds/completion/cancellation, inspector
  fingerprints/counters and zero visible gaps/drops. A screenshot was captured.
  None of these checks supplies new physical board evidence.

- November 8 serial bring-up: main-node source installs the USB Serial/JTAG
  driver, reads 128-byte chunks with a 20 ms timeout and keeps periodic
  health responsive. Terminal inspection showed received byte chunks while
  health advanced. The user then added a static 4096-byte LF/CRLF line buffer,
  discard-through-LF handling and an oversized-line counter, and reported
  the basic line test working with an explicitly LF-configured monitor.
  The installed monitor defaults to CR for the ESP32 target and converts
  Ctrl+J to CR; parser inspection reproduced that conversion. Manual tests
  use python -m esp_idf_monitor with --eol LF. Oversized-line recovery and
  framing boundary cases remain physically unverified. The delegated implementation
  above supersedes this parser-only stage; cJSON and Milestone 1 control are now
  present in source, with native boundary checks. Firmware remains uncommitted.
- November 7 identity/health follow-up: inspected source and terminal output
  confirm uptime, NVS initialization, a persisted unsigned 32-bit boot counter
  in the existing lora_diag namespace, and device:counter boot IDs. Observed
  boots advanced from 26 to 27, with boot 28 also captured later. During the
  visible 14-second idle health window, uptime advanced by 1,000,000 us per
  sample and memory stayed at 391,631 internal / 2,095,000 PSRAM free bytes.
  Startup also reports project/version/build metadata and a full 64-character
  ELF SHA-256 after setting APP_RETRIEVE_LEN_ELF_SHA=64 in local configuration
  and sdkconfig.defaults. Firmware C and the hash-length defaults change are
  uncommitted user work. CMake now hashes the board-profile JSON and supplies
  BOARD_PROFILE_SHA256 through the compiler command line; the generated compiler
  definition matches the reference file. A subsequent build completed and boot
  30 was observed running health logs. This identifies a reference file, without
  applying its GPIO assignments. Printed revision and structured serial control
  remain open. These are
  bring-up observations, not full milestone 1 or IF-01 qualification.
- November 7 PSRAM bring-up: terminal inspection confirmed initialization and
  detected capacity 2,097,152 bytes; free PSRAM 2,095,000 bytes; largest PSRAM
  block 2,064,384 bytes. Internal free heap was 395,431 bytes and largest
  internal block 294,912 bytes. Local sdkconfig enables Quad PSRAM at 40 MHz,
  startup initialization and memory testing. The user saved these settings in
  sdkconfig.defaults; read-only comparison confirmed they match. A USB power
  cycle and reopening the monitor restored startup output after reset attempts
  showed only boot output; the root cause of that interruption remains undetermined. This
  establishes startup availability, not sustained buffer/audio validation.
- November 7 internal-memory bring-up: inspected main-node source reports free
  internal 8-bit heap and largest allocatable block. The latest inspected build
  completed successfully. User-provided startup logs report 398,456 free bytes
  and a 335,872-byte largest block. These are startup observations, not workload
  capacity or audio validation. This baseline preceded PSRAM enablement.
- November 6 USB inventory observation: Espressif USB JTAG/serial device at
  `/dev/cu.usbmodem101`, serial `F8:5B:1B:A2:77:44`, matching `esp-f85b1ba27744`.
  No serial connection or firmware handshake was performed. See `hardware/README.md`.
- Python/FastAPI backend, React dashboard, CLI, SQLite evidence and exports remain.
- One physical node, A or B, is enough for serial/local checks. Two distinct devices
  are required for RF/link procedures. MEM-01/OPS-01 expose local versus RF requirements.
  Future campaigns must derive node requirements from their selected cases.
- Simulator devices, synthetic run/campaign engines, simulation controls/CLI and
  simulation presets were removed. Old execution endpoints reject with HTTP 410;
  saved historical records remain readable/exportable with their original provenance.
- A bounded physical diagnostic check covers identity, ownership, idle status,
  advancing uptime and observed protocol/telemetry counters. It accepts one node
  by default or explicitly selected A/B nodes in sequence. Command/reply evidence,
  source/schema/profile hashes, partial results, cancellation and exports are retained.
  This is partial IF-01 coverage; full IF-01 qualification remains open.
- All other physical procedure runners remain blocked. Connecting two boards never
  substitutes for missing RF/security/audio firmware or a physical execution adapter.
- Numerical budget calculation, deterministic known-data/public-vector checks,
  reference WAV ingestion/inspection/playback and historical analysis remain.
- Separate diagnostic firmware provides the diagnostic subset. The main-node
  app_main now logs startup, ESP-IDF version, eFuse-derived device ID and numeric
  reset reason. November 6 flash output verified writes for device
  `esp-f85b1ba27744` on `/dev/cu.usbmodem2101`; after IDF Monitor reset via
  Ctrl+T then Ctrl+R, the user reported expected logging. Physical RESET had
  interrupted USB with Errno 6. This describes the earlier startup image, not the
  later unflashed control implementation above. RF, encryption, replay, ACK/retry,
  timing and audio remain unavailable. USB port names may change.
- No new physical RF/audio measurements. November 4 user report: one node is
  connected to the laptop and microphone/amplifier GPIO wiring is complete.
  Microphone L/R is GND, amplifier SD/MODE and GAIN are 3.3 V (6 dB hardware gain).
  Speaker rating remains 8 ohm / 1 W; GNSS is unused; PTT is assigned GPIO 47.
  Speaker/PTT operation, printed revision, rail headroom and audio operation remain
  unverified. See `hardware/README.md` for the current reported wiring.
- Firmware development now follows the capability roadmap in
  [node development plan](node_development_plan.md). The earlier proposed five-test
  code draft was interrupted in temporary staging and was not installed, built or
  flashed. The main-node startup logging above was implemented separately by the
  user during manual learning steps.

## Documentation checkpoint (November 7)

The documentation commit includes the capability roadmap, agent guidance, wiring
references and observed startup/memory results. Main-node C source and
sdkconfig.defaults remain separate uncommitted user work at this checkpoint;
the reported firmware behavior describes that inspected working tree and the
board image. At that checkpoint uptime logging was proposed but not implemented;
the later observations above supersede that implementation status.

Documentation checks: repository resources/GPIO checks, 19 local link targets
across 12 changed Markdown files and Git whitespace checks passed. The wiring
PNG was visually inspected. No new host tests or firmware builds were run for
this documentation-only change.

## Earlier physical-only cleanup verification

- Physical-path and retained conformance/audio regression suite: **73 passed**.
  Tests use isolated serial peers, not physical ports. Existing Starlette/httpx
  dependency deprecation warning remains.
- `make check`: passed (tests, lint, production frontend build, generated-contract
  consistency and repository checks). Frontend formatting also passed. Shared
  defaults, conformance vectors and generated schema/digests remain unchanged.
- Interactive browser verification unavailable: computer-use browser inventory is empty.
- No firmware changes, flash, physical port access, hardware experiment, commit or push.

## Historical consolidation verification (October 31)

These checks predate the physical-only cleanup. They do not describe current
simulation features, which were removed. Completed after consolidation:

- Full host suite: **99 passed** in 72.38 seconds. One existing dependency
  deprecation warning concerns Starlette TestClient's httpx integration; no lock
  versions were changed to suppress it.
- Ruff: passed for host source, tests and shared scripts.
- React/TypeScript production build: passed.
- Generated-contract read-only check: passed. Diagnostic schema digest and C header
  remain byte-for-byte identical to the imported baseline.
- Repository resources and nonconflicting planned external GPIO assignments: passed.
- Active local Markdown links: checked, no broken targets.
- Isolated ASGI smoke: built dashboard HTML/assets, state and diagnostic schema
  endpoints served successfully. This is not interactive browser verification.
- Main node scaffold: built successfully with ESP-IDF v6.0.2 / ESP32-S3 / 16 MiB
  flash defaults. app_main remains empty; no RF/audio capability is established.
  ESP-IDF emitted nonfatal upstream Kconfig default-value notes.
- Default profile, public vectors, diagnostic schema/header and both dependency
  locks are unchanged. User scaffold CMake/C source files are preserved byte-for-byte.
- Build output, local sdkconfig, dependencies, environment and migration backups
  were checked against ignore rules.

No flash, physical port access, hardware experiment, Git commit or push was performed.
The command results are retained locally in `local/migration/verification.json`.

## Next work

1. Use [node development plan](node_development_plan.md) as the node capability
   work order. Confirm the printed board revision against the reference profile;
   then review and physically validate the implemented control/operation foundation
   using [Milestone 1 acceptance](milestone_1_review.md).
2. Bring up artifact transfer, known-reference speaker playback and microphone
   capture locally. Develop radio/link work alongside audio when the second node
   is available; add host integration with each real capability.
3. Build message transport, security, codec/secure voice, integrated recovery and
   measurement capabilities. Use the experiments to check complete coverage rather
   than creating separate firmware implementations for each experiment.
4. Complete the full physical procedure matrices as capabilities become ready.
   Preserve all 23 entries and their negative/recovery/evidence obligations.

## November 15 — Artifact interface definition (#2)

Defined `artifact_transfer_v1` for the six existing local artifact commands, with
strict arguments/results, four slots, 131072 bytes per file, 262144 reserved bytes
and 1024-byte chunks. Typed examples/checks preserve identical-chunk retries,
CRC/Base64/length validation, PCM counts, cleanup rules and committed lifetimes.
The host blocks missing/mismatched support before serial writes and validates
replies for explicitly advertised support. The three existing wire schemas and
firmware digests remain unchanged. Current firmware still advertises no artifact
transfer; storage, chunk handlers, final commit/readback and audio are not added.
`make check` passed 182 tests (35 new contract/session cases and the existing
74 native firmware cases), Ruff, the dashboard build, generated-contract drift
and repository checks. Frontend formatting, Markdown targets and Git whitespace
checks passed. Nine existing contract/profile/vector/header files are byte-identical
to main. The existing Starlette/httpx warning remains. No physical port was opened
and no board was flashed/reset by this contract work; firmware sources/headers are
unchanged, so an ESP-IDF rebuild was not required.

## November 15 — Bounded artifact reservations (#11)

Main firmware now implements `artifact.begin`, `artifact.list` and `artifact.delete`
through a portable RAM store: four slots, 131072 bytes per file and 262144 reserved
bytes total. Reserve the entire declared size, retain metadata without exposing
unfinished bytes, reject in-use deletion and free temporary reservations on claim
release, lease expiry or detected disconnect. Failed allocations/reply construction
leave existing files unchanged; exact command retries do not allocate/free twice.
Hello/health advertise only these three commands with generated artifact profile
metadata; health reports reserved bytes. Existing wire schemas/digests are unchanged.

`make check` passed **220 tests**, including **112 native C cases** (38 new artifact
cases), Ruff, the production dashboard build, generated-contract and repository
checks. Frontend formatting, local documentation links and Git whitespace checks
passed. ESP-IDF v6.0.2 built the main image: 0x3b3c0 bytes, 77% app-partition free.
All twelve existing contract/profile/example/header files match main byte-for-byte.
The existing Starlette/httpx warning and upstream Kconfig notes remain.

No physical port was opened or board flashed/reset. A native fixture explicitly
seeds committed/failed state only to test store lifetimes and consumer protection;
it does not validate final commit/hash or physical audio. Upload chunks (#14),
commit (#18), readback (#22), host workflow (#26) and RF-session-close integration
remain separate work. See the [walkthrough and checks](artifact_transfer_contract.md#reservation-implementation-and-review-11).
The user delegated remaining M2 implementation one issue/branch/PR at a time, with
small Conventional Commits, explanations and tests. Stop at each review-ready PR;
the user merges and confirms before the next issue starts. Physical checks require
coordination and their own evidence.

## November 16 — Artifact chunk admission (#14)

Added canonical Base64 decoding, CRC-32/ISO-HDLC and bounded contiguous chunk
writes. Matching written ranges can be retried with fresh identities without
rewriting/advancing; gaps, conflicts and partial appends fail unchanged. Writes
follow reply/cache admission, including under injected JSON allocation failures.
`make check`: 240 passed (20 new native cases), Ruff/frontend/contracts/repository
checks passed. Main ESP-IDF build: 0x3c0c0 bytes, 77% partition free. Original
flash backup verified; fresh pre-M2 snapshot running before the first batch flash.
No physical chunk qualification yet. User now authorizes builds/flashes/testing
and all remaining M2 PRs prepared as a stack without waiting for intermediate
merges. This supersedes the prior stop-after-each-PR instruction. All documented
audio wiring is confirmed; user is away, so listening/speech observations remain
for later. Printed board revision is still unobserved.

## November 16 — Verified artifact commit (#18)

Complete RAM bytes are hashed before immutable commit; short uploads remain
unfinished and incorrect final hashes become failed. Private prepared outcomes
are published only after reply/cache admission. Committed files survive release;
failed files require delete/restart. Removed the seeded committed-state fixture:
consumer guards now use actual upload and commit. `make check`: 250 passed,
including 10 new commit cases, lint/frontend/contracts/repository checks. Main
ESP-IDF build passed: 0x3c2c0 bytes, 76% app partition free. Physical validation
awaits completion of the fresh flash snapshot and the cumulative readback image.

## November 16 — Committed artifact readback (#22)

Added bounded reads with actual lengths, canonical Base64, CRC-32 and exact EOF.
Incomplete/failed/deleted files remain unreadable. All six artifact commands are
now advertised; their existing schemas/digests are unchanged. `make check`: 267
passed, including 17 new readback cases; lint/frontend/contracts/repository checks
passed. ESP-IDF build: 0x3c890 bytes, 76% app partition free. Fresh 16 MiB flash
snapshot SHA-256 verified, cumulative image flashed without NVS/eFuse changes.
Physical identity/schema/ELF matched and initial 1/1024/1025/48000/131072-byte
round trips passed. Negative/capacity/recovery checks are still being finalized.
Full M1/audio qualification remains separate; no operator listening is claimed.

## November 16 — Shared host artifact workflows (#26)

Added background upload/download jobs with exact readback length/bytes/SHA-256,
verified-only file persistence, bounded raw evidence/provenance and API/CLI
list/delete/progress/content/cancel. Restart records interrupted work without
resuming it. Cancellation retains the serial write lock until its bounded write
finishes, then cleans up; uncertain cleanup disconnects to release ownership.
`make check`: 290 passed (23 new host cases), lint/frontend/contracts/repository
checks passed. Firmware unchanged from #22. Physical host workflows passed at
1/1024/1025/48000 bytes plus cancellation/cleanup/recovery. Cumulative firmware
checks also passed full 131072-byte readback, raw negative/retry/hash/capacity
cases with zero framing errors/event gaps. Raw reports/stores/backups stay ignored
under local/m2-batch. Full audio/M1 physical qualification remains open.

## November 16 — Node file inspector (#33)

Added upload/list/retrieve/delete and verified host-byte saving in the node detail
view, with live progress, hashes, retained failure/cancel findings and exact
server-computed readiness. Disconnected, unsupported, busy, incomplete and in-use
actions are gated. Fixed a browser-observed fast-completion refresh race and
ignore stale list responses. `make check`: 293 passed; frontend build/format and
repository checks passed. Actual browser/node upload/retrieve/save at 1025 bytes
matched exact hash/bytes; invalid-ID failure, 131072-byte upload cancellation at
4096 bytes with cleanup, deletion, offline gating/history and reconnect passed.
QA server stopped and port released. Artifact image ran with advancing health and
zero observed gaps/framing errors through roughly six hours before intentional
reconnect; this is limited observed control evidence, not full M1/audio closure.
Screenshot: Codex visualization m2-file-inspector.png. Next is #23 playback.

- November 16 #23: implemented explicit per-board finite local PCM playback, committed-file pinning, fixed 1/8 software amplitude, configured 6 dB hardware gain, DMA completion/source counts and bounded stop/ownership cleanup. Separate audio supplement preserves existing schema digests. Full checks passed 310 tests with no skips, lint/frontend/contracts/repository checks; audio-enabled IDF build passed. Physical hearing, printed revision and instruments remain unobserved. See [audio behavior and checks](node_audio.md).

- November 16 #24: finite INMP441 left-slot capture converts 24-bit input to signed-16-bit LE without added gain, discards declared startup frames and publishes only complete hash-committed PCM. Capture failures/cancel stop DMA then remove partial reservations. Full checks passed 336 tests (43 audio), no skips, plus lint/frontend/contracts/repository; IDF image 0x43e90 with 73% free. Cumulative identified-board playback/capture counts, independent hashes, sequential/cancel/recovery passed on boot 60 with zero observed framing errors/event gaps. Printed revision, speech response, listening and instruments remain pending. See [audio checkpoint](node_audio.md).

- November 16 audio signal finding: inspecting captured PCM revealed all-zero samples. A minimal physical probe reproduced it; raw left/right slots were also zero after startup, so conversion/slot selection alone does not explain the observation. DMA counts/hashes pass but microphone response is unverified. Raw counters and evidence are retained. Physical supply/ground/data/clock/breakout investigation and speech/listening remain pending; #42 must stay incomplete.

- November 16 #32: shared physical audio jobs now expose capture/play/retrieve/stop through API/CLI, reuse verified file downloads, wrap unchanged PCM as WAV, inspect count/hash/waveform/silence/clipping and retain separate operator listening notes. Cancellation, lost-result idle reconciliation, live capability loss and interrupted restart preserve errors/evidence. Full checks passed 360 tests, including 24 new host cases, no skips; lint/frontend/contracts/repository checks passed. Actual host 24000-sample WAV/hash, explicit all-zero warning, quiet playback driver completion, cancel and recovery passed. Microphone response remains unverified. See [host audio workflow](node_audio_workflows.md).

- November 16 #38: node inspector now exposes shared local capture/play/stop, verified waveform/count/hash/silence/clipping findings, file playback/WAV inspection and separate listening notes/laptop preview. Busy/unsupported/previous-boot controls gate explicitly; reconnect starts with fresh health age. Full checks passed 361 tests (25 host audio), no skips, plus final frontend build/format. Real-board browser capture/play/cancel/error/recovery and actual disabled-firmware gates/history passed; audio image restored and port released. WAV endpoint bytes verified; in-app download location, light/mobile visual QA and acoustic/electrical qualification remain unconfirmed. See [UI check steps](local_audio_ui.md).

- November 16 #42 partial qualification: prepared a deterministic quiet PCM/WAV and operator packet, read-only bounded evidence collection/consistency checks, attended procedure and compact source evidence manifest. Full checks passed 383 tests (22 packet checks), no skips, plus lint/frontend/contracts/repository. Actual current-image bad CRC/SHA, odd PCM and unfinished-play rejection plus valid playback/capture recovery passed on boot69; all microphone samples/raw slots remain zero. Actual automated recovery evidence is copied into the ignored packet. Operator listening/speech response, printed revision, instrument observations/limitations and physical USB recovery #21 remain pending. #42 stays open/draft; no complete hardware qualification is claimed. See [physical audio review](milestone_2_audio_review.md).

This November 16 entry records the historical checkpoint, including its then-open/draft qualification status. The November 22 soldered-protoboard follow-up below records later nonzero microphone response for that assembly; it does not erase the earlier evidence or establish full qualification. Issues #42 (physical audio qualification) and #21 (physical USB recovery) remain open. Merging the preparation tooling is not hardware qualification.

## November 22 — Radio dashboard (#34)

Experiments → IF-02 now exposes the shared one-message radio backend with live
preflight, start/stop, direction/modem settings, exact byte/hash findings, actual
receiver signal, retained history and evidence downloads. Missing peers, occupied
bench and invalid settings disable start. Full IF-02 and hardware qualification
remain pending. Browser checks used isolated real C cores with test-only serial/
SPI boundaries; both directions, missing observation versus verified bytes,
shared ownership, cancellation/idle cleanup, missing peer and light/dark/mobile
layout passed. Corrected a narrow-screen experiment grid overflow. No physical
port was opened.

`make check` passed 424 tests without skips plus lint, production frontend build,
generated contracts and repository checks; frontend format check passed.

## November 22 — Fragment planning (#28)

Added bounded, allocation-free packet planning and exact 40-byte header/body
encoding at 65,536 useful bytes/4,096 fragments, with sequence exhaustion checks
and 199-byte protected capacity. Existing single-frame encoding uses this public
module. Protected headers reserve a full tag; complete protected output remains
unavailable until GCM exists. Boundary/max/rejection checks compare independent
wire vectors and exact reconstructed bytes. Operator execution is still limited
to one fragment pending reconstruction and scheduling. No board is connected.
See [limits and checks](radio_fragments.md).

`make check` passed 435 tests without skips, lint, frontend build, contracts and
repository checks. The selected-board ESP-IDF build passed (0x51100-byte image,
68% app partition free); no flash or physical serial access occurred.

## November 22 — Bounded receiver reconstruction (#35)

Added opaque one-message reconstruction with fixed session/roles/expected hash,
bounded allocation/deadline, exact missing-index pages, reorder/duplicate handling
and once-only hash-verified output. Failures/cancel scrub and release bytes while
retaining missing indexes; old IDs cannot restart. Late conflicting packets leave
already borrowed delivered bytes valid. Existing single-frame reception now uses
the canonical multi-fragment parser. Multi-fragment scheduling/advertisement and
physical RF acceptance remain pending. See [reconstruction](radio_fragments.md).

`make check` passed 447 tests without skips plus lint, production frontend build,
contract and repository checks. Selected-board ESP-IDF build passed (0x511e0-byte
image, 68% app partition free). No physical port was opened.

## November 22 — Referenced ACKs (#40)

Added canonical ACK matching and a bounded receiver scheduler with fresh ACK
sequences, one pending response, 16 exact frame-hash cache entries and a declared
retry horizon. Wrong/unknown/stale references cannot match; replay classification
never schedules ACK. An eligible identical retry re-ACKs without another insertion
or delivery. Protected ACKs and full operator ACK/retry support remain unavailable
until security/scheduler integration. See [reliability](radio_reliability.md).

`make check` passed 452 tests without skips plus lint, production frontend build,
contract and repository checks. Five ACK-focused cases also passed after aligning
the cache test's timestamps monotonically. Selected-board ESP-IDF build passed;
no flash or physical serial access occurred.

## November 22 — Bounded stop-and-wait sender (#43)

Added a real-radio-backed sender that copies immutable originals, applies
applied-modem airtime deadlines and zero/one/two retry limits, validates exact ACK
references and reports attempts separately from originals. Cancellation at every
phase stops further work; exhaustion leaves the radio reusable. Source/session
sequence high-water state rejects restarts, and both undrained TX/RX observations
remain readable after bounded deadline cleanup. Nineteen focused public cases
pass. Multi-fragment execution/capability wiring and physical acceptance follow
in #47; no ESP is connected. See [reliability](radio_reliability.md).

`make check` passed 471 tests without skips, lint, production frontend build,
contract and repository checks. Selected-board ESP-IDF build passed. All 19 hashes
from the original checkout's preserved local changes still match; no flash or
physical port access occurred.

## November 22 — Soldered protoboard audio follow-up

The user connected Node A (`esp-a4cb8fa21878`, boot 25) after soldering the
protoboard and confirmed the original GPIO map. Using its existing
`b96c0ca-dirty` audio image (build `a5ecf08a0ce76daf85ae05f49464c549c2b094cb7a241048bd5bb5e35acf3041`),
with no flash/reset, three-second capture/readback produced 24,000 varying
signed-16 samples at configured 8 kHz. PCM length/hash matched independently;
RMS was 2375.69, extrema -5865/7213, with no clipping or reported overflows.
The user confirmed recognizable speech in laptop playback. This replaces the
earlier all-zero microphone response finding for this assembly.

The user then found an unsoldered amplifier VIN-to-3V3 connection and repaired
it with USB disconnected. On reconnect (boot 27), the lower-level reference was
not heard, but a three-second 2 kHz reference with source peak 24,000 was clearly
audible. Fresh raw speech was recognizable on the laptop, yet inaudible on the
node. A separate high-pass/boosted/soft-limited diagnostic copy produced audible
but faint or distorted speech. This supports the local audio path; intelligible
node playback and full audio qualification remain pending. DSP processing may
contribute to the diagnostic copy’s distortion.

Retaining four 48,000-byte artifacts reproduced two driver-start allocation
failures: the largest internal block was 90,112 bytes versus a 96,000-byte output
buffer. After removing three independently backed-up older test files, the same
recording played to completion with zero underflows. This is an operational
workaround; bounded playback buffering/level control still needs improvement.
Raw jobs, metrics and private recordings remain ignored under the original
checkout’s `local/audio-qualification/2026-11-22-protoboard-01`. No new RF image
was installed and no physical RF result is claimed.

## November 22 — Multi-fragment shared runs (#47)

One-message radio execution now composes the bounded packet modules and supports
up to 65,536 bytes/4,096 fragments, optional stop-and-wait with zero/one/two
retries, explicit preparation budgets and safe terminal cleanup. The shared
API/CLI/dashboard independently verify source/recovered bytes and reconcile DATA
originals, attempts, accepted fragments, delivery and ACK traffic. Telemetry gaps
leave byte verification visible but dependent accounting incomplete; missing-index
reports require every numbered part and matching receiver totals. See
[review commands and hardware obligations](physical_radio_runs.md).

`make check` passed 501 tests without skips, lint, production frontend build,
generated contracts and repository checks. The only warning is the existing
Starlette/httpx deprecation. Physical RF qualification remains pending.

Selected-board ESP-IDF build passed (0x53300-byte image, 68% app partition free);
frontend formatting passed. Browser checks on isolated C serial/SPI fixtures
verified both directions, a three-fragment ACK/retry run, exact missing index 0
after dropped DATA, over-limit rejection, history, light/dark appearance and
390-pixel layout without horizontal page overflow. No console errors or warnings
were observed. The final screenshot is an ignored Codex visualization named
`multi-fragment-radio-software-fixture.png`; it is not physical RF evidence.

## November 22 — Session-security contract (#44)

[Session security](security_sessions.md) now maps the selected key/nonce/header
contract to existing APIs, inventories secret fields and future persistence
guards, separates retry duplicates from replay, and defines cancellation/
exhaustion/retirement behavior. Protected DATA/ACK/ECHO and final-sequence public
examples have independent AES-GCM encryption/decryption checks, including every
AAD byte, ciphertext/tag mutation and wrong nonce/source key. The test oracle
is dev-only Cryptography 50.0.2; fixed public keys are not production provisioning.

A new public NodeSession regression reproduced rejected key values appearing in
validation-error text. Session argument errors now omit supplied values before
trace/error persistence; the regression passed after the fix. This does not
implement successful protected provisioning. Current schema/capability gates
still accept only unprotected sessions with null keys.

`make check` passed 511 tests without skips, lint, frontend build, generated
contracts and repository checks; the existing Starlette/httpx deprecation remains.
No firmware behavior or wire digest changed, so no new IDF build or physical
access was needed. GCM/session lifecycle/replay/host provisioning and physical
security qualification remain the following issues.

## November 22 — Authenticated-frame primitive (#48)

`security/frame_crypto` now imports volatile non-exportable AES-128 PSA handles,
seals exact protected frames and verifies into private scratch before returning
plaintext. Full 40-byte AAD, 12-byte header-derived nonce and 16-byte tag are
explicit. Temporary buffers are scrubbed; failed output is unchanged with zero
written bytes, and failed key destruction preserves ownership for recovery.
No public test key is built into the primitive. See [frame cipher](frame_crypto.md).

Ten native checks link the actual pinned IDF crypto source and cover all public
DATA/ACK/ECHO/max-sequence vectors, every changed frame byte, wrong source key,
valid recovery, empty ACK and buffer/key-owner bounds, plus 200 import/destroy
cycles. The first known-answer check was observed red before implementation.
The complete suite passed 521 tests without skips. A lint-only CMake-string
line length was corrected; the focused cipher checks and remaining lint/
frontend/contracts/repository stages then passed. The selected-board IDF build
passed (0x53300 bytes, 68% app partition free), without flashing.

Current sessions still accept only unprotected mode and report `security_gcm`
false. Key/nonce ownership, replay, host provisioning and physical acceptance
remain pending; native software crypto does not validate ESP acceleration/timing.

## November 22 — Owned keys and nonce lifetime (#52)

Firmware now binds separate private source key handles and monotonic sequence
reservations to owned run/session/role state. Close, stop, lease loss, disconnect
and controller reset retire readiness and keys; stale cached setup success cannot
recreate old state. Final-sequence reservation/encryption cannot wrap or repeat.
Temporary decoded keys, raw records and all owned JSON allocations are wiped,
including parser rejection, allocation failure and unfinished input at lease loss.
See [session lifecycle](session_key_lifecycle.md).

Public-boundary regressions were observed failing before their fixes for nonce/
setup ownership, parser deallocation and retained partial input. The focused
lifecycle/owner/host-gate checks pass 19 cases; 160 allocation-failure positions
and a real exhausted native key store exercise cleanup. The final `make check`
passed 539 cases without skips, lint, frontend build, contracts and repository
checks. The existing Starlette/httpx deprecation remains. Selected-board IDF
build passed (0x5b830 bytes, 64% app partition free), without flashing.

The execution vocabulary/digest changed with the selected protected setup shape;
main-control/diagnostic/artifact/audio digests did not. Protected RF and ordinary
host provisioning remain explicitly blocked; `security_gcm` stays false. Key
byte freshness is the trusted host’s OS-CSPRNG responsibility in #63, not a claim
that the node proves randomness or detects every cross-boot reuse. Physical
security, resource headroom and timing remain pending. Original 19 local-file
hashes still match the preservation snapshot.

## November 22 — Checked local crypto measurements (#53)

Added a bounded public-vector single-node benchmark with separately checked first
calls, 50 warm-ups and requested timed samples for encryption, decryption, invalid
tags and copy baseline at 16/64/160/199 bytes. Actual platform timestamps enclose
one-shot PSA calls; setup, output checks and USB/RF stay outside. The additive
profile, shared API/CLI, raw evidence and independent completeness assessment
preserve partial counts and block distributions after cancellation/sample loss.
Full `make check` passed 556 cases without skips, lint/frontend/generated-contract/
repository checks; the selected-board IDF image is 0x641a0 bytes with 61% app free.
No flash or physical benchmark occurred. Three batches per size per physical node
and target acceleration/resource qualification remain pending. All 19 preserved
files in the original checkout still match their hashes. See
[review and physical instructions](crypto_benchmark.md).

## November 22 — Protected replay and retry acceptance (#60)

The owned source-key context now authenticates before a 128-frame replay window
and commits only successful metadata/insertion policy. A 16-entry accepted-DATA
hash cache allows fixed-horizon exact retry re-ACKs, without second insertion or
delivery. Protected node execution retains sealed DATA for exact retries and
creates fresh referenced ACKs using the local source owner. Structural header
inspection never exposes ciphertext as plaintext; budgets/RX limits include tag
overhead and 56-byte ACKs. Available selected radios now advertise node GCM
support; shared host provisioning remains gated pending #63.

Full `make check` passed 562 cases without skips, lint/frontend/contracts/repository
checks; selected-board IDF build passed (0x65390 bytes, 60% app free). Six focused
window/node cases include a two-C-node lost-ACK exchange with one delivery and
independently identical recovered bytes/hash. No physical port or flash was used.
All 19 preserved original-checkout files still match. Physical #67 and protected
host provisioning remain open; see [review and validation](protected_replay.md).

### C5 known-pattern playback startup diagnosis

On 99:E4, the three-second pattern failed before DMA. Saved telemetry shows the allocation failure count rising from zero to one, with a 54,272-byte largest internal block after failure versus 96,000 bytes requested. The one-second 500 Hz control completed 8,000 samples with zero reported underflows. The operator missed the listening window. Idle cleanup was confirmed. Playback startup diagnostics built for C5 TX32 and passed 98 focused tests with zero skips. The installed image remains unchanged. Use the verified one-second PCM from the private speaker-fidelity/known-pattern-1s packet for operator-triggered listening.

### C5 unit audio diagnosis on 99:E4, December 13

The C5 speaker driver now stages up to 8,192 bytes in internal RAM and expands mono PCM during DMA refill. On the private diagnostic build `00cac9fb5da7`, a monitor on the ESP32 pad inputs verified every stereo word of a 24,000-frame, 500 Hz dashboard playback and the trailing silence. The listener heard silence. The operator reported 5 V at the amplifier VIN and GND pads while plugged in. Amplifier-end decoding and differential speaker voltage remain unmeasured.

The 8 kHz C5 callback and optional task-side microphone readers both returned 24,000 identical signed −1 samples with the GPIO38 pull-up enabled. An independent RX0 test reproduced the personal recorder's 16 kHz MSB/mono-left format on GPIO4/6/38. After a 9,600-frame warmup it measured 48,000 zero words with floating bias, 48,000 all-one words with the weak pull-up, and 48,000 zero words with the weak pull-down. Each run had zero raw transitions. This identifies an undriven or weakly driven microphone data path under test. Module functionality and acoustic capture remain unresolved.

The reference firmware was removed and the integrated C5 testbed app was re-enrolled through native USB. The app-only writes preserved bootloader, partitions and NVS. The bench evidence and exact diagnostic source are in the private `local/hil/homar-c5-deploy-m9q1t87l/audio-unit-debug` packet. No procedure qualification changed.
