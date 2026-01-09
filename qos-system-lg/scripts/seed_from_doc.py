#!/usr/bin/env python
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

_PROJECT_ROOT = Path(__file__).resolve().parents[1]  # qos-system-lg/
sys.path.insert(0, str(_PROJECT_ROOT))

from qos_system_lg.app_config import get_str
from qos_system_lg.mcp_client import load_tools_from_mcp_json


def _extract_seed_cypher(doc_text: str) -> str:
    """
    Extract the “base seed” section (devices/links) from
    `doc/neo4j-qos-demo-seed.md`, skipping verification queries
    and optional traffic-splitting demos.

    从 `doc/neo4j-qos-demo-seed.md` 中提取“基础种子”部分（设备/链路），
    跳过验证查询与可选分流演示。

    Note: Flow/QoS/SLA values are provided by config.ini [demo_flow]
    and are no longer read from the Markdown file.
    注意：Flow/QoS/SLA 数值由 config.ini [demo_flow] 提供，
    不再从 Markdown 读取。
    """

    lines: list[str] = []
    for raw in doc_text.splitlines():
        if "Verification Queries" in raw:
            break
        lines.append(raw)

    # Remove // comment lines (Neo4j Browser allows comments,
    # but MCP compatibility is not guaranteed).
    # 去掉 // 注释行（Neo4j Browser 允许注释，但 MCP 侧不一定保证兼容）
    cleaned: list[str] = []
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if s.startswith("//"):
            continue
        cleaned.append(line)

    return "\n".join(cleaned).strip()


def _split_statements(cypher_script: str) -> list[str]:
    """
    Split multiple statements by semicolon.

    以分号切分多条语句。

    Note: All statements in this demo script end with `;`
    and do not contain semicolons inside strings.
    说明：本演示脚本的语句均以 `;` 结尾，且不包含字符串内分号。
    """

    parts = [p.strip() for p in cypher_script.split(";")]
    return [p for p in parts if p]


def _get_demo_flow_config() -> dict[str, object]:
    """
    Read Flow/QoS/SLA configuration from [demo_flow]
    in qos-system-lg/config.ini.

    从 qos-system-lg/config.ini 的 [demo_flow]
    读取 Flow/QoS/SLA 配置。

    Purpose:
    - Avoid hard-coding SLA thresholds in Markdown documents
      (documents should not be the source of configuration).
    - Ensure Neo4j data is consistent after each seed run,
      avoiding seemingly random alarms caused by missing or stale data.

    目的：
    - 避免把 SLA 阈值写死在 Markdown 文档里（文档不应成为配置源）。
    - 保证每次 seed 后 Neo4j 数据一致，
      避免 LLM 因“查不到/查到旧数据”而产出看起来随机的告警内容。
    """

    def _f(key: str, fallback: float) -> float:
        raw = get_str("demo_flow", key, fallback=str(fallback))
        try:
            return float(raw)
        except Exception:
            return float(fallback)

    return {
        "scenario": get_str("demo_flow", "scenario", fallback="QOS_DEMO") or "QOS_DEMO",
        "flow_id": get_str("demo_flow", "flow_id", fallback="FLOW-001") or "FLOW-001",
        "src": get_str("demo_flow", "src", fallback="LB-EDGE-01") or "LB-EDGE-01",
        "dst": get_str("demo_flow", "dst", fallback="LB-APP-01") or "LB-APP-01",
        "rate": _f("rate", 5.0),
        "latency": _f("latency", 30.0),
        "sla_min_bw": _f("sla_min_bw", 10.0),
        "sla_max_latency": _f("sla_max_latency", 20.0),
        "status": get_str("demo_flow", "status", fallback="VIOLATED") or "VIOLATED",
    }


def _flow_seed_statement() -> tuple[str, dict[str, object]]:
    cfg = _get_demo_flow_config()

    # Backward compatibility: old seeds used Flow{id:"FLOW-001"}.
    # Here we MERGE on id and also write flow_id so that
    # Orchestrator/LLM queries using flow_id can match.
    #
    # 兼容历史数据：旧种子用的是 Flow{id:"FLOW-001"}；
    # 这里用 id 做 MERGE，并同时写入 flow_id，
    # 保证 Orchestrator/LLM 用 flow_id 查询时能命中。
    query = (
        "MERGE (f:Flow {scenario: $scenario, id: $flow_id})\n"
        "SET f.flow_id = $flow_id,\n"
        "    f.src = $src,\n"
        "    f.dst = $dst,\n"
        "    f.rate = $rate,\n"
        "    f.latency = $latency,\n"
        "    f.sla_min_bw = $sla_min_bw,\n"
        "    f.sla_max_latency = $sla_max_latency,\n"
        "    f.status = $status"
    )
    return query, cfg


async def _run_seed(*, config_path: str, server_name: str | None, write_tool_name: str, doc_path: Path) -> None:
    mcp_verbose = str(os.getenv("MCP_VERBOSE") or "").strip().lower() in {"1", "true", "yes", "y"}
    tool_map = await load_tools_from_mcp_json(config_path=config_path, server_name=server_name, verbose=mcp_verbose)
    if write_tool_name not in tool_map:
        raise ValueError(f"Write tool not found: {write_tool_name}, available: {list(tool_map.keys())}")

    write_tool = tool_map[write_tool_name]

    doc_text = doc_path.read_text(encoding="utf-8")
    seed_script = _extract_seed_cypher(doc_text)
    statements = _split_statements(seed_script)

    print(f"[seed] doc={doc_path}")
    print(f"[seed] statements={len(statements)}")

    for idx, stmt in enumerate(statements, start=1):
        print(f"[seed] ({idx}/{len(statements)}) running...")
        # neo4j-cypher MCP tool arguments: query + params
        # neo4j-cypher MCP 工具入参：query + params
        await write_tool.ainvoke({"query": stmt, "params": {}})

    flow_query, flow_params = _flow_seed_statement()
    print("[seed] (flow) running...")
    await write_tool.ainvoke({"query": flow_query, "params": flow_params})

    print("[seed] done")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Write QoS Demo seed data to Neo4j via MCP (base segments 1–5)"
        # 通过 Neo4j MCP 写入 QoS Demo 种子数据（基础 1~5 段）
    )
    parser.add_argument(
        "--mcp-config",
        default=None,
        help=(
            "Path to MCP config file (default: read MCP_CONFIG_PATH env; "
            "otherwise use qos-system-lg/mcp.json)"
            # MCP 配置文件路径（默认读取环境变量 MCP_CONFIG_PATH；否则用 qos-system-lg/mcp.json）
        ),
    )
    parser.add_argument(
        "--server-name",
        default=None,
        help="MCP server name (default: first one in config)"
        # MCP server name（默认取配置中的第一个）
    )
    parser.add_argument(
        "--write-tool",
        default=None,
        help="Write tool name (default: MCP_WRITE_TOOL_NAME or write_neo4j_cypher)"
        # 写工具名（默认 MCP_WRITE_TOOL_NAME 或 write_neo4j_cypher）
    )
    parser.add_argument(
        "--doc",
        default=None,
        help="Seed script document path (default: ../doc/neo4j-qos-demo-seed.md)"
        # 种子脚本文档路径（默认 ../doc/neo4j-qos-demo-seed.md）
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[2]
    # First load `qos-system-lg/.env`, then load `.env` from CWD (backward compatibility).
    # 优先加载 `qos-system-lg/.env`，再加载 CWD 的 `.env`（兼容旧用法）。
    load_dotenv(dotenv_path=repo_root / "qos-system-lg" / ".env")
    load_dotenv()
    default_cfg = (repo_root / "qos-system-lg" / "mcp.json").resolve()

    cfg_raw = args.mcp_config or os.getenv("MCP_CONFIG_PATH")
    if cfg_raw:
        cfg_path = Path(cfg_raw).expanduser()
        if not cfg_path.is_absolute():
            # `.env` is usually placed under qos-system-lg/;
            # relative paths are also resolved against that directory
            # to avoid being affected by the CWD.
            #
            # `.env` 通常放在 qos-system-lg/ 下；
            # 相对路径也按该目录解析，避免受 CWD 影响。
            cfg_path = Path(repo_root / "qos-system-lg" / cfg_raw).expanduser()
        config_path = cfg_path.resolve()
    else:
        config_path = default_cfg

    if not config_path.exists():
        config_path = default_cfg

    doc_path = Path(args.doc) if args.doc else (repo_root / "doc" / "neo4j-qos-demo-seed.md")
    doc_path = doc_path.resolve()
    if not doc_path.exists():
        raise FileNotFoundError(f"Seed document not found: {doc_path}")

    write_tool = args.write_tool or (os.getenv("MCP_WRITE_TOOL_NAME") or "write_neo4j_cypher")
    server_name = args.server_name or os.getenv("MCP_SERVER_NAME")

    asyncio.run(
        _run_seed(
            config_path=str(config_path),
            server_name=server_name,
            write_tool_name=write_tool,
            doc_path=doc_path,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
