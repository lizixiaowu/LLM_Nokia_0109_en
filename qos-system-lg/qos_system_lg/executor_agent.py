from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, AsyncGenerator, Dict, Optional

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events.event import Event
from google.genai import types as genai_types
from typing_extensions import override

from qos_system_lg.app_config import get_prompt
from qos_system_lg.llm_client import build_chat_llm, llm_label, try_parse_json_object

_DEFAULT_EXECUTOR_SYSTEM_PROMPT = (
    "You are a network automation executor (Executor). You will receive a JSON request containing capability, plan, and cli_config.\n"
    "Please simulate a real change execution process (may include checks, deployment, validation, rollback decision, etc.), and output strict JSON (no Markdown, no explanation):\n"
    "{\n"
    '  \"status\": \"Success|Failure|Rollback\",\n'
    '  \"log\": \"...multi-line text...\"\n'
    "}\n"
    "Requirements: the log must contain plan_id and briefly describe what was executed."
)


class QosConfigExecutorAgent(BaseAgent):
    """
    QoS demo “executor” Agent (real ADK Agent).

    Design goals:
    - By default, do not depend on an external LLM (ensure the demo can run offline); if OPENAI_API_KEY is set, enable a real LLM.
    - Receive “change execution requests” sent by the Orchestrator via the A2A protocol and return execution results.

    Input contract (a JSON text sent by the Orchestrator; to be compatible with LLM outputs, multiple equivalent structures are supported):
    1) Recommended (flat structure):
       {"capability":"execute_change","plan":{...},"cli_config":"..."}
    2) Compatible (with params):
       {"capability":"execute_change","params":{"plan":{...},"cli_config":"..."}}

    Output contract (returned JSON text):
    {
      "status": "Success|Failure|Rollback",
      "log": "..."
    }
    """

    @override
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        user_text = _extract_latest_user_text(ctx)

        capability, plan, cli_config = _parse_executor_request(user_text)

        # 2) Real LLM execution (optional): enabled when OPENAI_API_KEY exists; otherwise keep offline simulation
        plan_id = plan.get("plan_id") if isinstance(plan, dict) else None
        ts = datetime.now(timezone.utc).isoformat()

        result: Dict[str, Any]
        llm = build_chat_llm(temperature=0.2, streaming=False)
        if llm:
            try:
                from langchain_core.messages import HumanMessage
                from langgraph.prebuilt import create_react_agent

                system_text = get_prompt("executor_system", fallback=_DEFAULT_EXECUTOR_SYSTEM_PROMPT)
                user_payload = {
                    "ts": ts,
                    "capability": capability,
                    "plan": plan,
                    "cli_config": cli_config,
                }
                print(f"[LLM][Executor] {llm_label()} INPUT:\n{json.dumps(user_payload, ensure_ascii=False, indent=2, default=str)}", flush=True)

                agent = create_react_agent(llm, tools=[], prompt=system_text, version="v2")
                result = await agent.ainvoke(
                    {"messages": [HumanMessage(content=json.dumps(user_payload, ensure_ascii=False, indent=2))]},
                    config={"recursion_limit": 50},
                )
                messages = result.get("messages") or []
                llm_text = ""
                for m in reversed(messages):
                    if getattr(m, "content", None):
                        llm_text = m.content if isinstance(m.content, str) else str(m.content)
                        break

                print(f"[LLM][Executor] {llm_label()} OUTPUT:\n{llm_text}", flush=True)

                parsed = try_parse_json_object(llm_text)

                if isinstance(parsed, dict) and isinstance(parsed.get("log"), str):
                    status = parsed.get("status") if isinstance(parsed.get("status"), str) else "Success"
                    result = {"status": status, "log": parsed["log"]}
                else:
                    # 兜底：LLM 未返回 JSON，就把原文当成 log
                    # Fallback: if the LLM does not return JSON, treat the raw text as the log
                    result = {"status": "Success", "log": llm_text}
            except Exception as e:
                print(f"[LLM][Executor] {llm_label()} ERROR: {e}", flush=True)
                result = {
                    "status": "Failure",
                    "log": "\n".join(
                        [
                            f"[QosConfigExecutorAgent] ts={ts}",
                            f"capability={capability or 'unknown'}",
                            f"plan_id={plan_id or '<missing>'}",
                            f"error={e}",
                        ]
                    ),
                }
        else:
            # 离线模拟执行：不依赖外部 LLM，保证演示可离线运行
            # Offline simulated execution: no external LLM dependency, ensures the demo can run offline
            log_lines = [
                f"[QosConfigExecutorAgent] ts={ts}",
                f"capability={capability or 'unknown'}",
                f"plan_id={plan_id or '<missing>'}",
                "cli_config_preview=" + (cli_config[:200] + ("..." if len(cli_config) > 200 else "")),
                "result=Success (simulated)",
            ]
            result = {"status": "Success", "log": "\n".join(log_lines)}

        result_text = json.dumps(result, ensure_ascii=False)

        # 3) 以 ADK Event 形式返回（A2A 侧会把它包装成 Task/Artifact）
        # 3) Return as an ADK Event (the A2A side will wrap it into a Task/Artifact)
        yield Event(
            invocation_id=ctx.invocation_id,
            author=self.name,
            branch=ctx.branch,
            content=genai_types.Content(
                role="model",
                parts=[genai_types.Part.from_text(text=result_text)],
            ),
        )


def _extract_latest_user_text(ctx: InvocationContext) -> str:
    """
    从 InvocationContext 中尽可能取到“最后一条用户输入”的文本内容。
    Try to extract the text content of the “latest user input” from the InvocationContext.
    """

    # 优先用本次 invocation 的 user_content（如果 Runner 有填充）
    # Prefer the user_content of the current invocation (if populated by the Runner)
    if ctx.user_content and ctx.user_content.parts:
        for part in ctx.user_content.parts:
            if getattr(part, "text", None):
                return str(part.text)

    # 否则从 session events 中倒序找最后一个 user event
    # Otherwise, search backwards in session events for the latest user event
    for event in reversed(ctx.session.events or []):
        if event.author != "user":
            continue
        if not event.content or not event.content.parts:
            continue
        for part in event.content.parts:
            if getattr(part, "text", None):
                return str(part.text)

    return ""


def _parse_executor_request(user_text: str) -> tuple[Optional[str], Dict[str, Any], str]:
    """
    尽最大努力从 Orchestrator/LLM 发来的文本中解析出 capability/plan/cli_config。
    Best-effort parsing of capability/plan/cli_config from text sent by the Orchestrator/LLM.

    常见变体：
    - LLM 给 tool 传了 ```json ...``` code fence
    - 顶层直接包含 plan/cli_config（没有 params 包装）
    - plan/cli_config 在 data/params 下

    Common variants:
    - The LLM passed ```json ...``` code fences to a tool
    - plan/cli_config are present at the top level (without params wrapping)
    - plan/cli_config are under data/params
    """

    if not user_text:
        return None, {}, ""

    payload = try_parse_json_object(user_text)
    if not isinstance(payload, dict):
        return None, {}, ""

    capability: Optional[str] = None
    for key in ("capability", "action", "type"):
        v = payload.get(key)
        if isinstance(v, str) and v.strip():
            capability = v.strip()
            break

    def _coerce_plan(value: Any) -> Dict[str, Any]:
        if isinstance(value, dict):
            return value
        if isinstance(value, str):
            parsed = try_parse_json_object(value)
            if isinstance(parsed, dict):
                return parsed
        return {}

    def _coerce_cli(value: Any) -> str:
        if isinstance(value, str):
            return value
        if value is None:
            return ""
        return str(value)

    plan: Dict[str, Any] = {}
    cli_config: str = ""

    # 1) 先取 params（如果存在）
    # 1) First, read from params (if present)
    params = payload.get("params")
    if isinstance(params, dict):
        plan = _coerce_plan(params.get("plan"))
        cli_config = _coerce_cli(params.get("cli_config"))

    # 2) 再取顶层（兼容 LLM 常见输出）
    # 2) Then read from the top level (compatible with common LLM outputs)
    if not plan:
        plan = _coerce_plan(payload.get("plan"))
    if not cli_config:
        cli_config = _coerce_cli(payload.get("cli_config"))

    # 3) 最后尝试 data 包装（少量兼容）
    # 3) Finally, try the data wrapper (limited compatibility)
    data = payload.get("data")
    if isinstance(data, dict):
        if not plan:
            plan = _coerce_plan(data.get("plan"))
        if not cli_config:
            cli_config = _coerce_cli(data.get("cli_config"))

    # 兜底：如果 plan 存在但 capability 缺失（演示场景），给一个默认值便于日志解释
    # Fallback: if plan exists but capability is missing (demo scenario), assign a default for logging clarity
    if not capability and plan:
        capability = "execute_change"

    # 兜底：部分发送方只传 plan（plan 内自带 cli_config）
    # Fallback: some senders only provide plan (with embedded cli_config)
    if not cli_config and isinstance(plan, dict):
        embedded = plan.get("cli_config")
        if isinstance(embedded, str) and embedded:
            cli_config = embedded

    return capability, plan, cli_config
