@echo off
chcp 65001 >nul
SETLOCAL

:: Запуск backend Open WebUI из корня или из папки backend.
SET "BACKEND_DIR=%~dp0"
SET "ROOT_DIR=%BACKEND_DIR%.."

IF NOT EXIST "%ROOT_DIR%\chain\launch.py" (
  echo Не найден chain\launch.py. Запускайте start_windows.bat из репозитория проекта.
  exit /b 1
)

SET "PYTHON=%ROOT_DIR%\.venv\Scripts\python.exe"
IF NOT EXIST "%PYTHON%" SET "PYTHON=%BACKEND_DIR%venv\Scripts\python.exe"
IF NOT EXIST "%PYTHON%" SET "PYTHON=%ROOT_DIR%\src\venv\Scripts\python.exe"
IF NOT EXIST "%PYTHON%" (
  echo Не найдено Python-окружение.
  echo Создайте окружение в корне проекта и установите зависимости:
  echo   python -m venv .venv
  echo   .\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
  exit /b 1
)

"%PYTHON%" "%ROOT_DIR%\chain\launch.py"
SET "EXIT_CODE=%ERRORLEVEL%"
ENDLOCAL & exit /b %EXIT_CODE%
