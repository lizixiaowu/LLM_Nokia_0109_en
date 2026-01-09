#!/usr/bin/env bash
set -euo pipefail

# QoS Demo stop script: read .demo_pids and kill processes
# QoS Demo 停止脚本：读取 .demo_pids 并 kill

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PID_FILE="$ROOT_DIR/.demo_pids"

if [[ ! -f "$PID_FILE" ]]; then
  echo "[stop] pid file not found: $PID_FILE"
  # Fallback: try to clean up leftover uvicorn processes
  # (to avoid port conflicts causing new startups to fail)
  # 兜底：尝试清理遗留的 uvicorn 进程（避免端口占用导致新启动失败）
  pids="$(ps -ef | grep -E "uvicorn qos_system_lg\\.(executor_api|orchestrator_api)" | grep -v grep | awk '{print $2}' || true)"
  if [[ -n "${pids}" ]]; then
    echo "[stop] killing leftover uvicorn pids: ${pids}"
    kill ${pids} 2>/dev/null || true
  fi
  exit 0
fi

read -r EXECUTOR_PID ORCH_PID <"$PID_FILE" || true

if [[ -n "${EXECUTOR_PID:-}" ]]; then
  kill "$EXECUTOR_PID" 2>/dev/null || true
fi

if [[ -n "${ORCH_PID:-}" ]]; then
  kill "$ORCH_PID" 2>/dev/null || true
fi

rm -f "$PID_FILE"

# Fallback: if the pid file is inaccurate or processes have forked/restarted,
# do another cleanup based on the command line
# 兜底：如果 pid 文件不准或进程已 fork/重启，按命令行再清一次
pids="$(ps -ef | grep -E "uvicorn qos_system_lg\\.(executor_api|orchestrator_api)" | grep -v grep | awk '{print $2}' || true)"
if [[ -n "${pids}" ]]; then
  echo "[stop] killing leftover uvicorn pids: ${pids}"
  kill ${pids} 2>/dev/null || true
fi

echo "[stop] done"
