from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, Query
from fastapi.responses import StreamingResponse

from qos_system_lg.app_config import get_bool
from qos_system_lg.mcp_client import load_tools_from_mcp_json
from qos_system_lg.runlog import format_step_lines
from qos_system_lg.workflow import GraphState, build_workflow


_here = os.path.dirname(os.path.abspath(__file__))
# 优先加载 `qos-system-lg/.env`（便于本目录自包含配置），再加载 CWD 的 `.env`（兼容旧用法）。
# First load `qos-system-lg/.env` (for self-contained configuration in this directory),
# then load `.env` from the CWD (for backward compatibility).
load_dotenv(os.path.join(_here, "..", ".env"))
load_dotenv()


def _default_mcp_config_path() -> str:
    # 默认读取 qos-system-lg/mcp.json
    # By default, read qos-system-lg/mcp.json
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.abspath(os.path.join(here, "..", "mcp.json"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    FastAPI lifecycle: load MCP tools and compile the LangGraph at startup.
    FastAPI 生命周期：启动时加载 MCP tools，并编译 LangGraph。
    """

    config_path_env = os.getenv("MCP_CONFIG_PATH")
    config_path = config_path_env or _default_mcp_config_path()
    if config_path_env:
        config_path = os.path.expanduser(config_path)
        if not os.path.isabs(config_path):
            # `.env` is usually placed under qos-system-lg/; relative paths are also resolved
            # against that directory to avoid being affected by the CWD.
            # `.env` 通常放在 qos-system-lg/ 下；相对路径也按该目录解析，避免受 CWD 影响。
            project_root = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
            config_path = os.path.abspath(os.path.join(project_root, config_path))
    server_name = os.getenv("MCP_SERVER_NAME") or None
    read_tool_name = os.getenv("MCP_READ_TOOL_NAME") or "read_neo4j_cypher"
    write_tool_name = os.getenv("MCP_WRITE_TOOL_NAME") or "write_neo4j_cypher"
    email_tool_name = os.getenv("MCP_EMAIL_TOOL_NAME") or "send_email"
    # Real A2A: specify the executor’s Agent Card URL or base URL here
    # 真实 A2A：这里填写执行器的 Agent Card URL 或 base URL
    # - Recommended: http://127.0.0.1:8010/.well-known/agent-card.json
    # - Also valid: http://127.0.0.1:8010 (the well-known path will be auto-completed)
    # - 推荐：http://127.0.0.1:8010/.well-known/agent-card.json
    # - 也可：http://127.0.0.1:8010（会自动补全 well-known 路径）
    executor_url = (
        os.getenv("EXECUTOR_AGENT_CARD_URL")
        or os.getenv("EXECUTOR_A2A_URL")  # Backward-compatible variable name
        or "http://127.0.0.1:8010/.well-known/agent-card.json"
    )

    # If alert email is enabled, also include email-mcp in the load list by default
    # (even if MCP_SERVER_NAME only specifies neo4j-cypher).
    # 如果启用告警邮件，默认把 email-mcp 也纳入加载列表（即便 MCP_SERVER_NAME 只写了 neo4j-cypher）
    if get_bool("alerting", "enable_email_on_alarm", fallback=False):
        if server_name and server_name.strip().lower() != "all":
            names = {x.strip() for x in server_name.split(",") if x.strip()}
            if "email-mcp" not in names:
                server_name = server_name + ",email-mcp"

    mcp_verbose = str(os.getenv("MCP_VERBOSE") or "").strip().lower() in {"1", "true", "yes", "y"}
    tool_map = await load_tools_from_mcp_json(config_path=config_path, server_name=server_name, verbose=mcp_verbose)

    # Note: `get_neo4j_schema` depends on APOC; many local Neo4j environments
    # do not have APOC installed by default.
    # Here we no longer treat the schema tool as “required” to avoid meaningless errors/noise.
    #
    # 注意：`get_neo4j_schema` 依赖 APOC；很多本地 Neo4j 环境默认没装 APOC。
    # 这里不再把 schema 工具作为“必需”，避免无意义的报错/噪音。
    required = {read_tool_name, write_tool_name}
    if get_bool("alerting", "enable_email_on_alarm", fallback=False):
        required.add(email_tool_name)
    missing = [name for name in sorted(required) if name not in tool_map]
    if missing:
        raise RuntimeError(f"MCP tools missing: {missing}, available: {list(tool_map.keys())}")

    tools = list(tool_map.values())

    app.state.tool_map = tool_map
    app.state.tools = tools
    app.state.executor_url = executor_url
    app.state.graph = build_workflow(tools=tools, executor_a2a_url=executor_url)

    yield


app = FastAPI(title="QoS Demo Orchestrator (LangGraph + Neo4j MCP + A2A)", lifespan=lifespan)


@app.get("/health")
async def health() -> Dict[str, Any]:
    return {"ok": True}


@app.get("/run_demo")
async def run_demo(
    scenario: str = Query(default="QOS_DEMO", description="Neo4j demo scenario identifier (default: QOS_DEMO)"),
    flow_id: str = Query(default="FLOW-001", description="Flow node ID (default: FLOW-001)"),
) -> Dict[str, Any]:
    """
    Trigger an end-to-end demo run (strictly following the 6-step serial flow in the design document).
    触发一次端到端演示（严格按设计文档的 6 步串行）。
    """

    graph = app.state.graph
    init_state: GraphState = {"scenario": scenario, "flow_id": flow_id, "mcp_audit": [], "notifications": []}
    final_state: Dict[str, Any] = await graph.ainvoke(init_state)
    return final_state


@app.get("/run_demo_stream")
async def run_demo_stream(
    scenario: str = Query(default="QOS_DEMO", description="Neo4j demo scenario identifier (default: QOS_DEMO)"),
    flow_id: str = Query(default="FLOW-001", description="Flow node ID (default: FLOW-001)"),
    final_json: bool = Query(default=False, description="Append final state JSON at the end of the log stream (default: false)"),
) -> StreamingResponse:
    """
    Stream each LangGraph node’s key information step by step
    (“print as you go”, suitable for direct viewing via curl).

    以“走一步打印一步”的方式流式输出每个 LangGraph 节点的关键信息（适合 curl 直接查看）。

    Example:
    示例：
      curl -N http://127.0.0.1:8009/run_demo_stream
      curl -N "http://127.0.0.1:8009/run_demo_stream?final_json=1"
    """

    graph = app.state.graph
    init_state: GraphState = {"scenario": scenario, "flow_id": flow_id, "mcp_audit": [], "notifications": []}

    async def _gen():
        step_no = 0
        last_state: Optional[Dict[str, Any]] = None
        try:
            async for update in graph.astream(init_state, stream_mode="updates"):
                if not isinstance(update, dict):
                    continue
                for node_name, node_state in update.items():
                    if not isinstance(node_name, str) or not isinstance(node_state, dict):
                        continue
                    step_no += 1
                    last_state = node_state
                    for line in format_step_lines(step_no, node_name, node_state):
                        # Synchronously write to orchestrator.log
                        # (stdout/stderr are redirected to this file in the script).
                        # 同步写入 orchestrator.log（脚本里会重定向 stdout/stderr 到该文件）
                        print(line, flush=True)
                        yield line + "\n"
            if final_json and last_state is not None:
                yield "\n--- FINAL STATE (JSON) ---\n"
                yield json.dumps(last_state, ensure_ascii=False, indent=2) + "\n"
        except asyncio.CancelledError:
            # When the client disconnects, FastAPI/uvicorn will cancel the generator;
            # no need to spam errors.
            # 客户端断开时 FastAPI/uvicorn 会取消生成器；无需报错刷屏
            return
        except Exception as e:
            yield f"[run_demo_stream] ERROR: {e}\n"

    return StreamingResponse(_gen(), media_type="text/plain; charset=utf-8")
