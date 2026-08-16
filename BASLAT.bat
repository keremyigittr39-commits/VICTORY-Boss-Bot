@echo off
chcp 65001 >nul
title VICTORY Boss Takip Botu
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [HATA] Once KURULUM.bat dosyasini calistir.
    pause
    exit /b 1
)

if not exist ".env" (
    echo [HATA] .env bulunamadi. Once KURULUM.bat dosyasini calistir.
    pause
    exit /b 1
)

echo ============================================================
echo              VICTORY BOSS TAKIP BOTU
echo ============================================================
echo Bot baslatiliyor...
echo Kapatmak icin bu pencereyi kapatabilir veya CTRL+C yapabilirsin.
echo.
".venv\Scripts\python.exe" bot.py

echo.
echo Bot durdu.
pause
