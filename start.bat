@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist "data" mkdir data

where python >nul 2>nul
if errorlevel 1 (
  echo Python не найден. Установите Python 3.10+ с https://www.python.org/downloads/
  echo и при установке отметьте галочку "Add Python to PATH".
  pause
  exit /b 1
)

if not exist "data\.deps-ok" (
  echo Первый запуск: устанавливаю зависимости, это займёт несколько минут...
  python -m pip install -q -r requirements.txt
  if errorlevel 1 (
    echo Не удалось установить зависимости. Проверьте интернет и запустите ещё раз.
    pause
    exit /b 1
  )
  where nvidia-smi >nul 2>nul
  if not errorlevel 1 (
    echo Найдена видеокарта NVIDIA: ставлю библиотеки для ускорения...
    python -m pip install -q -r requirements-gpu.txt
  )
  echo ok> "data\.deps-ok"
)
python app.py
pause
