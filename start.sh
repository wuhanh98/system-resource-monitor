#!/usr/bin/env bash
# 一键启动：进入脚本所在目录并启动仪表盘（会自动打开浏览器，关页后自动退出）
set -e
cd "$(dirname "$0")"
exec python3 app.py
