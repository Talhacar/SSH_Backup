@echo off
title TORUN METAL NOC - HATA AYIKLAMA MODU
color 0C
cd /d "%~dp0"

echo ===================================================
echo   SISTEM GOZLEMLENEBILIR MODDA BASLATILIYOR
echo   Eger bir hata varsa bu ekran kapanmayacaktir.
echo ===================================================
echo.

if not exist venv (
    echo [HATA] venv klasoru bulunamadi! Once otomatik_kurulum.bat calistirin.
    pause
    exit
)

echo [*] Sanal ortam aktif ediliyor...
call venv\Scripts\activate.bat

echo [*] Port 8082 temizleniyor...
for /f "tokens=5" %%a in ('netstat -aon ^| findstr :8082') do taskkill /f /pid %%a >nul 2>&1

echo [*] Sunucu baslatiliyor... Lutfen bekleyin.
echo.
python -m uvicorn app.main:app --host 0.0.0.0 --port 8082
echo.
echo ===================================================
echo   UYGULAMA DURDU VEYA COKTU!
echo   Lutfen yukaridaki hata mesajlarini inceleyin.
echo ===================================================
pause