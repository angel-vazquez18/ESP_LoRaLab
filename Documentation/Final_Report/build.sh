#!/bin/sh
set -eu
cd "$(dirname "$0")"
pdflatex -synctex=1 -recorder -file-line-error -interaction=nonstopmode -halt-on-error -jobname=ESP_LoRaLab_Final_Report main.tex
bibtex ESP_LoRaLab_Final_Report
pdflatex -synctex=1 -recorder -file-line-error -interaction=nonstopmode -halt-on-error -jobname=ESP_LoRaLab_Final_Report main.tex
pdflatex -synctex=1 -recorder -file-line-error -interaction=nonstopmode -halt-on-error -jobname=ESP_LoRaLab_Final_Report main.tex
