@echo off
setlocal
set "RADIOCONDA_ACTIVATE=%USERPROFILE%\radioconda\Scripts\activate.bat"

if not exist "%RADIOCONDA_ACTIVATE%" (
    echo [ERROR] Radioconda activate script not found at "%RADIOCONDA_ACTIVATE%"
    echo Please install Radioconda or update RADIOCONDA_ACTIVATE in launch.bat.
    pause
    exit /b 1
)

call "%RADIOCONDA_ACTIVATE%"
cd /d "%~dp0"
echo Launching GNU Radio GNSS (L1 / L5 / S-Band) Anti-Jamming & Anti-Spoofing Dashboard...
python -m dashboard.anti_jam_spoof_dashboard
endlocal
