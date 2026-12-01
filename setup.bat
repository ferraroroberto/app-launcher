@echo off
chcp 65001 >nul
REM ============================================================================
REM  SETUP - install this app on this PC, or bring its setup up to date
REM ----------------------------------------------------------------------------
REM  Vendored verbatim as setup.bat at the repo root (manifest key setup_bat);
REM  never edit the copy. What is specific to the app is declared in the
REM  [install] table of .fleet.toml, and an after-install step of its own goes
REM  in scripts\setup_after.bat (below).
REM  Safe to run any number of times; it never overwrites what this PC has
REM  configured. The work is src\installer.py (docs\install.md):
REM    setup.bat            create .venv, install requirements, create missing
REM                         configs, add keys a settings file lacks (after a
REM                         backup), end with required and optional checklists
REM    setup.bat -WhatIf    list every change, make none
REM    setup.bat -Startup   also start the app at log on
REM    setup.bat -MigrateFrom <old folder> [-StopOld] [-Json]
REM                         in a fresh clone: copy this PC's declared files from
REM                         an existing install, install, start, verify
REM    setup.bat -Replace <install> [-WhatIf] [-Json]
REM                         in a fresh clone beside an install of any age:
REM                         find the copy that runs (a suffixed sibling or
REM                         the port's holder included), stop every copy,
REM                         rename <install> to <install>.bak-YYYYMMDD-N,
REM                         move this clone to its path, migrate from the
REM                         live copy
REM    setup.bat -InPlace [-WhatIf] [-Json]
REM                         the same from the install itself: clone its origin
REM                         to <folder>.incoming first
REM  AFTER-INSTALL STEP: scripts\setup_after.bat, the repo's own file, is called
REM  when it is there, after a run that ended with exit code 0, -WhatIf runs
REM  included. It gets this run's arguments as typed, the repo root as current
REM  folder and PY_EXE / PY_ARGS (the python that ran the installer). Under
REM  -WhatIf it must change nothing. Under -Json its output goes to stderr, so
REM  the report stays the whole of stdout. Its exit code becomes this run's, so
REM  it ends with `exit /b`. -InPlace and -Replace reach it through the
REM  -MigrateFrom they run in the moved clone (not under -WhatIf).
REM  A batch file, not a .ps1, so the PowerShell execution policy (AllSigned
REM  included) never refuses it. Keep this file ASCII-only: cmd.exe reads ahead
REM  in the codepage that was active before chcp 65001 ran.
REM ============================================================================

setlocal
set "SCRIPT_DIR=%~dp0"

REM  -Replace names the install relative to the caller's folder, so it is made
REM  absolute before the cd below; "\." drops a trailing backslash, which would
REM  escape the closing quote it is passed in.
set "IN_PLACE="
set "REPLACE="
set "REPLACE_FLAG="
set "TAKE="
for %%A in (%*) do (
  if defined TAKE (
    for %%P in ("%%~A\.") do set "REPLACE=%%~fP"
    set "TAKE="
  )
  if /i "%%~A"=="-InPlace" set "IN_PLACE=1"
  if /i "%%~A"=="-Replace" (
    set "IN_PLACE=1"
    set "REPLACE_FLAG=1"
    set "TAKE=1"
  )
)
if defined REPLACE_FLAG if not defined REPLACE goto :no_replace_target

cd /d "%SCRIPT_DIR%" || exit /b 1

REM  The repo's own python once .venv exists, else the system one (the py
REM  launcher first: a bare `python` on PATH can be the Microsoft Store stub).
REM  -InPlace and -Replace always take the system one: they rename the folder
REM  .venv is in.
set "PY_EXE=%SCRIPT_DIR%.venv\Scripts\python.exe"
set "PY_ARGS="
if not defined IN_PLACE if exist "%PY_EXE%" goto :run
set "PY_EXE="
where py >nul 2>nul && set "PY_EXE=py" && set "PY_ARGS=-3"
if not defined PY_EXE where python >nul 2>nul && set "PY_EXE=python"
if not defined PY_EXE goto :no_python
if defined IN_PLACE goto :in_place

:run
REM  -I: isolated mode keeps src\ off sys.path, so the app's src package is never
REM  imported before its requirements exist.
"%PY_EXE%" %PY_ARGS% -I "%SCRIPT_DIR%src\installer.py" %*
REM  Not `if errorlevel 1`: a crashed python exits with a negative code.
if not "%ERRORLEVEL%"=="0" exit /b %ERRORLEVEL%
set "AFTER=%SCRIPT_DIR%scripts\setup_after.bat"
if not exist "%AFTER%" exit /b 0
for %%A in (%*) do for %%J in (-Json --json) do if /i "%%~A"=="%%J" goto :after_json
call "%AFTER%" %*
exit /b %ERRORLEVEL%

:after_json
call "%AFTER%" %* 1>&2
exit /b %ERRORLEVEL%

:in_place
REM  Windows will not rename a folder a process lives in, so the run moves out:
REM  a temporary copy of this clone's migration modules, the system python, and
REM  a current folder outside the tree. The run, the removal of the stage folder
REM  and the exit share one line because once the folders are renamed, the next
REM  line cmd.exe would read is in another file, or in none. Even ending the
REM  batch looks the file up again, which fails with exit code 1 once -Replace
REM  has renamed it away, so (goto) first leaves this batch, then cmd /c exit
REM  sets the code. The current folder is %TEMP%, not the stage, so nothing
REM  holds the stage open when it is removed.
REM  cmd.exe seeds RANDOM from the clock in seconds, so runs started in the same
REM  second draw the same name. mkdir succeeds for one of them only and so claims
REM  the folder; the others count on to a name of their own.
set "STAGE_BASE=%TEMP%\setup-inplace-%RANDOM%%RANDOM%"
set "STAGE=%STAGE_BASE%"
set "STAGE_TRY=1"
:claim_stage
mkdir "%STAGE%" 2>nul && goto :staged
set /a STAGE_TRY+=1
set "STAGE=%STAGE_BASE%-%STAGE_TRY%"
if %STAGE_TRY% leq 100 goto :claim_stage
goto :no_stage

:staged
copy /y "%SCRIPT_DIR%src\installer_migrate.py" "%STAGE%\" >nul || goto :stage_failed
copy /y "%SCRIPT_DIR%src\installer_declaration.py" "%STAGE%\" >nul || goto :stage_failed
copy /y "%SCRIPT_DIR%src\ports_scan.py" "%STAGE%\" >nul || goto :stage_failed
copy /y "%SCRIPT_DIR%src\installer_inplace.py" "%STAGE%\" >nul || goto :stage_failed
cd /d "%TEMP%"
if defined REPLACE goto :replace
"%PY_EXE%" %PY_ARGS% -I "%STAGE%\installer_inplace.py" -Folder "%SCRIPT_DIR%." %* & if errorlevel 1 ((goto) 2>nul & rmdir /s /q "%STAGE%" & cmd /d /c exit 1) else ((goto) 2>nul & rmdir /s /q "%STAGE%" & cmd /d /c exit 0)

:replace
"%PY_EXE%" %PY_ARGS% -I "%STAGE%\installer_inplace.py" -Folder "%REPLACE%" -Incoming "%SCRIPT_DIR%." %* & if errorlevel 1 ((goto) 2>nul & rmdir /s /q "%STAGE%" & cmd /d /c exit 1) else ((goto) 2>nul & rmdir /s /q "%STAGE%" & cmd /d /c exit 0)

:stage_failed
rmdir /s /q "%STAGE%"
exit /b 1

:no_stage
echo ERROR: could not create a folder for this run under "%TEMP%"; nothing was changed. Check that it exists and can be written, then run setup.bat again.
exit /b 1

:no_replace_target
echo ERROR: -Replace needs the install to replace, e.g. setup.bat -Replace ..\^<app^>
exit /b 1

:no_python
echo ERROR: no Python found. Install Python 3.11 or newer from python.org, then run setup.bat again.
exit /b 1
