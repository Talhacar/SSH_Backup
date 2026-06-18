@echo off
title Torun Metal NOC - Kurulum
color 0A
cd /d "%~dp0"

echo =========================================================
echo   TORUN METAL NOC - GARANTILI KURULUM MOTORU
echo =========================================================

echo [*] Adim 1: Eski sunucu kalintilari temizleniyor...
for /f "tokens=5" %%a in ('netstat -aon ^| findstr :8082') do taskkill /f /pid %%a >nul 2>&1

if exist venv goto atla
echo [*] Adim 2: venv olusturuluyor, lutfen bekleyin...
python -m venv venv
call venv\Scripts\activate.bat
python -m pip install --upgrade pip
echo [*] Adim 3: Kutuphaneler indiriliyor...
python -m pip install -r requirements.txt
:atla

echo [*] Adim 4: VBS Baslatici hazirlaniyor...
echo Set WshShell = CreateObject("WScript.Shell") > gizli_baslat.vbs
echo WshShell.CurrentDirectory = "%~dp0" >> gizli_baslat.vbs
echo WshShell.Run "cmd /c """"venv\Scripts\python.exe"""" -m uvicorn app.main:app --host 0.0.0.0 --port 8082", 0, False >> gizli_baslat.vbs
echo Set WshShell = Nothing >> gizli_baslat.vbs

echo [*] Adim 5: Baslangica ekleniyor...
reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v "TorunMetal_NOC" /t REG_SZ /d "\"%~dp0gizli_baslat.vbs\"" /f >nul 2>&1

echo [*] Sistem arka planda baslatiliyor...
start gizli_baslat.vbs

echo.
echo =========================================================
echo   KURULUM KUSURSUZ TAMAMLANDI!
echo   Chrome'a girin: http://localhost:8082
echo   (Bu pencereyi kapatabilirsiniz)
echo =========================================================
pause