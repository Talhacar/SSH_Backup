@echo off
title Torun Metal NOC - Guncelleme
cd /d "%~dp0"

set YENI_KODLAR=%~1
if "%YENI_KODLAR%"=="" (
    echo [HATA] Yeni kodlarin oldugu klasoru fareyle tutup bu dosyanin uzerine birakin!
    pause
    exit /b 1
)

echo [1/3] Arka plandaki sistem durduruluyor...
taskkill /F /IM uvicorn.exe >nul 2>&1

echo [2/3] Yeni dosyalar kopyalaniyor (Veritabani silinmiyor!)...
robocopy "%YENI_KODLAR%" "%~dp0" /MIR /XD "venv" ".git" "__pycache__" /XF "network_manager.db" "config.ini" ".env"

echo [3/3] Sistem yeniden baslatiliyor...
start gizli_baslat.vbs

echo ================================
echo GUNCELLEME BASARILI!
echo ================================
pause