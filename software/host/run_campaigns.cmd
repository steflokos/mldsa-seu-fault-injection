@echo off
rem The FI campaigns with ONE command (host 3.5.3, SK-RAFT 1.0.11): fi.py sequence. Start it from Explorer, in a console
rem window of its own, not inside another app's terminal (closing or updating that app ends what it started). The
rem SK-RAFT server must already run in its own window, the board on COM3.
rem   preflight (offline: design, firmware, instrumentation list, hold pass, pool, agreed settings)
rem   -> the pool's golden run for this build (if missing)
rem   -> the qualification Q0-Q17 plus Q11:4 (if incomplete; every campaign needs its tests passed)
rem   -> idle_all -> during_all (each started, resumed, or skipped when done)
rem Estimate about 10-11 h in all; each step programs the board first (about 14 min). Every step already done is skipped,
rem so after any stop start this file again to continue. To stop cleanly: put a file named STOP in the running campaign's
rem results folder (remove it before starting again). Extra arguments go to fi.py sequence, e.g. run_campaigns.cmd --dry
rem shows the plan without attaching. Log: results\sequences\ (repository root).
setlocal
set HOST=%~dp0
cd /d "%HOST%"
title ML-DSA FI campaigns (fi.py sequence)
"%HOST%.venv\Scripts\python.exe" -u fi.py sequence campaigns\idle_all.toml campaigns\during_all.toml %*
set RC=%ERRORLEVEL%
rem host 3.5.2: only the meaning of THIS exit code (the list of every code read like a failure after a good run)
set "MSG=Exit %RC%: unexpected, read the log above."
if "%RC%"=="0" set "MSG=Exit 0: DONE. Every campaign is complete, the results are in results\ (repository root)."
if "%RC%"=="1" set "MSG=Exit 1: NOT everything done: a qualification test failed, see above."
if "%RC%"=="6" set "MSG=Exit 6: STOPPED. Start this file again to continue."
if "%RC%"=="7" set "MSG=Exit 7: a step CRASHED. Start this file again to continue."
if "%RC%"=="8" set "MSG=Exit 8: a configuration problem, nothing ran. See above."
echo.
echo %MSG%
pause
exit /b %RC%
