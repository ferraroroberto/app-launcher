@echo off
chcp 65001 >nul
REM ============================================================================
REM  WEBAPP - standalone FastAPI launcher (listens as src\remote_bind.py decides)
REM ----------------------------------------------------------------------------
REM  Daily use: launch tray.bat instead — it adopt-or-spawns the webapp for
REM  you. This bat is for headless boxes, dev iteration, or when you want
REM  the webapp without the tray icon.
REM ============================================================================

setlocal
REM  This file lives in scripts\; the repo root is its parent.
for %%I in ("%~dp0..") do set "SCRIPT_DIR=%%~fI\"
set "VENV_PY=%SCRIPT_DIR%.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    echo [ERROR] .venv missing. Run setup.bat first.
    exit /b 1
)

cd /d "%SCRIPT_DIR%" || exit /b 1

REM The port is config\config.json webapp.port, read through the resolver the
REM tray uses; the literal is the fallback when the resolver cannot answer.
set "PORT=8445"
for /f "usebackq delims=" %%P in (`"%VENV_PY%" -m scripts.webapp_port`) do set "PORT=%%P"

REM Windows lets a second server bind a port that is already in use, so a start
REM from another checkout would share the live app's port. Refuse before binding.
"%VENV_PY%" -m src.launching.port_guard --port %PORT%
if errorlevel 1 exit /b 1

REM Auto-renew a Tailscale cert expiring within 30 days (no-op on a
REM self-signed cert or when no cert exists) — project-scaffolding#89.
"%VENV_PY%" "%SCRIPT_DIR%scripts\gen_tailscale_cert.py" --check

REM Where to listen is the fleet's one rule (src\remote_bind.py): every interface
REM over HTTPS once a password is set, this PC only until then. app.webapp.bind
REM prints the flags for app.webapp.serve and the state Settings reports.
set "BIND_ARGS="
for /f "usebackq delims=" %%A in (`"%VENV_PY%" -m app.webapp.bind serve-args`) do set "BIND_ARGS=%%A"
if not defined BIND_ARGS (
    echo [ERROR] Could not work out where to listen; see the message above.
    exit /b 1
)
for /f "usebackq delims=" %%S in (`"%VENV_PY%" -m app.webapp.bind state`) do set "LAUNCHER_BIND_STATE=%%S"
echo [INFO] remote access: %LAUNCHER_BIND_STATE% (%BIND_ARGS%)

REM app.webapp.serve is the one launch entry: HTTP/2 over TLS, on the selector
REM event loop (the proactor loop's accept path dies on one aborted client).
REM --loop adds the GIL switch-interval tuning (app\webapp\event_loop.py).
"%VENV_PY%" -m app.webapp.serve %BIND_ARGS% --loop app.webapp.event_loop:selector_loop_factory

exit /b %ERRORLEVEL%
