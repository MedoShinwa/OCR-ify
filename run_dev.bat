@echo off
rem Run OCR-ify from source on Windows (creates .venv on first run).
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment...
    py -3.12 -m venv .venv 2>nul || python -m venv .venv
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :error
)
".venv\Scripts\python.exe" -m ocrify %*
goto :eof

:error
echo.
echo Installing the requirements failed. See the messages above.
pause
