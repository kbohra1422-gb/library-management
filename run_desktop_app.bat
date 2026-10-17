@echo off
title 📚 LibManager - Library Management Desktop Application
cls
echo ========================================================
echo   📚 LibManager - Desktop Application Edition
echo ========================================================
echo.
echo Launching LibManager Desktop Application window...
echo.
python main.py
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [ERROR] An error occurred while running the application.
    pause
)

