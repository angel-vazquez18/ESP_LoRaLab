# Early final-report iteration

This is an editable early iteration of the final report for the ESP32 LoRa-based walkie-talkies and communications testbed. The [53-page PDF](ESP_LoRaLab_Final_Report.pdf) is included for review alongside its LaTeX source. The technical baseline is commit `584d84dfdca97dc4370d397e87e19078cb7cde5a`, and the report is not a claim of completed hardware qualification.

Acknowledgement, Result, Conclusion, and Future Work are intentionally blank for later author completion.

## Contents

The report covers design theory, the host and firmware architecture, secure finite voice and data workflows, hardware revisions, resources, assembly and reproduction, and methods for all 23 test procedures. Appendices follow the engineering narrative:

- **A — System Specifications:** consolidated constraints and limits.
- **B — Electrical and Mechanical Drawings:** native KiCad schematic and PCB views, FreeCAD enclosure and PTT views, and dimensioned assembly sections.
- **C — PCB Fabrication Details:** the six selected OSH Park specification categories and an aligned four-layer stackup table and diagram.
- **D — Experiment Coverage and Acceptance Evidence:** all 23 procedures and the evidence each requires.
- **E — Source Provenance and Report Reproduction:** source hierarchy and document build instructions.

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

The workspace settings use portable compiler names rather than an author's installation path. For more setup detail, see the [LaTeX Workshop installation guide](https://github.com/James-Yu/LaTeX-Workshop/wiki/Install).

## Edit, save, and preview

Edit `main.tex` for front matter and page style, `sections/*.tex` for the body and appendices, and `references.bib` for citations. `sections/09-appendices.tex` places the fabrication file between the drawings and procedure appendices. The included section files identify `main.tex` as their root document.

Save with **Ctrl+S** on Windows/Linux or **Cmd+S** on macOS. The configured `onFileChange` setting rebuilds after saved changes to report dependencies, and the PDF preview refreshes after a successful build. The recipe runs pdfLaTeX → BibTeX → pdfLaTeX → pdfLaTeX so citations, the contents, and figure/table numbers resolve. See the [automatic build documentation](https://github.com/James-Yu/LaTeX-Workshop/wiki/Compile) and [PDF preview documentation](https://github.com/James-Yu/LaTeX-Workshop/wiki/View).

Keep semantic labels and use `\ref`/`\cite` when editing references. Body references to figures and tables use `\textbf{Figure~\ref{...}}` and `\textbf{Table~\ref{...}}`. Preserve the four reserved blank sections until the authors supply their content.

## Command-line builds and troubleshooting

From this report directory, run `./build.cmd` in Windows PowerShell or `sh build.sh` on macOS/Linux. Both scripts run the same four-pass sequence and generate `ESP_LoRaLab_Final_Report.pdf`. No PowerShell execution-policy change is needed for the CMD script.

If a compiler is missing, check `PATH` and restart VS Code. If a `.sty` package is missing, install the named package through the distribution's package manager. TinyTeX users can use `tlmgr install <package-name>`. The report uses Latin Modern, geometry, graphics, AMS math, booktabs, longtable, tabularx, array, TikZ/PGF, caption, float, pdflscape, enumitem, fancyvrb, fancyhdr, xcolor, and hyperref with the standard encoding packages. A full TeX Live installation supplies these dependencies.

Check the Problems panel or LaTeX Workshop Output when compilation fails. Resolve the first error and rebuild. The preview may still show the last successful PDF. No external CAD applications, network access, or shell escape are needed to compile after the TeX dependencies are installed.

## Provenance and version control

`source-manifest.json` records the pinned source baseline, supplied-document hashes, and source groups. `figure-provenance.json` records native CAD exports, presentation transformations, and hashes. Repository-relative CAD paths refer to the pinned revision. `validation.json` records document checks, and `notices/` retains applicable source notices. Supplied PDR/CDR and formatting guidance are external inputs identified by their hashes, not prerequisites for rebuilding the report.

The report retains the distinction between the main ESP-IDF pin map and the archived C5 carrier. Native CAD geometry, recorded technical values, and hardware qualifications were not changed to prepare this draft.

The named PDF is intentionally versioned as the review deliverable. Compiler intermediates and local source ZIP bundles are ignored, since the repository already contains the editable source and figure assets. After content edits, review the rebuilt PDF and update its validation record before committing the revised deliverable.
