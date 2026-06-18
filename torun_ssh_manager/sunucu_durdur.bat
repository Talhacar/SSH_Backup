@echo off
title NOC Sunucu Durdur
echo Arka plandaki NOC sunucusu (Port 8082) kapatiliyor...
FOR /F "tokens=5" %%T IN ('netstat -a -n -o ^| findstr :8082') DO taskkill /PID %%T /F >nul 2>&1
echo Basariyla kapatildi!