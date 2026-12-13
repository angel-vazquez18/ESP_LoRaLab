# Homar C5 final-node acceptance and deployment prerequisites

**Objective:** Establish the as-built device, carrier, electrical and deployed-build identities before physical qualification of the 22 in-scope procedures. This guide covers prerequisites for IF-01/02, VOICE-01–04 and RF-01–04. It does not qualify those procedures.

**Status:** Integrated opt-in C5 firmware, electrical profiles, generated wiring, typed audio/PTT compatibility and managed build verification exist. The CAD is not an as-built record. No C5 assembly, rail, RF state, acoustic path or timing pin is physically qualified. All earlier V4.2 results retain their original identities and do not qualify a new carrier.

## Equipment and dependencies

- Both actual C5 assemblies, their printed Heltec revisions and persistent USB identities; USB cables; the intended 915 MHz antennas; INMP441 microphones; MAX98357A amplifiers and 8-ohm speakers.
- Current [C5 electrical profile](../../hardware/boards/heltec_wifi_lora32_v43_homar_c5.json), [wiring](../../hardware/README.md) and [reference comparison and unresolved questions](../tasks/final-hardware-compatibility.md). Homar must confirm each assembly against those references before power is applied.
- A multimeter and appropriate oscilloscope/logic analyzer for rails and timing, with instrument identity, calibration, original traces and measurement uncertainty. Timing work remains blocked until actual conflict-free pins and bounds are approved.
- A designated operator and a renewed bounded bench authorization. USB, resets/flashing, RF and audio need their applicable scopes. This guide grants none of them.

## Electrical and build preparation

1. With power removed, have Homar identify the carrier revision, printed board revision, RF front-end, microphone slot and actual peripheral wiring. Resolve discrepancies against the CAD; do not infer a carrier from the radio variant alone.
2. For C5, verify microphone SCK4/WS6/SD38, amplifier BCLK40/LRCLK41/DIN47, and SD GPIO48 with its external pulldown. Verify microphone L/R and amplifier GAIN are grounded, amplifier VIN uses the specified USB VBUS connection, and the speaker connects across OUT+/OUT−, with neither terminal grounded. PTT39 and OLED17/18/21 are optional and require their independently checked build configuration.
3. Keep the battery **disconnected**. The current playback profile supports USB-powered operation; it does not establish safe battery operation or hot unplug. Measure the actual rail before audio work. Do not improvise a supply or SD interlock.
4. Select the actual C5 firmware profile. `homar-c5-usb` supports ordinary USB/audio work; `homar-c5-lab` includes the bounded laboratory and independent receiver reader capabilities. Timing additionally requires a reviewed, board-hash-bound clock preset and the matching reviewed host installation. GPIO41 is amplifier LRCLK and cannot be assigned to timing.
5. Obtain and preserve a designated source revision/dirty disposition, input manifest, firmware artifact hashes, board fingerprint, SDK/dependency identity, exact preset bytes and build verification. The managed Python build API accepts `reviewed_clock_preset=Path(...)`; it captures those original bytes and checks their embedded fingerprint. Compile-only presets in local verification packets are **not approved wiring and are not deployment candidates**.
6. Deployment is an attended managed operation outside the experiment dashboard. Before any separately authorized flash, follow the existing backup and deployment policy, approve the exact build/manifest and carrier fingerprint for each physical device, and release all port owners. The current managed policy requires an approved clean candidate; this sprint's uncommitted source must receive a designated release revision before that policy can deploy it. Do not bypass it or rewrite provenance.

## Dashboard acceptance steps

1. Start the existing authoritative backend only after the approved deployment or installed-build decision. Open **Bench**. Discover USB ports and bind the two actual persistent device identities to A and B. They need not match the older bench pair; do not copy old identities into a new policy.
2. Enroll each node once under exclusive ownership. Record the raw identity and current boot, firmware build ID, board manifest and exact control/execution/schema fingerprints shown in **Bench**. Confirm the C5 audio profile `audio_io_homar_c5_v4` (earlier images report `audio_io_homar_c5_v3` or `audio_io_homar_c5_v2`); a generic V4.3 radio selector alone is insufficient.
3. Check idle state, unkeyed security, error/drop counters and capability readiness. Compare requested and applied RF configuration without transmitting. Stop and preserve evidence if any identity, capability or profile disagrees.
4. Execute only the USB diagnostic/idle observations covered by the active authorization. Use the [IF-01 guide](if_01.md) for its exact selected cases; a diagnostic smoke check does not qualify the full procedure.
5. When audio is separately authorized, follow [VOICE-01](voice_01.md) before remote voice. Confirm actual microphone response, gain, playback and rail behavior; retain failures and clipping. Use the separately authorized [secure voice workflow](voice_ab_listening_followup.md) for RF/audio directions.
6. Before any RF qualification, verify antennas and fixed placement, plus the exact requested/applied settings and approved finite budget. Begin with the selected known-data procedures. Keep the [calibrated directional investigation](rf86db_directional_investigation.md) separate; missing reference equipment does not block unrelated USB work.
7. For a cross-node voice timing claim, retain the approved clock configuration, installed build fingerprints, common ground, measured instrument traces and the reviewed host installation. Record the timing result as unavailable if that evidence is missing. The separate [TIME-02 procedure](time_02.md) is descoped.

## Acceptance, failure and cleanup

Acceptance requires original, consistent device/carrier/build identities, reviewed as-built wiring, measured applicable rails and capabilities, and confirmed idle/released ownership after each bounded operation. It does not require an invented RF or intelligibility threshold. Missing instrument evidence stays unavailable.

On disagreement, stop the affected operation and retain the exact error, raw identities, firmware/profile hashes and partial exports. Do not reset, flash or change wiring to recover without the applicable authorization. Follow managed cleanup, verify idle/unkeyed state and released ports, and record any uncertain cleanup as a blocker. Retain speech and flash backups privately; exclude keys, recordings and private backups from published release artifacts.
