@echo off
title codex-proxy
echo ============================================
echo   codex-proxy
echo ============================================
echo.

if "%PROXY_API_KEY%"=="" (
    echo PROXY_API_KEY is not set.
    echo.
    set /p PROXY_API_KEY="Enter your API key: "
    echo.
)

pip install flask requests --quiet 2>nul
python server.py
pause
