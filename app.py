#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
系统资源状态监控 —— 轻量单进程 Web 仪表盘
依赖：仅 Python 标准库 + psutil（已安装）
数据源：
  CPU 占用   : psutil.cpu_percent()
  CPU 温度   : /sys/class/hwmon/<k10temp|coretemp>/temp*_input（回退 psutil）
  内存占用   : psutil.virtual_memory()
  GPU 占用/温度/显存 : nvidia-smi 解析（无 pynvml 依赖，读取失败优雅降级）
"""
import json
import os
import socket
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psutil

HOST = "127.0.0.1"
PORT = int(os.environ.get("MONITOR_PORT", "8787"))
# 连续多少秒无请求即判定退出（前端每 1s 轮询一次；窗口放宽到 20s，
# 避免浏览器短暂卡顿/后台节流造成误判。可用 MONITOR_IDLE_TIMEOUT 覆盖）
IDLE_TIMEOUT = float(os.environ.get("MONITOR_IDLE_TIMEOUT", "20"))
HTML_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")


# ---------------- 心跳看门狗 ----------------
# 前端每秒轮询 /api/stats，后端据此记录最后活跃时间；
# 连续 IDLE_TIMEOUT 无任何请求，才视为页面已关闭并退出进程。
# 注意：计时一律用 time.monotonic()（单调时钟），不受系统挂起/恢复、
# NTP 校时等墙钟跳变影响，避免误判"页面关闭"。

_last_active_lock = threading.Lock()
_last_active = None  # None = 尚未有请求，暂不启用退出计时（浏览器一直没打开时进程会一直等待，不会误杀）


def mark_active():
    global _last_active
    with _last_active_lock:
        _last_active = time.monotonic()


def watchdog():
    while True:
        time.sleep(1)
        with _last_active_lock:
            la = _last_active
        if la is not None:
            idle = time.monotonic() - la
            if idle > IDLE_TIMEOUT:
                print(
                    "\n[看门狗] 已连续 %ds 未收到页面请求（页面可能已关闭），进程自动退出。" % int(idle),
                    flush=True,
                )
                os._exit(0)


# ---------------- 采集辅助 ----------------

def _read_text(path):
    try:
        with open(path, "r") as f:
            return f.read().strip()
    except (OSError, ValueError):
        return None


def _find_hwmon(name):
    """按 name 定位 hwmon 目录（如 k10temp / coretemp），应对编号漂移。"""
    base = "/sys/class/hwmon"
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return None
    for d in entries:
        if _read_text(os.path.join(base, d, "name")) == name:
            return os.path.join(base, d)
    return None


def cpu_temperature():
    """返回 CPU 温度（℃），读不到返回 None。优先读 hwmon，回退 psutil。"""
    # 1) 直接读内核 hwmon（最轻、最快）
    for chip in ("k10temp", "coretemp", "cpu_thermal", "zenpower"):
        d = _find_hwmon(chip)
        if not d:
            continue
        values = []
        for i in range(1, 6):
            raw = _read_text(os.path.join(d, "temp%d_input" % i))
            if raw is None:
                continue
            try:
                values.append(int(raw) / 1000.0)
            except ValueError:
                pass
        if values:
            return max(values)  # 取最热点（Tctl 等）
    # 2) 回退 psutil.sensors_temperatures()
    try:
        for chip, entries in psutil.sensors_temperatures().items():
            if not entries:
                continue
            vals = [e.current for e in entries if e.current is not None]
            if vals and (chip.startswith(("k10", "core", "cpu")) or "temp" in chip.lower()):
                return max(vals)
        for chip, entries in psutil.sensors_temperatures().items():
            vals = [e.current for e in entries if e.current is not None]
            if vals:
                return max(vals)
    except Exception:
        pass
    return None


def _parse_num(s):
    """解析 nvidia-smi 数值字段，兼容空值 / N/A。"""
    s = (s or "").strip()
    if not s or s.upper() in ("N/A", "[N/A]", "NOT SUPPORTED"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def gpu_stats():
    """通过 nvidia-smi 读取 GPU 指标；失败返回 None（不抛异常）。"""
    cmd = [
        "nvidia-smi",
        "--query-gpu=name,utilization.gpu,temperature.gpu,power.draw,power.limit,memory.used,memory.total",
        "--format=csv,noheader,nounits",
    ]
    try:
        out = subprocess.run(
            cmd, capture_output=True, text=True, timeout=3, check=False
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    line = out.stdout.strip().splitlines()[0]
    parts = [p.strip() for p in line.split(",")]
    if len(parts) < 7:
        return None
    try:
        name = parts[0]
        util = int(parts[1])
        temp = int(parts[2])
        mem_used = int(parts[5])
        mem_total = int(parts[6])
    except ValueError:
        return None
    power_draw = _parse_num(parts[3])
    power_limit = _parse_num(parts[4])
    power_percent = (
        round(power_draw / power_limit * 100.0, 1)
        if (power_draw is not None and power_limit)
        else None
    )
    return {
        "name": name,
        "utilization": util,
        "temperature": temp,
        "power_draw_w": power_draw,
        "power_limit_w": power_limit,
        "power_percent": power_percent,
        "memory_used_mb": mem_used,
        "memory_total_mb": mem_total,
        "memory_percent": round(mem_used / mem_total * 100.0, 1) if mem_total else None,
    }


def collect():
    """采集全部指标，返回可 JSON 序列化的 dict。"""
    cpu_percent = psutil.cpu_percent(interval=None)
    mem = psutil.virtual_memory()
    return {
        "timestamp": time.time(),
        "hostname": socket.gethostname(),
        "cpu": {
            "percent": round(cpu_percent, 1),
            "cores": psutil.cpu_count(logical=True) or 0,
        },
        "cpu_temp": cpu_temperature(),
        "memory": {
            "used": mem.used,
            "total": mem.total,
            "percent": round(mem.percent, 1),
        },
        "gpu": gpu_stats(),
    }


# ---------------- HTTP 服务 ----------------

_HTML_CACHE = None


def _html():
    global _HTML_CACHE
    if _HTML_CACHE is None:
        with open(HTML_FILE, "r", encoding="utf-8") as f:
            _HTML_CACHE = f.read().encode("utf-8")
    return _HTML_CACHE


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 静默访问日志
        pass

    def _send(self, status, body, ctype):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        mark_active()
        path = self.path.split("?", 1)[0]
        if path == "/api/stats":
            body = json.dumps(collect(), ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
        elif path in ("/", "/index.html"):
            self._send(200, _html(), "text/html; charset=utf-8")
        else:
            self._send(404, b"not found", "text/plain; charset=utf-8")


def main():
    # 预热 psutil.cpu_percent，保证首次请求即得到准确的 1s 采样
    psutil.cpu_percent(interval=None)
    try:
        server = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError as e:
        import errno
        if e.errno == errno.EADDRINUSE:
            print("错误：端口 %d 已被占用，说明可能已有一个实例在运行。" % PORT)
            print("可先访问 http://%s:%d 确认；如需重启，请先结束旧进程：" % (HOST, PORT))
            print("  fuser -k %d/tcp    # 或  pkill -f app.py" % PORT)
        else:
            print("启动失败：%s" % e)
        raise SystemExit(1)
    print("系统状态仪表盘已启动: http://%s:%d" % (HOST, PORT), flush=True)
    print("数据接口: http://%s:%d/api/stats" % (HOST, PORT), flush=True)
    print("连续 %gs 无请求（如页面已关闭）将自动退出（Ctrl+C 也可手动退出）" % IDLE_TIMEOUT, flush=True)
    # 启动看门狗线程（守护线程，随主进程退出）
    threading.Thread(target=watchdog, daemon=True).start()
    # 稍后自动打开浏览器（等 serve_forever 就绪，失败不影响运行）
    def _open_browser():
        try:
            webbrowser.open("http://%s:%d" % (HOST, PORT))
        except Exception:
            pass

    threading.Timer(0.5, _open_browser).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止", flush=True)


if __name__ == "__main__":
    main()
