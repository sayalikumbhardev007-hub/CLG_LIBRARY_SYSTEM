#!/usr/bin/env bash
# Linux / macOS: ./run.sh
set -e
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
