@echo off
rem Weekly test value burst for this checkout: fresh-clone gate, coverage map, hermetic rule, medians.
rem Run by a weekly scheduled job, no model. Exit 0 green, 1 a red unit, 3 not established.
setlocal
cd /d "%~dp0.."
set PYTHONUTF8=1
set "STATE="
for /f "delims=" %%i in ('.venv\Scripts\python.exe -c "from src.runtime_data import runtime_data_dir; print(runtime_data_dir('app-launcher') / 'test-value')"') do set "STATE=%%i"
if not defined STATE (echo the test value state folder could not be resolved& exit /b 3)
rem The ratchet ships in the pinned fleet-ratchets package, so the burst is told where it is.
set "RATCHET="
for /f "delims=" %%i in ('.venv\Scripts\python.exe -c "import importlib.util as u; print(u.find_spec('fleet_ratchets.test_value_ratchet').origin)"') do set "RATCHET=%%i"
if not defined RATCHET (echo the test value ratchet is not installed in .venv& exit /b 3)
.venv\Scripts\python.exe scripts\weekly_burst.py --ratchet "%RATCHET%" --ledger "%STATE%\gate-unit-ledger.jsonl" --coverage-map "%STATE%\test-value-coverage-map.json" --results-dir "%STATE%\weekly-burst"
set "BURST=%ERRORLEVEL%"
rem A reading, not a verdict: open flakes do not gate a merge, so they are listed here.
.venv\Scripts\python.exe -m fleet_ratchets.test_value_ratchet --rules flake-ledger --ledger "%STATE%\gate-unit-ledger.jsonl"
exit /b %BURST%
