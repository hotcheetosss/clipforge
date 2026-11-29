@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist "data" mkdir data
if not exist "data\.deps-ok" (
  echo Устанавливаю зависимости, это нужно один раз...
  python -m pip install -q -r requirements.txt && echo ok> "data\.deps-ok"
)
python app.py
pause
