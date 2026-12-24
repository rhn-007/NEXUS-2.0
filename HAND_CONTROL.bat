@echo off
setlocal
title Standalone Hand-Controlled Desktop

cd /d "%~dp0"

set "MAIN_PYTHON=%~dp0venv\Scripts\python.exe"
set "HAND_PYTHON=D:\NEXUS_MODELS\hand_control\venv\Scripts\python.exe"
set "HAND_MODEL=D:\NEXUS_MODELS\hand_control\models\hand_landmarker.task"

if not exist "%MAIN_PYTHON%" (
    echo ERROR: Main project Python environment was not found:
    echo %MAIN_PYTHON%
    echo.
    echo Create or restore the NEXUS venv before launching standalone desktop control.
    pause
    exit /b 1
)

if not exist "%HAND_PYTHON%" (
    echo ERROR: Dedicated hand-control Python environment was not found:
    echo %HAND_PYTHON%
    pause
    exit /b 1
)

if not exist "%HAND_MODEL%" (
    echo ERROR: MediaPipe hand landmark model was not found:
    echo %HAND_MODEL%
    pause
    exit /b 1
)

set "NEXUS_HAND_PYTHON=%HAND_PYTHON%"
"%MAIN_PYTHON%" -m hand_control.standalone %*
set "EXIT_CODE=%ERRORLEVEL%"

echo.
if not "%EXIT_CODE%"=="0" (
    echo Hand control exited with code %EXIT_CODE%.
) else (
    echo Hand control closed.
)
pause
exit /b %EXIT_CODE%
