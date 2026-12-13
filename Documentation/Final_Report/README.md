# LoRa-Based Encryption and Communications Testbed

The [118-page report](ESP_LoRaLab_Final_Report.pdf) follows a recorded voice message between two LoRa walkie-talkies and shows how the wider testbed configures, observes and records a trial. The hardware discussion follows the circuit from breadboard and perfboard to the printed circuit board and enclosure. The [testbed firmware](https://github.com/angel-vazquez18/ESP_LoRaLab/tree/584d84dfdca97dc4370d397e87e19078cb7cde5a) supports host-controlled trials. The [standalone firmware](https://github.com/angel-vazquez18/ESP_LoRaLab/tree/a600077d87979234acb5bb8a134a098b1373bf21) lets either operator start a recording with the push-to-talk button after pairing.

Acknowledgement, Result and Conclusion remain blank for the authors. The fourth panel in Figure 3 uses a FreeCAD view pending a photograph of the assembled enclosure.

## Reading guide

Page numbers below refer to the printed page in the report. Add eight to locate that page in a viewer counting from the cover.

| Printed pages | Focus |
| --- | --- |
| 1–9 | Prior work, system architecture, four hardware iterations and V-model verification |
| 10–27 | Software, voice pipeline, hardware, resources, reproduction and test procedures |
| 30–32 · Future Work | Enclosure and PCB improvements, battery-powered playback, material trials, [secure pairing and reconnection without USB](ESP_LoRaLab_Final_Report.pdf#page=39), LoRa relays and GPS reporting |
| 38–42 · A | System specifications and host requirements |
| 43 · B.1 | [LoRa testbed operating guide](ESP_LoRaLab_Final_Report.pdf#page=51) for a known-data check, protected voice transfer and review of the recording |
| 44 · B.2 | [LoRa walkie-talkie operating guide](ESP_LoRaLab_Final_Report.pdf#page=52) for pairing, push-to-talk, replay and recovery |
| 45–57 · B.3–D | Paired diagrams, interfaces and experiment storage |
| 58–75 · E–H | Native CAD views, power paths, battery and boost estimates, four-layer stackup and printed nylon parts |
| 76–84 · I–K | PCB and enclosure assembly, two-radio materials budget and environmental impact |
| 85–93 · L.1–L.9 | U.S. equipment authorization, RF exposure, interference and site rules in Laurel, Maryland |
| 94–96 · L.10 | [European feasibility](ESP_LoRaLab_Final_Report.pdf#page=102) for Germany, Ireland and the UK, with [Figure 40](ESP_LoRaLab_Final_Report.pdf#page=103) showing channel width, acknowledgments and airtime per radio ([editable diagram](figures/europe-profile.tex)) |
| 97 · M | Development timeline from team formation in August through radio trials in December 2026 |
| 98–101 · N | Integration plan for each PCB, the host software and the assembled walkie-talkies |
| 102–107 · O | Evidence for 23 procedures, voice timing model, listening protocol and matched trials |
| 108–110 · P–Q | Glossary, source provenance and report build |

**Choosing a guide.** Use B.1 with the ESP-IDF testbed firmware. B.2 uses the separate standalone source tree linked above, including its pairing utility and reference WAV. The archived trials verified stored speech delivery. Both PCB microphone inputs returned constant samples during those live checks. The [engineering status](../../docs/status.md) records a later operator report of working microphones and speakers after resoldering.

**Current project scope.** The report covers all 23 procedures in the original catalog. The [current checklist](../../docs/experiment_implementation_checklist.md) tracks 22 active procedures and retains TIME-02 for saved evidence. For the integrated firmware, follow the [current walkie-talkie guide](../../docs/walkie.md).

**Reading the diagrams.** [Figure 8](ESP_LoRaLab_Final_Report.pdf#page=39) shows how first pairing and reconnection after a reset could share one authenticated exchange. The [editable sequence diagram](figures/pairing-sequence.tex) describes a proposal. The current firmware still uses USB pairing.

The [deployment diagram](ESP_LoRaLab_Final_Report.pdf#page=56) locates each build. The [retry sequence](ESP_LoRaLab_Final_Report.pdf#page=62) and [frame layout](ESP_LoRaLab_Final_Report.pdf#page=63) show how the radios distinguish an acknowledgment from another copy of the same data. The [microphone flowchart](ESP_LoRaLab_Final_Report.pdf#page=109) isolates capture faults. The [timing diagram](ESP_LoRaLab_Final_Report.pdf#page=113) separates modeled airtime from playback and the sender's wait.

The selection follows the public scope of [ISO/IEC/IEEE 42010](https://www.iso.org/standard/74393.html) and the design notations in the [IEEE Computer Society SWEBOK Guide, Chapter 3](https://ieeecs-media.computer.org/media/education/swebok/swebok-v4.pdf#page=91). [Proceedings of the IEEE](https://proceedingsoftheieee.ieee.org/resources/guidelines-for-figures-and-tables/) informed label sizes and spacing. The figures use editable TikZ. Their source mappings appear in `figure-provenance.json`.

**Antenna review on pages 90–91.** Figure 39 places the proposed internal dipole against the inside of the enclosure lid. Table 31 illustrates how exposure thresholds change with distance. The physical fit, RF behavior and authorization for handheld use remain open. The 20 cm condition in the reviewed grants still applies.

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

Keep semantic labels and use `\ref`/`\cite` when editing references. Body references to figures and tables use `\textbf{Figure~\ref{...}}` and `\textbf{Table~\ref{...}}`. Preserve the three reserved blank sections until the authors supply their content.

## Command-line builds and troubleshooting

From this report directory, run `./build.cmd` in Windows PowerShell or `sh build.sh` on macOS/Linux. Both scripts run the same four-pass sequence and generate `ESP_LoRaLab_Final_Report.pdf`. No PowerShell execution-policy change is needed for the CMD script.

If a compiler is missing, check `PATH` and restart VS Code. If a `.sty` package is missing, install the named package through the distribution's package manager. TinyTeX users can use `tlmgr install <package-name>`. The report uses Latin Modern, geometry, graphics, AMS math, booktabs, longtable, tabularx, array, TikZ/PGF, caption, float, pdflscape, enumitem, fancyvrb, fancyhdr, xcolor, and hyperref with the standard encoding packages. A full TeX Live installation supplies these dependencies.

Check the Problems panel or LaTeX Workshop Output when compilation fails. Resolve the first error and rebuild. The preview may still show the last successful PDF. No external CAD applications, network access, or shell escape are needed to compile after the TeX dependencies are installed.

## Provenance and version control

`source-manifest.json` records the pinned source baseline, supplied-document hashes, and source groups. `figure-provenance.json` records native CAD exports, presentation transformations, and hashes. Repository-relative CAD paths refer to the pinned revision. `validation.json` records document checks, and `notices/` retains applicable source notices. Supplied PDR/CDR and formatting guidance are external inputs identified by their hashes, not prerequisites for rebuilding the report.

The report distinguishes the testbed firmware pin assignments from the PCB wiring used by the standalone firmware. Native CAD geometry, recorded technical values, and hardware qualifications were not changed to prepare this draft.

The named PDF is intentionally versioned as the review deliverable. Compiler intermediates and local source ZIP bundles are ignored, since the repository already contains the editable source and figure assets. After content edits, review the rebuilt PDF and update its validation record before committing the revised deliverable.

## Reproducing the technical checks

Use Python 3.10 or later from this folder. The first command runs offline using the standard library. The second needs Git and both firmware revisions linked above in the local project history. If the report was extracted separately, replace the last argument with the path to the local ESP_LoRaLab repository.

    python verification/check_voice_timing.py
    python verification/voice_evidence.py ../..

The first script recalculates Table 37 and the airtime estimates for both bandwidths in Section L.10, including Figure 40. These estimates assume first-attempt delivery. To compare 99 frame timings, including the 90 MODEL-01 profile combinations, use its --compare-host option in the pinned testbed environment with the lora_testbed package importable. This comparison checks the Python model only. The second script checks three prototype captures against their saved RMS metadata and compares the logged tone digests and edge counts. Neither check requires connected boards, exports audio or verifies sound at the speaker.
