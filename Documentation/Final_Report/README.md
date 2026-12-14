# LoRa-Based Encryption and Communications Testbed

The [123-page report](ESP_LoRaLab_Final_Report.pdf) follows a recorded voice message from a PCB microphone to the receiving speaker. The [testbed](https://github.com/angel-vazquez18/ESP_LoRaLab/tree/4b7cd7cd60f3fbbe4dd7b001b03bceb07ca94cdb) controls the radios over USB and records the evidence. The same ESP-IDF image supports [direct push-to-talk](https://github.com/angel-vazquez18/ESP_LoRaLab/blob/4b7cd7cd60f3fbbe4dd7b001b03bceb07ca94cdb/docs/walkie.md) when the testbed releases the radios. The [standalone prototype](https://github.com/angel-vazquez18/ESP_LoRaLab/tree/a600077d87979234acb5bb8a134a098b1373bf21/firmware/walkie) is preserved separately for its acknowledged transfers.

## Reading guide

For a new pair, follow the [five bench stages](ESP_LoRaLab_Final_Report.pdf#page=3), starting with the [parts and fabrication files](ESP_LoRaLab_Final_Report.pdf#page=27). The [copyable commands](#bench-commands) below follow [Section 5](ESP_LoRaLab_Final_Report.pdf#page=29). The [abstract](ESP_LoRaLab_Final_Report.pdf#page=2) summarizes the project. The printed page numbers below begin eight pages after the cover.

| Printed pages | Focus |
| --- | --- |
| 1–9 | Prior work, system architecture, four hardware iterations and V-model verification |
| 10–20 | Software, voice pipeline, [pin assignments](ESP_LoRaLab_Final_Report.pdf#page=23), parts and design risks |
| 21–23 | Build the host and firmware, install each radio, check local sound and send a reference |
| 24–26 | Acceptance methods and evidence to retain |
| 27–32 · Results | [Bench coverage](ESP_LoRaLab_Final_Report.pdf#page=35), radio sweeps, [encryption and echoes](ESP_LoRaLab_Final_Report.pdf#page=37), fragment loss, [decoded audio](ESP_LoRaLab_Final_Report.pdf#page=39) and [the open-cover speaker test setup](ESP_LoRaLab_Final_Report.pdf#page=40) |
| 33–36 | [Conclusion](ESP_LoRaLab_Final_Report.pdf#page=41), [speaker mounting and cable routing](ESP_LoRaLab_Final_Report.pdf#page=42), PCB improvements, battery-powered playback, material trials, [pairing without USB](ESP_LoRaLab_Final_Report.pdf#page=43), relays and GPS |
| 42–46 · A | System specifications and host requirements |
| 47 · B.1 | [Testbed operating guide](ESP_LoRaLab_Final_Report.pdf#page=55) for a controlled transfer and review |
| 48–49 · B.2 | [Direct walkie-talkie operation](ESP_LoRaLab_Final_Report.pdf#page=56) and the earlier prototype's separate controls |
| 50–62 · B.3–D | Paired diagrams, interfaces and experiment storage |
| 63–80 · E–H | Native CAD views, power paths, battery and boost estimates, four-layer stackup and printed nylon parts |
| 81–89 · I–K | PCB and enclosure assembly, two-radio materials budget and environmental impact |
| 90–98 · L.1–L.9 | U.S. equipment authorization, RF exposure, interference and site rules in Laurel, Maryland |
| 99–101 · L.10 | [European feasibility](ESP_LoRaLab_Final_Report.pdf#page=107) for Germany, Ireland and the UK, with [Figure 42](ESP_LoRaLab_Final_Report.pdf#page=108) showing the proposed channel and airtime per radio ([editable diagram](figures/europe-profile.tex)) |
| 102 · M | Timeline from team formation in August through radio trials in December 2026 |
| 103–106 · N | Integration plan for the boards, host and assembled walkie-talkies |
| 107–112 · O | Original catalog, voice timing model, listening protocol and matched trials |
| 113–115 · P–Q | Glossary, source provenance and report build |

**Interpreting the evidence.** The [short checks](https://github.com/angel-vazquez18/ESP_LoRaLab/blob/4b7cd7cd60f3fbbe4dd7b001b03bceb07ca94cdb/results/quick-20261214/README.md) delivered 85 of 85 short radio messages. The [longer run](https://github.com/angel-vazquez18/ESP_LoRaLab/tree/4b7cd7cd60f3fbbe4dd7b001b03bceb07ca94cdb/results/campaign-20261214/IF-02) completed two 100-message trials before cancellation. The local codec check used a stored recording. The operator reported working microphones and speakers after rework. The archive contains no scored bidirectional listening trial after that repair. The [procedure ledger](https://github.com/angel-vazquez18/ESP_LoRaLab/blob/4b7cd7cd60f3fbbe4dd7b001b03bceb07ca94cdb/results/procedures/procedure-coverage.csv) tracks 22 active procedures and retains TIME-02 for saved evidence. Full physical qualification remains open for all 22.

**Reading the diagrams.** [Figure 17](ESP_LoRaLab_Final_Report.pdf#page=61) separates the host trial, integrated direct service and acknowledged prototype. The [retry sequence](ESP_LoRaLab_Final_Report.pdf#page=67) and [frame layout](ESP_LoRaLab_Final_Report.pdf#page=68) describe the prototype. Direct PTT sends each fragment once. USB provisions a pairing that persists across ordinary resets. [Figure 10](ESP_LoRaLab_Final_Report.pdf#page=43) proposes first pairing and fresh sessions without a computer ([editable sequence](figures/pairing-sequence.tex)).

The [microphone flowchart](ESP_LoRaLab_Final_Report.pdf#page=114) isolates capture faults. The [timing diagram](ESP_LoRaLab_Final_Report.pdf#page=118) separates the prototype's modeled airtime from playback and sender holdoff. The four photographs in [Figure 3](ESP_LoRaLab_Final_Report.pdf#page=16) follow the circuit from the breadboard to the populated PCB inside the open enclosure.

The selection follows the public scope of [ISO/IEC/IEEE 42010](https://www.iso.org/standard/74393.html) and the design notations in the [IEEE Computer Society SWEBOK Guide, Chapter 3](https://ieeecs-media.computer.org/media/education/swebok/swebok-v4.pdf#page=91). [Proceedings of the IEEE](https://proceedingsoftheieee.ieee.org/resources/guidelines-for-figures-and-tables/) informed label sizes and spacing. The figures use editable TikZ. Their source mappings appear in `figure-provenance.json`.

**Antenna review on pages 95–96.** Figure 41 places the proposed internal dipole against the inside of the enclosure lid. Table 37 illustrates how exposure thresholds change with distance. The physical fit, RF behavior and authorization for handheld use remain open. The 20 cm condition in the reviewed grants still applies.

## Bench commands

Use these steps for a new pair on macOS. Run one step at a time and stop on error. The report gives the wiring, observations and stop conditions. Keep antennas fitted, batteries and GNSS disconnected, and front covers off. Review [Appendix L](ESP_LoRaLab_Final_Report.pdf#page=98) before powering any unit that could transmit.

### 1. Prepare the project and boards

Use an empty folder, Git, Make, curl, Python 3.12+, uv, Node.js 24.12 or a later 24.x version, and npm. Keep the report source separate. Expect a clean status before installing dependencies.

```sh
git clone https://github.com/angel-vazquez18/ESP_LoRaLab.git
cd ESP_LoRaLab
git switch --detach 4b7cd7cd60f3fbbe4dd7b001b03bceb07ca94cdb
git status --short
REPO="$PWD"
make setup
make frontend
```

```sh
pcb=local-node-homar/hardware/kicad/heltec_v4_audio_carrier
shell_dir=hardware/freecad/r7-enclosure
ls "$pcb/Bill_of_Materials.csv" "$pcb/review/mechanical-check-1to1.pdf"
ls "$pcb/fabrication/oshpark/heltec_v4_audio_carrier_C5_OSHPARK.zip"
ls "$shell_dir/documentation/bom" "$shell_dir/documentation/manufacturing"
ls "$shell_dir/craftcloud/upload"
```

Check each set of modules against the full-scale drawing. Follow [Appendix I.1](ESP_LoRaLab_Final_Report.pdf#page=89) through the unpowered checks. Confirm GPIO6 for microphone WS, 5 V from USB for amplifier VIN, and a floating speaker across the two amplifier outputs.

### 2. Compile one integrated image

Install [ESP-IDF v6.0.2 for ESP32-S3](https://docs.espressif.com/projects/esp-idf/en/v6.0.2/esp32s3/get-started/index.html). Adjust the activation path and confirm v6.0.2 before building. Keep this shell open through installation.

```sh
. "$HOME/.espressif/v6.0.2/esp-idf/export.sh"
idf.py --version
node="$REPO/firmware/lora_node"
out=$(mktemp -d /tmp/loralab.XXXXXX)
printf "%s\n" CONFIG_LORALAB_PTT=y CONFIG_LORALAB_WALKIE=y \
  CONFIG_LORALAB_OLED=y CONFIG_LORALAB_C5_USB_POWER_ONLY=y \
  > "$out/pair.defaults"
cfg="$node/sdkconfig.defaults;$node/sdkconfig.homar-c5-usb-bench.defaults"
cfg="$cfg;$out/pair.defaults"
radio_idf() {
  idf.py -C "$node" -B "$out/build" -DSDKCONFIG="$out/sdkconfig" \
    -DSDKCONFIG_DEFAULTS="$cfg" "$@"
}
radio_idf build
grep "^CONFIG_LORALAB_.*=y" "$out/sdkconfig"
```

Confirm `RADIO_HELTEC_V43`, `BOARD_HOMAR_C5`, `AUDIO_CAPTURE`, `AUDIO_PLAYBACK`, `CODEC2`, `PTT`, `WALKIE`, `OLED` and `C5_USB_POWER_ONLY` are all enabled. This build requires continuous USB power. Retain `$out` with the build records.

### 3. Identify and program one new unit

For managed radios use the [board acceptance procedure](https://github.com/angel-vazquez18/ESP_LoRaLab/blob/4b7cd7cd60f3fbbe4dd7b001b03bceb07ca94cdb/docs/physical_validation/homar_c5_acceptance.md). Skip installation if the existing image matches. Close serial clients. Compare `ls /dev/cu.*` before and after connecting one board. Check TP2 and TP3. Run the prompt line alone and enter the full port path.

```sh
printf "Port path? " && read -r PORT
```

```sh
esptool -p "$PORT" read-mac
esptool -p "$PORT" flash-id
```

Record the MAC and confirm ESP32-S3 with 16 MB flash. Save two private backups per unit. Expect 16,777,216 bytes per file and a successful, silent comparison.

```sh
backup=$(mktemp -d "$HOME/loralab-backup.XXXXXX")
echo "$backup"
esptool -p "$PORT" read-flash 0 ALL "$backup/one.bin"
esptool -p "$PORT" read-flash 0 ALL "$backup/two.bin"
wc -c "$backup"/*.bin
cmp "$backup/one.bin" "$backup/two.bin"
```

**Write step.** Only after confirming the unit, port, backups and profile, write the bootloader, partition table and application. Skip full-chip erase. Wait for verification and reset.

```sh
radio_idf -p "$PORT" flash
```

Disconnect A. Repeat step 3 on B with its own port and a new backup. Confirm that the MACs differ.

### 4. Connect and listen locally

Run `make serve` once at the project root. In [Bench overview](http://127.0.0.1:8000), refresh ports and connect the labeled units as A and B. Use a second terminal at the project root for the remaining commands.

```sh
lab() {
  uv run --project testbed lora-testbed "$@"
}
lab status
lab serial-check --role both --preview
```

Confirm two distinct devices and profile `audio_io_homar_c5_v4`. Run `lab serial-check --role both` after reviewing its preview. Follow [Appendix N.4](ESP_LoRaLab_Final_Report.pdf#page=114). Speak after the 0.6 s warm-up. Copy the returned `id` and `artifact_id` into the variables, then repeat only the status query until completion.

```sh
lab audio-capture A --samples 24000
JOB_ID="replace-with-capture-id"
ARTIFACT_ID="replace-with-captured-artifact-id"
lab audio-status "$JOB_ID"
```

```sh
lab audio-save "$JOB_ID" "$HOME/$JOB_ID.wav"
lab audio-play A "$ARTIFACT_ID"
```

Check `lab audio-status` with the new playback job ID. Compare the saved WAV with the speaker. Repeat with B and new IDs. Follow the slot cleanup instructions in Appendix N.4. Disconnect both roles, power down and follow [Appendix I.2](ESP_LoRaLab_Final_Report.pdf#page=92) through the open assembly. Place the larger speakers in the empty battery compartments. Reconnect and repeat the checks.

### 5. Send data and voice

```sh
lab preflight IF-02
lab radio-start --security aes128_gcm --message-bytes 64 --preview
```

**RF boundary.** Continue only with a permitted RF setup and two ready radios. Repeat `radio-start` once without `--preview`. Check `lab radio-status` for exact byte equality and cleanup.

Upload the WAV locally, copy the returned reference ID and check readiness.

```sh
clip=local-node-lora-test-homar/input/source.wav
curl -fsS -H "Content-Type: audio/wav" --data-binary "@$clip" \
  http://127.0.0.1:8000/api/audio/references
REFERENCE_ID="replace-with-reference-id"
lab voice-start --source reference --reference-id "$REFERENCE_ID" \
  --direction A_TO_B --no-comparisons --check
```

When `ready` is true, repeat only the voice command without `--check` to send once. Listen to B. Substitute the new voice run ID and poll the status.

```sh
VOICE_ID="replace-with-run-id"
lab voice-status "$VOICE_ID"
```

Check `completed`, `delivery_verified` and `playback_completed`. Retain the listening observations separately. Save the decoded WAV after completion.

```sh
lab voice-save "$VOICE_ID" decoded "$HOME/$VOICE_ID.wav" --wav
```

Repeat with `B_TO_A`, the same reference and a new run ID. Keep the readiness check. Save both outcomes, including failures.

For [direct PTT](ESP_LoRaLab_Final_Report.pdf#page=56), finish host cleanup and release the experiment keys. Keep both roles connected for provisioning. Check the separate operating conditions for 917 MHz and run `lab walkie-status`. For a new pair, run `lab walkie-pair` once over trusted USB. Repeating it replaces the shared key. Verify a shared pair ID and two listening radios.

Wait ten seconds after commands that pause the service. Maintain the required separation with remote PTT actuation. Hold through the 0.6 s microphone startup, speak for up to three seconds and release. Have the listener write down the words before seeing the phrase. Reverse roles with a new phrase. The archived `bench.py` commands on the following report page belong to earlier firmware.

Save IDs, settings and observations. Disconnect both roles before stopping the server. Remove USB power before handling the boards.

## Set up Visual Studio Code

1. Install [Visual Studio Code](https://code.visualstudio.com/) and a LaTeX distribution such as [TeX Live](https://www.tug.org/texlive/) or [TinyTeX](https://yihui.org/tinytex/). Make its binary directory available on `PATH`, then restart VS Code. This report uses pdfLaTeX and BibTeX directly, so the configured recipe does not require `latexmk`.
2. Install **LaTeX Workshop** by James Yu, extension ID `James-Yu.latex-workshop`. It is also recommended by the included `.vscode/extensions.json`.
3. Choose **File → Open Folder** and open `Documentation/Final_Report` itself. Its `.vscode` settings apply when this is the workspace folder. Opening only the repository root does not apply these nested settings.
4. Open **Terminal → New Terminal** and check both commands:

   ```text
   pdflatex --version
   bibtex --version
   ```

5. Open `main.tex`, then run **LaTeX Workshop: Build LaTeX project** from the Command Palette. On Windows/Linux the usual build shortcut is **Ctrl+Alt+B**.
6. Run **LaTeX Workshop: View LaTeX PDF file** to open the preview beside the source. On Windows/Linux the shortcut is **Ctrl+Alt+V**. Use the named commands on any platform if the keyboard mappings differ.

The workspace settings use compiler names resolved through `PATH`. For more setup detail, see the [LaTeX Workshop installation guide](https://github.com/James-Yu/LaTeX-Workshop/wiki/Install).

## Edit, save, and preview

Edit `main.tex` for front matter and page style, `sections/*.tex` for the body and appendices, and `references.bib` for citations. `sections/09-appendices.tex` sets the appendix order. Edit `sections/26-operating-guides.tex` for both operating guides. Edit `sections/23-regulations.tex` and `figures/r7-dipole.tex` for the antenna review. The included section files identify `main.tex` as their root document.

Save with **Ctrl+S** on Windows/Linux or **Cmd+S** on macOS. The configured `onFileChange` setting rebuilds after saved changes to report dependencies, and the PDF preview refreshes after a successful build. The recipe runs pdfLaTeX → BibTeX → pdfLaTeX → pdfLaTeX so citations, the contents, and figure/table numbers resolve. See the [automatic build documentation](https://github.com/James-Yu/LaTeX-Workshop/wiki/Compile) and [PDF preview documentation](https://github.com/James-Yu/LaTeX-Workshop/wiki/View).

Keep semantic labels and use `\ref`/`\cite` when editing references. Body references to figures and tables use `\textbf{Figure~\ref{...}}` and `\textbf{Table~\ref{...}}`. The measurement analysis and conclusion are in `sections/29-results.tex` and `sections/30-conclusion.tex`.

## Command-line builds and troubleshooting

From this report directory, run `./build.cmd` in Windows PowerShell or `sh build.sh` on macOS/Linux. Both scripts run the same four-pass sequence and generate `ESP_LoRaLab_Final_Report.pdf`. No PowerShell execution-policy change is needed for the CMD script.

If a compiler is missing, check `PATH` and restart VS Code. If a `.sty` package is missing, install the named package through the distribution's package manager. TinyTeX users can use `tlmgr install <package-name>`. The report uses Latin Modern, geometry, graphics, AMS math, booktabs, longtable, tabularx, array, TikZ/PGF, caption, float, pdflscape, enumitem, fancyvrb, fancyhdr, xcolor, and hyperref with the standard encoding packages. A full TeX Live installation supplies these dependencies.

Check the Problems panel or LaTeX Workshop Output when compilation fails. Resolve the first error and rebuild. The preview may still show the last successful PDF. No external CAD applications, network access, or shell escape are needed to compile after the TeX dependencies are installed.

## Provenance and version control

`source-manifest.json` records the pinned source baseline, supplied-document hashes, and source groups. `figure-provenance.json` records native CAD exports, presentation transformations, and hashes. Repository-relative CAD paths refer to the pinned revision. `validation.json` records document checks, and `notices/` retains applicable source notices. Supplied PDR/CDR and formatting guidance are external inputs identified by their hashes, not prerequisites for rebuilding the report.

The report pins the result files separately from historical hardware and firmware references. The source groups identify the revisions behind individual records. The three checksum lists cover 127 available files, all verified against their Git contents. The listed campaign.log and quick.log files are absent. The report uses the retained JSON and CSV evidence.

The named PDF is intentionally versioned as the review deliverable. Compiler intermediates and local source ZIP bundles are ignored, since the repository already contains the editable source and figure assets. After content edits, review the rebuilt PDF and update its validation record before committing the revised deliverable.

## Reproducing the technical checks

Use Python 3.10 or later with the standard library from the supplied Final_Report folder. Set `REPO` to the absolute path to the full Git checkout from Section 5.1. In PowerShell use `$REPO = 'C:\path\to\ESP_LoRaLab'` with the local project path. Use `python` if that is the installed interpreter name.

    python3 verification/check_voice_timing.py
    python3 verification/check_results.py --repo "$REPO"
    python3 verification/voice_evidence.py "$REPO"

The first script recalculates Table 43, the two-tag airtime increment and the European estimates in Figure 42. Its optional --compare-host check requires the matching testbed package. The second checks the measurements and incomplete cases in Section 7 against the saved records. The last checks prototype captures and bench logs using Git history, including the separate standalone revision. These checks require no boards and export no speech.
