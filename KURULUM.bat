@echo off
chcp 65001 >nul
title VICTORY Boss Bot - Kurulum
cd /d "%~dp0"

echo ============================================================
echo              VICTORY BOSS TAKIP BOTU - KURULUM
echo ============================================================
echo.

where py >nul 2>nul
if errorlevel 1 (
    echo [HATA] Python bulunamadi.
    echo Python 3.11 veya 3.12 kur ve "Add Python to PATH" secenegini isaretle.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/4] Sanal ortam olusturuluyor...
    py -3 -m venv .venv
    if errorlevel 1 goto :error
) else (
    echo [1/4] Sanal ortam zaten var.
)

echo [2/4] pip guncelleniyor...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :error

echo [3/4] Kutuphaneler kuruluyor...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :error

if not exist ".env" (
    echo [4/4] .env dosyasi olusturuluyor...
    copy /Y ".env.example" ".env" >nul
) else (
    echo [4/4] .env zaten var.
)

echo.
echo ============================================================
echo KURULUM TAMAMLANDI
echo ============================================================
echo.
echo Simdi acilacak .env dosyasina:
echo 1- DISCORD_TOKEN
echo 2- GUILD_ID
echo bilgilerini yaz ve kaydet.
echo.
start "" notepad ".env"
pause
exit /b 0

:error
echo.
echo [HATA] Kurulum sirasinda hata olustu.
pause
exit /b 1
