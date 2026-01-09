# QoS 异常检测与自动分流修复演示系统（Neo4j + LangGraph + A2A）设计文档

版本：v0.3  
日期：2026-01-08  
范围：`qos-system/` 演示程序架构升级（以 LangGraph 为主编排，保留 1 个 A2A 场景，Neo4j 作为拓扑/流量知识库）

---

## 1. 背景与目标

这是一个“模拟网络 QoS 检测异常，并且可自动分流和修复”的演示程序。目标是把现有“多个 Agent 各自起服务占端口、通过 A2A 串联调用”的模式，升级为“LangGraph 工作流编排为主”，并保留一个符合项目要求的 A2A 使用场景；同时所有演示用拓扑/链路/流量/SLA 应落在 Neo4j 中展示与查询。

### 1.1 需要满足的功能点

1) **演示用网络拓扑**：可在 Neo4j 中呈现，模拟真实网络负载均衡节点与多路径链路容量/负载。  
2) **LangGraph 编排**：流程固定为：
   - 告警通知到第一个 Agent
   - 确认告警 Agent
   - 分析整体压力 Agent
   - 计划如何修改 Agent
   - 执行修改 Agent
   - 回归验证 Agent
3) **保留一个 A2A 场景**：项目要求必须使用 A2A（位置由本设计决定）。  
4) **Neo4j MCP 接入**：让对应步骤具备访问 Neo4j 的能力（读拓扑、读写链路负载、写回归结果等）。  
5) **Flow / SLA / QoS / 规则**：遵循你提供的定义（见第 3 章）。

---

## 2. 现状盘点（当前仓库）

目录：`qos-system/`

- 多 Agent A2A 微服务（端口 8001-8006），由 `qos-system/run_system.sh` 拉起并由 `6_orchestrator.py` 串联。
- `qos-system/agents/2_qos_remediation.py` 内部已使用 LangGraph（`StateGraph`），并尝试通过 `langchain-mcp-adapters` 加载 MCP 工具查询 Neo4j。
- `qos-system/mcp.json` 将用于接入 Neo4j MCP（Docker 方式运行 `mcp/neo4j-cypher`），并提供两个工具：
  - `read_neo4j_cypher`：Execute a read Cypher query on the neo4j database.
  - `write_neo4j_cypher`：Execute a write Cypher query on the neo4j database.
- `qos-system/neo4j_mcp_server.py`（自建 FastMCP 示例）将不再使用，后续可视为已废弃（避免硬编码口令/重复维护）。
- `qos-system/topology.json` 是旧的本地拓扑占位；设计目标是将其逐步让位给 Neo4j 作为主数据源（必要时保留为离线 fallback）。

---

## 3. 业务模型与规则定义（Flow / SLA / QoS / M/M/1）

### 3.1 Flow 定义

Flow 表示从 A 到 B 的流量，包含：

- 当前 QoS 状态（Quality of Service）
  - 速率 `rate`：5 Mbps
  - 时延 `latency`：1 ms（注意：演示中可被链路排队时延推高）
- QoS 需求（SLA）
  - 最小带宽 `sla_min_bw`：10 Mbps
  - 最大时延 `sla_max_latency`：20 ms

### 3.2 QoS 检查规则（演示用）

- 带宽：如果 `actual_rate > sla_min_bw` → OK，否则不满足  
- 时延：如果 `actual_latency <= sla_max_latency` → OK，否则不满足

> 注：你给的带宽规则是 “实际速率 > 需求速率”，这与“最小带宽”的语义相符（只要更大即满足）。如需更严格可改为 `>=`，本设计保留原文规则。

### 3.3 网络与链路模型

- 网络由链路组成，链路具有容量限制 `capacity`（Mbps）与当前负载 `load`（Mbps）。  
- 当当前路径上的**残余带宽**不足（`capacity - load < flow_rate`），需要切换到另一条容量足够的路径（分流/重路由）。  
- 链路时延依赖链路利用率（M/M/1 排队模型的演示形式）。

### 3.4 M/M/1 排队论参数（演示用）

参数定义（按需求文字）：

- 到达率（Arrival rate）`λ` = 实际流量速率（Mbps）
- 服务率（Service rate）`μ` = 链路容量（Mbps）
- 利用率 `ρ = λ / μ`

演示用时延函数（与现有代码风格一致，强调“利用率高 → 时延增加”）：

- 若 `load >= capacity`：排队时延置为一个大值（例如 1000ms）
- 否则：`queue_ms = 10 / (capacity - load)`
- 链路总时延（演示）：`link_latency_ms = base_latency_ms + queue_ms`
- 路径时延：沿路径所有链路 `Σ link_latency_ms`

> 注：严格 M/M/1 的单位与 Mbps 并不完全一致，本演示把 Mbps 当作等价“服务强度”，用于制造直观效果。

---

## 4. Neo4j 知识图谱：数据建模（拓扑、链路、Flow、SLA）

### 4.1 Label / 关系 / 属性规范

建议统一以下模型，便于 Agent 通过 Cypher 查询：

#### 设备节点

- `(:Device {id, type, role})`
  - `id`：设备唯一标识（例如 `Router-A`）
  - `type`：`Router | LoadBalancer | Switch | Server`
  - `role`：可选，用于 LB 角色（`edge | service` 等）

#### 链路关系

- `(:Device)-[:CONNECTED_TO {capacity, load, base_latency}]->(:Device)`
  - `capacity`：Mbps
  - `load`：Mbps
  - `base_latency`：ms（物理/传播时延的基线）

#### Flow 节点

- `(:Flow {id, src, dst, rate, latency, sla_min_bw, sla_max_latency, status})`
  - `src/dst` 建议存 Device.id（方便 join）
  - `status`：`OK | VIOLATED`

> 可选增强：如需更“负载均衡”形态的演示，可加入 `(:Device {type:'LoadBalancer'})-[:UPLINK {weight, max_share}]->(:Device)`，分流即调权重；或更简化地，在 `LB-EDGE-01 -> Router-*` 的 `:CONNECTED_TO` 上增加 `lb_weight` 属性（`doc/neo4j-qos-demo-seed.md` 已提供该演示块）。

### 4.2 约束与索引

- 唯一约束：
  - `Device.id` 唯一
  - `Flow.id` 唯一

### 4.3 典型查询（需要支持）

1) **全拓扑展示**：查询所有设备及链路属性（capacity/load/latency）。  
2) **可用路径查询**：从 src 到 dst 找到满足 `capacity - load >= flow_rate` 的路径。  
3) **压力与排队时延计算**：对每条链路计算 `ρ` 与 `queue_ms`，作为诊断依据。  
4) **分流后的写回**：
   - 更新拥塞链路 `load` 降低、备选链路 `load` 提升（演示“切换/分流”效果）
   - 更新 `Flow.status` 与 `Flow.latency`（回归验证结果写回）

---

## 5. 写入 Neo4j 的演示数据（可直接执行的 Cypher）

已提供一份可直接在 Neo4j Browser 执行的种子脚本（包含清理/约束/写入/验证查询）：

- `doc/neo4j-qos-demo-seed.md`

如需生成变体数据（例如扩展更多节点/多条 Flow/更复杂链路），可再使用下方“提示词”让 LLM 生成 Cypher。

### 5.1（可选）用于生成变体 Cypher 的提示词

将以下提示词复制给任意 LLM，让其输出一段可直接在 Neo4j Browser 执行的 Cypher 脚本（只输出 Cypher，不要解释）：

```text
你是资深网络工程师 + Neo4j Cypher 专家。请输出【一段可直接在 Neo4j Browser 执行的完整 Cypher 脚本】（不要解释，不要 Markdown），用于创建一个 QoS 演示拓扑与流量数据，要求：

1) 先清理旧的演示数据（只删本次 label/关系，不要全库 DETACH DELETE *）。
2) 创建唯一约束：
- Device.id 唯一
- Flow.id 唯一
3) 创建设备节点(:Device)至少包含：
- LB-EDGE-01 (type=LoadBalancer, role=edge)
- Router-A (type=Router)
- Router-C (type=Router)
- Router-B (type=Router)
- LB-APP-01 (type=LoadBalancer, role=service)
4) 创建链路关系(:CONNECTED_TO)（双向各一条），属性字段固定用：
- capacity (单位 Mbps)
- load (单位 Mbps)
- base_latency (单位 ms)
并构造“主路径拥塞 + 备路径充足”的场景：
- Router-A <-> Router-B: capacity=10, load=9.6, base_latency=1  （拥塞瓶颈）
- Router-C <-> Router-B: capacity=50, load=10, base_latency=3  （可用备选）
- LB-EDGE-01 <-> Router-A: capacity=100, load=20, base_latency=1
- LB-EDGE-01 <-> Router-C: capacity=100, load=5, base_latency=1
- Router-B <-> LB-APP-01: capacity=100, load=15, base_latency=1
5) 创建一个流(:Flow)：
- id="FLOW-001"
- src="LB-EDGE-01", dst="LB-APP-01"
- 当前 QoS：rate=5, latency=30
- SLA：sla_min_bw=10, sla_max_latency=20
并把 status 置为 "VIOLATED"
6) 附带 3 条可验证的查询（仍然只输出 Cypher）：
A. 查询所有设备与链路属性
B. 查询从 LB-EDGE-01 到 LB-APP-01 的可用路径（要求所有关系满足 r.capacity - r.load >= 5）
C. 查询每条链路的利用率 rho=load/capacity，并用 M/M/1 形式给出一个演示用排队时延：queue_ms = CASE WHEN load>=capacity THEN 1000 ELSE (10.0/(capacity-load)) END
输出脚本中请尽量用 UNWIND+MERGE 批量写入，避免重复 CREATE。
```

---

## 6. 新架构设计：LangGraph 编排为主 + 保留 1 个 A2A 场景

### 6.1 总体结构

将“多端口 A2A 串联调用”收敛为：

- **LangGraph Orchestrator（主编排）**：一个进程内完成全部步骤（可提供一个 HTTP/A2A 入口用于触发演示）。
- **A2A Executor（保留的 A2A 场景）**：仅保留“执行修改/下发配置”的 A2A 微服务，LangGraph 在执行节点通过 A2A 调用它。
- **Neo4j（拓扑/负载/流量/SLA 的权威数据源）**：通过 MCP 工具访问（读 + 必要写回）。

> 为什么把 A2A 放在“执行修改”环节：该环节最贴近真实系统里的“跨系统/跨域下发”，保留 A2A 能更符合“远端执行器”的语义，也能最小化端口数量（只保留 1 个执行器端口）。

### 6.2 工作流节点（严格顺序）

LangGraph 节点按顺序执行，映射你的流程文字：

1) `AlarmIngest`（告警通知/接入）
2) `ConfirmAlarm`（确认告警：QoS 与 SLA 比对）
3) `AnalyzePressure`（分析整体压力：瓶颈链路、利用率、排队时延、候选路径）
4) `PlanChange`（计划如何修改：选择分流/切换路径、生成 RemediationPlan）
5) `ExecuteChange`（执行修改：通过 A2A 调用执行器下发配置/模拟）
6) `RegressionVerify`（回归验证：重新计算 QoS，写回 Flow 状态）

必要时可加条件分支：

- 若 `ConfirmAlarm` 判断 SLA 已满足 → 直接 `END`（无需修复）
- 若 `AnalyzePressure` 找不到满足残余带宽的替代路径 → `PlanChange` 生成“无法修复”的计划并 `END`

### 6.3 工作流 State（建议）

建议用 Pydantic 定义统一状态（示意字段）：

- `alarm`：告警对象（含 source/destination/metric/value/threshold）
- `flow`：Flow 当前值 + SLA
- `topology_snapshot`：本次分析使用的拓扑子图（可选）
- `analysis`：瓶颈、候选路径、路径评分、解释
- `plan`：RemediationPlan（设备、动作、目标接口/下一跳/分流比例）
- `cli_config`：生成的 CLI 文本
- `execution`：执行结果（Success/Failure/Rollback + log）
- `verification`：验证结果（OK/VIOLATED，指标与原因）
- `neo4j_audit`：本次执行使用/写回的 Cypher 列表（便于演示与排错）
- `error`：异常信息（如有）

---

## 7. Neo4j MCP 接入方案（工具化访问）

### 7.1 目标

让 LangGraph 节点以“工具调用”的方式访问 Neo4j：

- `ConfirmAlarm`：读 Flow + SLA（或读链路计算 QoS）
- `AnalyzePressure`：读链路容量/负载、算利用率与路径可行性
- `PlanChange`：读可用路径结果、必要时写入“计划方案”（可选）
- `RegressionVerify`：写回 Flow 的 `status/latency`，以及链路 `load` 的演示变化（如采用写回）

### 7.2 MCP 工具清单（以 `mcp.json` 为准）

本项目后续统一使用 Neo4j MCP，并显式区分读写工具：

- `read_neo4j_cypher`
  - 用途：只读查询（拓扑、链路负载、Flow/SLA、候选路径等）
  - 典型场景：`ConfirmAlarm` / `AnalyzePressure` / `PlanChange`（查询部分）/ `RegressionVerify`（验证读）
- `write_neo4j_cypher`
  - 用途：写入/更新（更新链路 load、写回 Flow 状态、记录修复结果等）
  - 典型场景：`ExecuteChange`（如需要写回“执行后负载调整”）/ `RegressionVerify`（写回验证结果）

> 工具入参的字段名（例如 `cypher`/`query`/`cypher_query`）以 MCP tool schema 为准；实现阶段会在启动时打印工具的参数 schema 并做一层轻量封装，避免写死参数名导致调用失败。

### 7.3 推荐实现方式（按 `langchain-mcp-adapters` 文档）

- 用 `MultiServerMCPClient`（支持 stdio / http）在应用启动阶段加载工具集合 `tools = await client.get_tools()`。
- 从 `tools` 中分别取出 `read_neo4j_cypher`/`write_neo4j_cypher`，注入到节点闭包或 state 中使用（读写分离）。

> 注意点：当前 `qos-system/agents/2_qos_remediation.py` 里用 `load_mcp_tools` 的同步包装在 uvicorn 事件循环场景下可能拿不到 tool（返回 `None`）；实现阶段统一改为 FastAPI startup 的 async 初始化，确保工具可用，否则直接 fail fast。

### 7.4 配置一致性注意事项

- `qos-system/mcp.json` 里的 server name 目前是 `neo4j-cypher`；而 `.env` 中 `MCP_SERVER_NAME="neo4j"` 只是示例值。实现阶段需要统一：
  - 要么把 `.env` 的 `MCP_SERVER_NAME` 改为 `neo4j-cypher`
  - 要么在代码里自动回退到配置文件第一个 server（并打印可用 server/tool 列表）
- 若通过环境变量指定工具名，建议拆分为：
  - `MCP_READ_TOOL_NAME=read_neo4j_cypher`
  - `MCP_WRITE_TOOL_NAME=write_neo4j_cypher`
  并在启动时校验两者都存在（否则提示可用工具列表并退出）。
- `qos-system/mcp.json` 里存在 `NEO4J_READ_ONLY`：若设置为 `true`，则写工具可能不可用或写入失败；演示“修复写回”需要 `false`。

### 7.5 节点与工具映射（建议）

- `ConfirmAlarm` → `read_neo4j_cypher`
  - 读取 `Flow(FLOW-001)` 的 `rate/latency/sla_*` 或读取路径链路并计算推导时延，输出 `OK/VIOLATED`
- `AnalyzePressure` → `read_neo4j_cypher`
  - 读取候选路径上的链路 `(capacity, load, base_latency)`，计算 `rho/queue_ms/path_score`，定位瓶颈
- `PlanChange` → `read_neo4j_cypher`（必要时 + `write_neo4j_cypher`）
  - 读：找满足 `capacity-load>=flow_rate` 的替代路径
  - 写（可选）：把“候选路径/方案”写入 `(:RemediationPlan)` 或 `(:Event)`，用于 Neo4j 展示追溯
- `ExecuteChange` → A2A 调用执行器（可选再用 `write_neo4j_cypher`）
  - 写（可选）：执行成功后更新链路 `load`（主路径减载、备路径增载），模拟分流生效
- `RegressionVerify` → `read_neo4j_cypher` + `write_neo4j_cypher`
  - 读：重新计算 QoS 指标并判定 SLA
  - 写：更新 `Flow.status/latency`，并记录本次回归结果

### 7.6 写入安全与可控性（演示也建议遵守）

- 默认原则：**LLM 只负责生成“候选查询”与解释**，写入类 Cypher 尽量使用“模板化/白名单字段”的方式构造，避免误写。
- 将 `write_neo4j_cypher` 限制在固定节点（`ExecuteChange`/`RegressionVerify`），其余节点一律只用 `read_neo4j_cypher`。

---

## 8. A2A 保留场景：执行修改（ExecuteChange）

### 8.1 A2A 的职责边界

保留 1 个 A2A 服务（执行器），职责：

- 接收 `cli_config` 或 “抽象动作”并模拟下发
- 返回执行状态 `ExecutionStatus(status, log)`
- （可选）执行成功后写回 Neo4j：更新链路负载/Flow 路由结果

LangGraph 的 `ExecuteChange` 节点职责：

- 将 `plan/cli_config` 打包成 A2A payload
- 调用执行器 A2A endpoint
- 将执行结果写入 state，并决定是否进入回归验证或回滚分支

### 8.2 A2A 消息结构（沿用现有模型）

继续沿用 `qos-system/models/a2a_models.py` 中的：

- `AgentCard`
- `A2AMessage`
- `ExecutionStatus`

---

## 9. 计划中的代码改动点（不在本次文档内直接实现）

实现阶段将按以下方向修改（保持改动可控，尽量复用现有代码）：

1) 用 LangGraph 重写/替换 `qos-system/agents/6_orchestrator.py`：
   - 不再 discover 5 个 agent
   - 内部用 `StateGraph` 严格串联 6 个节点
2) 抽离现有 agent 的业务逻辑为可复用函数：
   - `1_qos_monitor.py` 的仿真/告警产出逻辑 → `AlarmIngest/ConfirmAlarm` 节点
   - `2_qos_remediation.py` 的 Neo4j 路径检索与计划生成逻辑 → `AnalyzePressure/PlanChange` 节点
   - `3/4` 的 LLM 生成与校验逻辑 → `PlanChange` 内部子步骤（可拆节点）
3) 仅保留 `qos-system/agents/5_config_executor.py` 作为 A2A 执行器（必要时增强为“写回 Neo4j 的 device-ops”）。
4) MCP 工具加载方式统一到 Orchestrator 启动阶段（async init），并显式加载/注入：
   - `read_neo4j_cypher`（分析/查询）
   - `write_neo4j_cypher`（执行后写回/回归写回）
   同时清理/移除 `neo4j_mcp_server.py` 相关路径，统一以 `mcp.json` 为单一接入点。
5) 更新 `qos-system/run_system.sh`：
   - 只启动 2 个进程（Orchestrator + A2A Executor）
   - 触发一次演示并输出最终报告

---

## 10. 演示验证清单（手工）

1) 用第 5 章提示词生成并执行 Cypher，确保 Neo4j 中出现：
   - 设备节点、链路关系、Flow 节点
2) 查询确认拥塞链路 `Router-A <-> Router-B` 的 `capacity=10 load=9.6`
3) 启动 Orchestrator + A2A Executor
4) 触发一次流程，检查：
   - `ConfirmAlarm` 判断 `latency` 或推导时延违反 SLA（>20ms）
   - `AnalyzePressure` 找到备选路径（经 `Router-C`）
   - `ExecuteChange` 通过 A2A 返回 Success
   - `RegressionVerify` 将 Flow 状态更新为 OK（或写入新的 latency）
