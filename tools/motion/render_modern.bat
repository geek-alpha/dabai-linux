@echo off
cd /d D:\AI\dabai
set PY=venv\Scripts\python.exe
for %%f in (01_crowd 02_clock 03_assembly 04_feeding 05_gears 06_spasm) do (
  echo START %%f %TIME%
  %PY% tools\motion\render.py --scene tools\motion\scenes\modern\%%f.html --out data\motion_out\modern\%%~nf.mp4 --quiet
  echo DONE  %%f %TIME% exit=%ERRORLEVEL%
)
echo ALLDONE %TIME%
