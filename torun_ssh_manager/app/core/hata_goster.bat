@echo off
title Hata Bulucu
color 0C
cd /d "%~dp0"
echo ===================================================
echo GIZLI SUNUCU YERINE EKRANDA CALISTIRMA MODU
echo Eger bir kütüphane veya kod hatasi varsa burada goreceksin!
echo ===================================================
call venv\Scripts\activate.bat
python -m uvicorn app.main:app --host 0.0.0.0 --port 8082
pause