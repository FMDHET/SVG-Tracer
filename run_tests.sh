#!/bin/sh
# Regressionstests: Exportformate (ohne und mit Oberfläche). Belastungstest: tests/stress.py
cd "$(dirname "$0")/tests" && exec ../.venv/bin/python -m unittest discover -s . -p "test_*.py" "$@"
