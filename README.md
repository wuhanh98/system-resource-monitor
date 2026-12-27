# System Resource Monitor

轻量级系统资源监控仪表盘 —— 单进程 Web 应用，在浏览器中实时查看 CPU、内存与 NVIDIA GPU 状态。

**特点：零框架依赖。** 后端仅使用 Python 标准库 + `psutil`，前端为单文件 HTML（无 npm、无构建步骤），GPU 数据通过解析 `nvidia-smi` 输出获取（无需 `pynvml`），读取失败时优雅降级、不影响其余指标展示。

## 功能

- 🖥️ **CPU**：占用率（psutil 采样）、逻辑核心数、温度（优先读取内核 `hwmon`：k10temp / coretemp / zenpower / cpu_thermal，回退 `psutil.sensors_temperatures()`，取最热点）
- 🧠 **内存**：已用 / 总量 / 占用百分比
- 🎮 **GPU**（NVIDIA）：型号、占用率、温度、功耗（当前 / 上限 / 百分比）、显存（已用 / 总量 / 百分比）
- 🔒 **仅本机监听**：服务只绑定 `127.0.0.1`，不对外暴露
- 💤 **心跳看门狗**：前端每秒轮询，连续无请求（默认 20s，即页面已关闭）进程自动退出，不留后台僵尸进程
- 🌐 **自动打开浏览器**：启动后自动在默认浏览器打开仪表盘

## 快速开始

### 环境要求

- Python 3.7+
- `psutil`（唯一第三方依赖）
- NVIDIA 驱动与 `nvidia-smi`（可选，无 GPU 时 GPU 卡片自动隐藏）

### 安装与运行

```bash
# 安装依赖
pip install psutil

# 方式一：一键启动脚本（自动打开浏览器）
./start.sh

# 方式二：直接运行
python3 app.py
```

启动后访问 <http://127.0.0.1:8787>，关闭浏览器页面后进程会自动退出（也可 `Ctrl+C` 手动停止）。

## 配置（环境变量）

| 变量 | 默认值 | 说明 |
|---|---|---|
| `MONITOR_PORT` | `8787` | 监听端口（仅绑定 127.0.0.1） |
| `MONITOR_IDLE_TIMEOUT` | `20` | 连续多少秒无请求即判定页面已关闭并自动退出 |

示例：

```bash
MONITOR_PORT=9000 ./start.sh
```

若端口被占用（例如已有实例在运行），程序会提示如何确认或结束旧进程：

```bash
fuser -k 8787/tcp    # 或 pkill -f app.py
```

## API

| 路径 | 说明 |
|---|---|
| `GET /` | 仪表盘页面（单文件 HTML） |
| `GET /api/stats` | 返回 JSON 格式的实时指标（前端每 1s 轮询一次） |

`/api/stats` 响应示例：

```json
{
  "timestamp": 1735286400.0,
  "hostname": "my-host",
  "cpu": { "percent": 12.3, "cores": 16 },
  "cpu_temp": 54.0,
  "memory": { "used": 8589934592, "total": 34359738368, "percent": 25.0 },
  "gpu": {
    "name": "NVIDIA GeForce RTX 4090",
    "utilization": 35,
    "temperature": 61,
    "power_draw_w": 120.5,
    "power_limit_w": 450.0,
    "power_percent": 26.8,
    "memory_used_mb": 4096,
    "memory_total_mb": 24576,
    "memory_percent": 16.7
  }
}
```

无 GPU 或 `nvidia-smi` 不可用时，`gpu` 字段为 `null`，`cpu_temp` 读不到时为 `null`。

## 项目结构

```
.
├── app.py        # 后端：指标采集 + HTTP 服务 + 看门狗（单文件）
├── index.html    # 前端：单文件仪表盘（内联 CSS/JS，每秒轮询 /api/stats）
├── start.sh      # 一键启动脚本
└── LICENSE       # MIT
```

## 设计说明

- **温度取值**：直接读 `/sys/class/hwmon/<chip>/temp*_input` 并按 chip 名（而非编号）定位目录，避免编号漂移；取所有温度传感器中的最大值（Tctl 等最热点）。
- **GPU 采集**：通过 `nvidia-smi --query-gpu=... --format=csv,noheader,nounits` 子进程解析，3s 超时保护；任何失败都返回 `None` 而非抛异常。
- **看门狗计时**：一律使用 `time.monotonic()` 单调时钟，不受系统挂起/恢复、NTP 校时等墙钟跳变影响，避免误判"页面已关闭"。

## License

[MIT](LICENSE)