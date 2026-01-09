from __future__ import annotations

import os

from dotenv import load_dotenv
from google.adk.a2a.utils.agent_to_a2a import to_a2a

from qos_system_lg.executor_agent import QosConfigExecutorAgent

"""
Real A2A executor service (based on Google ADK + a2a-sdk).

Description:
- `to_a2a()` converts an ADK Agent into a standard A2A service (Starlette app).
- This service automatically provides:
  - Agent Card (default `/.well-known/agent-card.json`)
  - A2A JSON-RPC Endpoint (default `/`)

Run example:
  EXECUTOR_HOST=127.0.0.1 EXECUTOR_PORT=8010 \\
    python -m uvicorn qos_system_lg.executor_api:app --host 127.0.0.1 --port 8010

Notes:
- `EXECUTOR_PORT` must match uvicorn’s `--port`, otherwise the URL in the Agent Card will not match.
"""

_here = os.path.dirname(os.path.abspath(__file__))
# 优先加载 `qos-system-lg/.env`（便于本目录自包含配置），再加载 CWD 的 `.env`（兼容旧用法）。
# First load `qos-system-lg/.env` (for self-contained configuration in this directory),
# then load `.env` from the CWD (for backward compatibility).
load_dotenv(os.path.join(_here, "..", ".env"))
load_dotenv()


def _get_host_port() -> tuple[str, int]:
    host = os.getenv("EXECUTOR_HOST", "127.0.0.1")
    port = int(os.getenv("EXECUTOR_PORT", "8010"))
    return host, port


_host, _port = _get_host_port()

# 执行器 Agent：存在 OPENAI_API_KEY 时使用真实 LLM，否则走离线模拟（保证演示可离线运行）
# Executor Agent: use a real LLM when OPENAI_API_KEY is present; otherwise use offline simulation
# (to ensure the demo can run offline).
executor_agent = QosConfigExecutorAgent(
    name="qos_config_executor",
    description="Execute remediation plans / push configurations (demo: simulated execution).",
)

# 生成标准 A2A 服务（Starlette app）
# Generate a standard A2A service (Starlette app)
app = to_a2a(executor_agent, host=_host, port=_port, protocol="http")
