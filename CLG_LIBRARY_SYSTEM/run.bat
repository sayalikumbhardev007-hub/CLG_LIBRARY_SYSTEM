@echo off
REM Windows: double-click to install (first time) and start the app
if not exist .venv (
  python -m venv .venv
)
call .venv\Scripts\activate
pip install -r requirements.txt
python app.py
pause
