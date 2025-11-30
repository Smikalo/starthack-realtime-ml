#!/bin/bash
set -e

echo "=== Restarting with Code Fixes ==="

# 1. Start Server using the existing venv
# Note: Ensure you are in the project root
./venv/bin/python -m uvicorn main:app --host 0.0.0.0 --port 5147 --reload