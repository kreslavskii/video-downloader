@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
title Загрузка видео
echo ======== Загрузка видео ========
echo Запускается приложение для скачивания и конвертации видео.
echo.
set "PYTHONDONTWRITEBYTECODE=1"
cd /d "%~dp0"
if errorlevel 1 goto directory_failed

set "VENV_PYTHON=%~dp0.venv\Scripts\python.exe"
if exist "%VENV_PYTHON%" goto check_venv

where py >nul 2>nul
if errorlevel 1 goto try_python
py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul
if errorlevel 1 goto try_python
py -3 -m venv ".venv"
if errorlevel 1 goto environment_failed
goto check_venv

:try_python
python -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul
if errorlevel 1 goto python_missing
python -m venv ".venv"
if errorlevel 1 goto environment_failed

:check_venv
"%VENV_PYTHON%" -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul
if errorlevel 1 goto environment_invalid
"%VENV_PYTHON%" -c "import hashlib, pathlib, sys; marker = pathlib.Path('.venv/requirements.sha256'); digest = hashlib.sha256(pathlib.Path('requirements.txt').read_bytes()).hexdigest(); sys.exit(0 if marker.is_file() and marker.read_text(encoding='ascii').strip() == digest else 1)" >nul 2>nul
if not errorlevel 1 goto run

echo Installing application dependencies...
"%VENV_PYTHON%" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto dependencies_failed
"%VENV_PYTHON%" -c "import hashlib, pathlib; pathlib.Path('.venv/requirements.sha256').write_text(hashlib.sha256(pathlib.Path('requirements.txt').read_bytes()).hexdigest(), encoding='ascii')"
if errorlevel 1 goto dependencies_failed

:run
echo Открывается локальный интерфейс NiceGUI. Для остановки нажмите Ctrl+C.
"%VENV_PYTHON%" app.py %*
set "EXIT_CODE=%ERRORLEVEL%"
if "%EXIT_CODE%"=="0" exit /b 0
echo ERROR: Application stopped with exit code %EXIT_CODE%.
goto failed

:directory_failed
set "EXIT_CODE=%ERRORLEVEL%"
echo ERROR: Cannot open the application directory.
goto failed

:python_missing
set "EXIT_CODE=1"
echo ERROR: Python 3.11 or newer is required.
echo Install Python with the Windows launcher or add Python to PATH.
goto failed

:environment_failed
set "EXIT_CODE=%ERRORLEVEL%"
echo ERROR: Failed to create the virtual environment.
goto failed

:environment_invalid
set "EXIT_CODE=1"
echo ERROR: The existing .venv does not provide Python 3.11 or newer.
echo Rename or remove .venv, then launch start.bat again.
goto failed

:dependencies_failed
set "EXIT_CODE=%ERRORLEVEL%"
echo ERROR: Could not prepare application dependencies.
goto failed

:failed
pause
exit /b %EXIT_CODE%
