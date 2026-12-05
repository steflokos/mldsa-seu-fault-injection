@echo off
rem The SMOKE TEST before the real run (host 3.5.2, SK-RAFT 1.0.11): fi.py sequence --smoke. Start it from Explorer, in a console
rem window of its own, not inside another app's terminal (closing or updating that app ends what it started). The
rem SK-RAFT server must already run in its own window, the board on COM3.
rem   preflight (offline: design, firmware, instrumentation list, hold pass, pool, agreed settings)
rem   -> ONE session: attach and program (~8 min)
rem   -> the pool's golden run if missing (~7 min; checked against the reference, KEPT for the real run)
rem   -> every test Q0-Q17 with small counts (~5 min), Q17 programs once more (~8 min)
rem About 20 min (about 28 the first time, with the golden run). Results: results\smoke\<stamp>\*_summary.md.
rem It qualifies NOTHING (no campaign reads results\smoke) and runs no campaign: the real run, run_campaigns.cmd,
rem qualifies with the full counts. Extra arguments go to fi.py sequence, e.g. run_smoke_test.cmd --dry.
setlocal
set HOST=%~dp0
cd /d "%HOST%"
title ML-DSA FI smoke test (fi.py sequence --smoke)
"%HOST%.venv\Scripts\python.exe" -u fi.py sequence campaigns\idle_all.toml campaigns\during_all.toml --smoke %*
set RC=%ERRORLEVEL%
rem host 3.5.2: only the meaning of THIS exit code
set "MSG=Exit %RC%: unexpected, read the log above."
if "%RC%"=="0" set "MSG=Exit 0: PASS. Start run_campaigns.cmd for the real run."
if "%RC%"=="1" set "MSG=Exit 1: a test FAILED. Read the summary named above."
if "%RC%"=="6" set "MSG=Exit 6: INTERRUPTED."
if "%RC%"=="7" set "MSG=Exit 7: the session CRASHED."
if "%RC%"=="8" set "MSG=Exit 8: a configuration problem, nothing ran. See above."
echo.
echo %MSG%
pause
exit /b %RC%
