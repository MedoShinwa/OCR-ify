@echo off
rem Start OCR-ify with a console window, so you can see what it is doing (useful for troubleshooting).
cd /d "%~dp0"
"%~dp0python\python.exe" -m ocrify %*
echo.
pause
