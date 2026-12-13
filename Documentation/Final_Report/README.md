# LoRa-Based Encryption and Communications Testbed

The [98-page report](ESP_LoRaLab_Final_Report.pdf) follows a recorded voice message between two LoRa walkie-talkies and shows how the wider testbed configures, observes and records a trial. The testbed firmware uses [`584d84d`](https://github.com/angel-vazquez18/ESP_LoRaLab/tree/584d84dfdca97dc4370d397e87e19078cb7cde5a). The standalone firmware uses [`a600077`](https://github.com/angel-vazquez18/ESP_LoRaLab/tree/a600077d87979234acb5bb8a134a098b1373bf21) from [PR #275](https://github.com/angel-vazquez18/ESP_LoRaLab/pull/275) and has its own serial protocol.

Acknowledgement, Result, Conclusion, and Future Work remain blank for the authors. The fourth panel in Figure 3 uses a FreeCAD view pending a photograph of the assembled enclosure.

## Reading guide

Page numbers below refer to the printed page in the report. Add eight to locate that page in a viewer counting from the cover.

| Printed pages | Focus |
| --- | --- |
| 1–9 | Prior work, system architecture, four hardware iterations and V-model verification |
| 10–27 | Software, voice pipeline, hardware, resources, reproduction and test procedures |
| 35–49 · A–D | System specifications, paired testbed and walkie-talkie diagrams, interfaces and experiment storage |
| 50–67 · E–H | Native CAD views, power paths, battery and boost estimates, four-layer stackup and printed nylon parts |
| 68–76 · I–K | PCB and enclosure assembly, two-radio materials budget and environmental impact |
| 77–85 · L | U.S. equipment authorization, RF exposure, interference and site rules in Laurel, Maryland |
| 86–90 · M–O | Acceptance evidence for 23 procedures, glossary and source provenance |

**Antenna review on pages 82–83.** Figure 35 places the proposed internal dipole against the inside of the enclosure lid. Table 31 illustrates how exposure thresholds change with distance. The physical fit, RF behavior and authorization for handheld use remain open. The 20 cm condition in the reviewed grants still applies.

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

Edit `main.tex` for front matter and page style, `sections/*.tex` for the body and appendices, and `references.bib` for citations. `sections/09-appendices.tex` sets the appendix order. Edit `sections/23-regulations.tex` and `figures/r7-dipole.tex` for the antenna review. The included section files identify `main.tex` as their root document.

Save with **Ctrl+S** on Windows/Linux or **Cmd+S** on macOS. The configured `onFileChange` setting rebuilds after saved changes to report dependencies, and the PDF preview refreshes after a successful build. The recipe runs pdfLaTeX → BibTeX → pdfLaTeX → pdfLaTeX so citations, the contents, and figure/table numbers resolve. See the [automatic build documentation](https://github.com/James-Yu/LaTeX-Workshop/wiki/Compile) and [PDF preview documentation](https://github.com/James-Yu/LaTeX-Workshop/wiki/View).

Keep semantic labels and use `\ref`/`\cite` when editing references. Body references to figures and tables use `\textbf{Figure~\ref{...}}` and `\textbf{Table~\ref{...}}`. Preserve the four reserved blank sections until the authors supply their content.

## Command-line builds and troubleshooting

From this report directory, run `./build.cmd` in Windows PowerShell or `sh build.sh` on macOS/Linux. Both scripts run the same four-pass sequence and generate `ESP_LoRaLab_Final_Report.pdf`. No PowerShell execution-policy change is needed for the CMD script.

If a compiler is missing, check `PATH` and restart VS Code. If a `.sty` package is missing, install the named package through the distribution's package manager. TinyTeX users can use `tlmgr install <package-name>`. The report uses Latin Modern, geometry, graphics, AMS math, booktabs, longtable, tabularx, array, TikZ/PGF, caption, float, pdflscape, enumitem, fancyvrb, fancyhdr, xcolor, and hyperref with the standard encoding packages. A full TeX Live installation supplies these dependencies.

Check the Problems panel or LaTeX Workshop Output when compilation fails. Resolve the first error and rebuild. The preview may still show the last successful PDF. No external CAD applications, network access, or shell escape are needed to compile after the TeX dependencies are installed.

## Provenance and version control

`source-manifest.json` records the pinned source baseline, supplied-document hashes, and source groups. `figure-provenance.json` records native CAD exports, presentation transformations, and hashes. Repository-relative CAD paths refer to the pinned revision. `validation.json` records document checks, and `notices/` retains applicable source notices. Supplied PDR/CDR and formatting guidance are external inputs identified by their hashes, not prerequisites for rebuilding the report.

The report distinguishes the testbed firmware pin assignments from the PCB wiring used by the standalone firmware. Native CAD geometry, recorded technical values, and hardware qualifications were not changed to prepare this draft.

The named PDF is intentionally versioned as the review deliverable. Compiler intermediates and local source ZIP bundles are ignored, since the repository already contains the editable source and figure assets. After content edits, review the rebuilt PDF and update its validation record before committing the revised deliverable.
