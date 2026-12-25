@REM This Source Code Form is subject to the terms of the Mozilla Public
@REM License, v. 2.0. If a copy of the MPL was not distributed with this
@REM file, You can obtain one at https://mozilla.org/MPL/2.0/.

@echo off
setlocal
cd /d "%~dp0"
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
if exist "%~dp0.venv\Scripts\python.exe" (
  "%~dp0.venv\Scripts\python.exe" -B -m noodle_stretcher.gpu.gpu2pipe %*
  exit /b %errorlevel%
)
python -B -m noodle_stretcher.gpu.gpu2pipe %*
exit /b %errorlevel%
