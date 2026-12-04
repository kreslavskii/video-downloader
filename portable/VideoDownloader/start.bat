@echo off
setlocal
chcp 65001 >nul
title Загрузка видео — портативная версия
echo ======== Загрузка видео ========
echo Запускается портативное приложение для скачивания и конвертации видео.
echo.
cd /d "%~dp0"
if errorlevel 1 exit /b 1
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONHOME="
set "PYTHONPATH="
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
if errorlevel 1 goto failed
set "PATH=%~dp0runtime\ffmpeg\bin;%~dp0runtime\deno;%~dp0runtime\python;%PATH%"
set "DENO_DIR=%~dp0runtime\cache\deno"
set "DENO_NO_UPDATE_CHECK=1"
set "XDG_CACHE_HOME=%~dp0runtime\cache"
set "TEMP=%~dp0runtime\temp"
set "TMP=%TEMP%"
echo.
echo Открывается локальный интерфейс NiceGUI. Для остановки нажмите Ctrl+C.
"%~dp0runtime\python\python.exe" -B -X utf8 "%~dp0app.py" %*
if errorlevel 1 goto failed
exit /b 0

:failed
echo.
echo ОШИБКА: запуск не завершён. Подробности указаны выше.
echo Если прервалась загрузка компонентов, проверьте интернет и запустите start.bat снова.
pause
exit /b 1
