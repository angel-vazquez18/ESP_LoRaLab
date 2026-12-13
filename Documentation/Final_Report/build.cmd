@echo off
setlocal
cd /d "%~dp0"
pdflatex -synctex=1 -recorder -file-line-error -interaction=nonstopmode -halt-on-error -jobname=ESP_LoRaLab_Final_Report main.tex
if errorlevel 1 exit /b 1
bibtex ESP_LoRaLab_Final_Report
if errorlevel 1 exit /b 1
pdflatex -synctex=1 -recorder -file-line-error -interaction=nonstopmode -halt-on-error -jobname=ESP_LoRaLab_Final_Report main.tex
if errorlevel 1 exit /b 1
pdflatex -synctex=1 -recorder -file-line-error -interaction=nonstopmode -halt-on-error -jobname=ESP_LoRaLab_Final_Report main.tex
if errorlevel 1 exit /b 1
echo Built ESP_LoRaLab_Final_Report.pdf
