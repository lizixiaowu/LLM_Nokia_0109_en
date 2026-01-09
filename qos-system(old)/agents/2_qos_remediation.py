import uvicorn
import json
import os
import sys
import asyncio
from fastapi import FastAPI
from langgraph.graph import StateGraph, END
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field
from typing import Dict, Any, List
from models.a2a_models import A2AMessage, RemediationPlan
from .agent_card_generator import AGENT_CONFIGS, generate_agent_card
from .llm_utils import invoke_pydantic, model_dump

# === 新增 MCP 相关的库 ===
from langchain_mcp_adapters.tools import load_mcp_tools

# --- 配置 ---
AGENT_NAME = "QoS Remediation Agent"

# 必须加载 .env 以获取 OPENAI_API_KEY / OPENAI_MODEL
from dotenv import load_dotenv
load_dotenv() 

llm = ChatOpenAI(
    model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
    base_url=os.getenv("OPENAI_BASE_URL"),
)

def _run_coro_safely(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    return None


def _load_mcp_tool_from_config():
    config_path = os.getenv(
        "MCP_CONFIG_PATH",
        os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "mcp.json")),
    )
    server_name = os.getenv("MCP_SERVER_NAME") or "neo4j"
    tool_name = os.getenv("MCP_TOOL_NAME") or "query_knowledge_graph"

    if not os.path.exists(config_path):
        print(f"[{AGENT_NAME}] MCP config not found at {config_path}; skipping MCP tool load.")
        return None

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)

        servers = cfg.get("mcpServers") or cfg.get("servers") or {}
        if not isinstance(servers, dict) or not servers:
            print(f"[{AGENT_NAME}] MCP config has no servers; skipping MCP tool load. ({config_path})")
            return None

        if server_name not in servers:
            server_name = next(iter(servers.keys()))

        server_cfg = servers[server_name]
        if not isinstance(server_cfg, dict):
            raise ValueError(f"Invalid server config for '{server_name}'")

        transport = server_cfg.get("transport", "stdio")
        if transport != "stdio":
            raise ValueError(f"Only stdio MCP servers are supported here (got transport={transport})")

        env = os.environ.copy()
        if isinstance(server_cfg.get("env"), dict):
            env.update({k: str(v) for k, v in server_cfg["env"].items()})

        connection = {
            "transport": "stdio",
            "command": server_cfg["command"],
            "args": server_cfg.get("args", []),
            "env": env,
        }
        if "cwd" in server_cfg:
            connection["cwd"] = server_cfg["cwd"]

        print(f"[{AGENT_NAME}] Loading MCP tools via {config_path} (server={server_name})...")
        tools = _run_coro_safely(load_mcp_tools(None, connection=connection, server_name=server_name))
        if tools is None:
            print(f"[{AGENT_NAME}] MCP tools not loaded (event loop already running).")
            return None

        tool = next((t for t in tools if t.name == tool_name), None)
        if not tool:
            available = [t.name for t in tools]
            raise ValueError(f"Tool '{tool_name}' not found. Available: {available}")

        print(f"[{AGENT_NAME}] MCP tool loaded successfully: {tool.name}")
        return tool

    except Exception as e:
        print(f"[{AGENT_NAME}] Failed to load MCP tools from config: {e}")
        return None


neo4j_tool = _load_mcp_tool_from_config()

# --- State Model (保持不变) ---
class GraphState(BaseModel):
    alarm_data: Dict[str, Any] = Field(default_factory=dict)
    topology: Dict[str, Any] = Field(default_factory=dict)
    plan: RemediationPlan = None
    error: str = None
    step: str = "START"

# === 模型定义 (保持不变) ===
class PathFindingRequest(BaseModel):
    cypher_query: str = Field(description="The exact Cypher query to find an alternative path.")
    reasoning: str = Field(description="Why you chose this query logic.")

class ActionDetails(BaseModel):
    interface: str = Field(description="The specific interface name to configure")
    new_qos_level: str = Field(description="The policy name")
    reason: str = Field(description="Technical reason")

class StrictRemediationPlan(BaseModel):
    plan_id: str = Field(description="Unique ID")
    device_id: str = Field(description="Target device hostname")
    priority: int = Field(description="Execution priority")
    actions: ActionDetails

# === 移除：旧的 run_cypher_query 函数 ===
# def run_cypher_query(query): ... (删除)

# === 核心逻辑 Node ===
def analyze_and_plan(state: GraphState) -> GraphState:
    print(f"[{AGENT_NAME}] Step 1: Analyzing Congestion & Consulting Neo4j via MCP...")
    
    source_node = state.alarm_data.get("source", "Router-A") 
    dest_node = state.alarm_data.get("destination", "Router-B")
    
    # --- Phase 1: 让 LLM 写查询语句 ---
    prompt_cypher = f"""
    You are a Network Traffic Engineer.
    [Situation]
    The direct link from '{source_node}' to '{dest_node}' is congested.
    We need to find an ALTERNATIVE path in the graph database.
    
    [Task]
    Write a Cypher query to find paths from node {{id: '{source_node}'}} to node {{id: '{dest_node}'}}.
    IMPORTANT: The relationships (:CONNECTED_TO) must have available capacity.
    Filter condition: r.capacity - r.load > 5.0 (We need 5Mbps).
    
    Return the path or the next hop interface.
    """
    
    try:
        query_req = invoke_pydantic(llm, prompt_cypher, PathFindingRequest)
        print(f"[{AGENT_NAME}] Generated Cypher: {query_req.cypher_query}")
        
        # --- Phase 2: 执行查询 (改为调用 MCP 工具) ---
        print(f"[{AGENT_NAME}] Executing Cypher via MCP Tool...")
        
        if neo4j_tool:
            # === 这里是改动的核心 ===
            # 直接调用 tool.invoke，传入 MCP 定义的参数名 (cypher_query)
            tool_output = neo4j_tool.invoke({"cypher_query": query_req.cypher_query})
            
            # MCP 返回的通常是字符串形式的结果，我们需要解析或直接给 LLM
            # 假设 Server 返回的是 "str(results)"，这里我们直接给 LLM 读
            db_result = tool_output
        else:
            db_result = "Error: MCP Tool is not available."

        print(f"[{AGENT_NAME}] MCP Result: {db_result}")
        
        # --- Phase 3: 生成修复计划 (保持不变) ---
        prompt_plan = f"""
        Context: Congestion on {source_node} -> {dest_node}.
        Neo4j Path Search Result: {db_result}
        
        Task: Create a Remediation Plan.
        1. If a path was found, identify the OUTGOING INTERFACE on {source_node}.
        2. Set 'new_qos_level' to 'PBR_Redirect'.
        3. Explain the reroute path in 'reason'.
        
        If result is empty or indicates error, explain that no path exists.
        """
        
        strict_plan = invoke_pydantic(llm, prompt_plan, StrictRemediationPlan)
        
        print(f"[{AGENT_NAME}] LLM Decision: {strict_plan.actions.reason}")

        state.plan = RemediationPlan(**model_dump(strict_plan))
        state.step = "PLAN_GENERATED"

    except Exception as e:
        print(f"[{AGENT_NAME}] Critical Error: {e}")
        import traceback
        traceback.print_exc()
        state.error = str(e)
        state.step = "ERROR"
        
    return state

# --- LangGraph Definition (保持不变) ---
workflow = StateGraph(GraphState)
workflow.add_node("analyze_plan", analyze_and_plan)
workflow.set_entry_point("analyze_plan")
workflow.add_edge("analyze_plan", END) 
app_graph = workflow.compile()

# --- FastAPI Wrapper (保持不变) ---
CONFIG = AGENT_CONFIGS[AGENT_NAME]
app = FastAPI(title=f"{AGENT_NAME} A2A Server")
card = generate_agent_card(AGENT_NAME, CONFIG["port"], CONFIG["description"], CONFIG["capability"], CONFIG["params"], CONFIG["returns"])

@app.get("/.well-known/agent.json")
async def get_agent_card():
    return card

@app.post("/a2a")
async def handle_a2a_message(message: A2AMessage):
    if message.payload.get('capability') == CONFIG["capability"]:
        params = message.payload.get('params', {})
        initial_state = GraphState(
            alarm_data=params.get("alarm_data", {}),
            topology=params.get("topology", {})
        )
        final_state_dict = app_graph.invoke(initial_state)
        
        if final_state_dict.get('error'):
            return {"status": "failure", "error": final_state_dict['error']}
        
        return {"status": "success", "result": {"remediation_plan": final_state_dict['plan'].model_dump()}}
    return {"status": "failure", "error": "Invalid capability."}

if __name__ == "__main__":
    print(f"Starting {AGENT_NAME} (LangGraph + MCP) on port {CONFIG['port']}...")
    uvicorn.run(app, host="localhost", port=CONFIG["port"])
