// ============================================================
// QoS Demo Topology + Flow Seed Data (Scenario: QOS_DEMO)
// Paste and run the blocks in Neo4j Browser.
// ============================================================

// ------------------------------------------------------------
// 1) Cleanup old demo data (only this scenario)
// ------------------------------------------------------------
MATCH (f:Flow {scenario: "QOS_DEMO"})
DETACH DELETE f;

MATCH (d:Device {scenario: "QOS_DEMO"})
DETACH DELETE d;

// ------------------------------------------------------------
// 2) Constraints (run once; safe to re-run)
// ------------------------------------------------------------
CREATE CONSTRAINT device_id_unique IF NOT EXISTS
FOR (d:Device)
REQUIRE d.id IS UNIQUE;

CREATE CONSTRAINT flow_id_unique IF NOT EXISTS
FOR (f:Flow)
REQUIRE f.id IS UNIQUE;

// ------------------------------------------------------------
// 3) Devices
// ------------------------------------------------------------
UNWIND [
  {id: "LB-EDGE-01", type: "LoadBalancer", role: "edge"},
  {id: "Router-A",   type: "Router",       role: null},
  {id: "Router-C",   type: "Router",       role: null},
  {id: "Router-B",   type: "Router",       role: null},
  {id: "LB-APP-01",  type: "LoadBalancer", role: "service"}
] AS row
MERGE (d:Device {id: row.id})
SET d.type = row.type,
    d.role = row.role,
    d.scenario = "QOS_DEMO";

// ------------------------------------------------------------
// 4) Links (CONNECTED_TO) - bidirectional
//    Properties:
//      capacity (Mbps), load (Mbps), base_latency (ms)
// ------------------------------------------------------------
UNWIND [
  {a: "Router-A",    b: "Router-B",    capacity: 10.0,  load: 9.6,  base_latency: 1.0},
  {a: "Router-C",    b: "Router-B",    capacity: 50.0,  load: 10.0, base_latency: 3.0},
  {a: "LB-EDGE-01",  b: "Router-A",    capacity: 100.0, load: 20.0, base_latency: 1.0},
  {a: "LB-EDGE-01",  b: "Router-C",    capacity: 100.0, load: 5.0,  base_latency: 1.0},
  {a: "Router-B",    b: "LB-APP-01",   capacity: 100.0, load: 15.0, base_latency: 1.0}
] AS link
MATCH (n1:Device {id: link.a, scenario: "QOS_DEMO"})
MATCH (n2:Device {id: link.b, scenario: "QOS_DEMO"})
MERGE (n1)-[r1:CONNECTED_TO]->(n2)
SET r1.capacity = link.capacity,
    r1.load = link.load,
    r1.base_latency = link.base_latency,
    r1.scenario = "QOS_DEMO"
MERGE (n2)-[r2:CONNECTED_TO]->(n1)
SET r2.capacity = link.capacity,
    r2.load = link.load,
    r2.base_latency = link.base_latency,
    r2.scenario = "QOS_DEMO";

// ------------------------------------------------------------
// 5) Flow (QoS + SLA)
// ------------------------------------------------------------
// NOTE:
// - Flow 的 QoS/SLA 数值不再写死在本文档里，避免“文档=配置”导致的维护混乱。
// - 请在 `qos-system-lg/config.ini` 的 `[demo_flow]` 中修改：
//     rate / latency / sla_min_bw / sla_max_latency 等
// - 然后运行 `qos-system-lg/scripts/seed_from_doc.py` 写入 Neo4j（脚本会自动补全 Flow 数据）。

// ============================================================
// Verification Queries (A / B / C)
// ============================================================

// ------------------------------------------------------------
// A) Query all devices and link attributes
// ------------------------------------------------------------
MATCH (a:Device {scenario: "QOS_DEMO"})-[r:CONNECTED_TO {scenario: "QOS_DEMO"}]->(b:Device {scenario: "QOS_DEMO"})
RETURN
  a.id AS `from`,
  b.id AS `to`,
  r.capacity AS capacity_mbps,
  r.load AS load_mbps,
  r.base_latency AS base_latency_ms
ORDER BY `from`, `to`;

// ------------------------------------------------------------
// B) Find available paths from LB-EDGE-01 to LB-APP-01
//    Condition: ALL links have (capacity - load) >= 5 Mbps
// ------------------------------------------------------------
MATCH p = (src:Device {id: "LB-EDGE-01", scenario: "QOS_DEMO"})-[:CONNECTED_TO*1..6]->(dst:Device {id: "LB-APP-01", scenario: "QOS_DEMO"})
WHERE
  all(r IN relationships(p) WHERE (r.capacity - r.load) >= 5.0)
  AND all(n IN nodes(p) WHERE single(m IN nodes(p) WHERE m = n))
RETURN p
ORDER BY length(p)
LIMIT 10;

// ------------------------------------------------------------
// C) Utilization + M/M/1-style queue latency per link
//    rho      = load / capacity
//    queue_ms = CASE WHEN load>=capacity THEN 1000 ELSE (10.0/(capacity-load)) END
// ------------------------------------------------------------
MATCH (a:Device {scenario: "QOS_DEMO"})-[r:CONNECTED_TO {scenario: "QOS_DEMO"}]->(b:Device {scenario: "QOS_DEMO"})
WITH
  a, b, r,
  (r.load / r.capacity) AS rho,
  CASE
    WHEN r.load >= r.capacity THEN 1000.0
    ELSE (10.0 / (r.capacity - r.load))
  END AS queue_ms
RETURN
  a.id AS `from`,
  b.id AS `to`,
  round(rho * 1000.0) / 1000.0 AS rho,
  queue_ms,
  (r.base_latency + queue_ms) AS est_link_latency_ms
ORDER BY rho DESC, `from`, `to`;

// ============================================================
// OPTIONAL DEMO: LB 分流演示（A 压力大，B/C 压力小；通过“调权”把流量挪给 B/C）
//
// 说明：
// - 这里把 “LB-EDGE-01 -> Router-{A,B,C} -> LB-APP-01” 作为三条并行分流支路
// - `lb_weight` 表示 LB 到各支路的分流权重（越大分到的流量越多）
// - 用一个演示用的 `traffic_mbps=12.0`（可理解为期望/需求流量），按权重把 load 分摊到各支路
//
// 用法：
// 1) 先运行 6) 生成支路链路
// 2) 运行 7-PRE) 进入“故障态”（A 热点）
// 3) 运行 D) 查看各支路的压力/时延
// 4) 运行 7-POST) 进入“修复态”（把流量挪到 B/C）
// 5) 再运行 D) 对比即可
// ============================================================

// ------------------------------------------------------------
// 6) Add sharding links (make 3 parallel branches possible)
// ------------------------------------------------------------
UNWIND [
  // Add missing LB->Router-B uplink
  {a: "LB-EDGE-01", b: "Router-B",   capacity: 100.0, load: 0.0, base_latency: 1.0},
  // Add missing Router-A/Router-C to service side
  {a: "Router-A",   b: "LB-APP-01",  capacity: 10.0,  load: 0.0, base_latency: 1.0},
  {a: "Router-C",   b: "LB-APP-01",  capacity: 50.0,  load: 0.0, base_latency: 2.0}
] AS link
MATCH (n1:Device {id: link.a, scenario: "QOS_DEMO"})
MATCH (n2:Device {id: link.b, scenario: "QOS_DEMO"})
MERGE (n1)-[r1:CONNECTED_TO]->(n2)
SET r1.capacity = link.capacity,
    r1.load = link.load,
    r1.base_latency = link.base_latency,
    r1.scenario = "QOS_DEMO"
MERGE (n2)-[r2:CONNECTED_TO]->(n1)
SET r2.capacity = link.capacity,
    r2.load = link.load,
    r2.base_latency = link.base_latency,
    r2.scenario = "QOS_DEMO";

// ------------------------------------------------------------
// 7-PRE) Pre-fix (A hot): weights 80/10/10, distribute traffic=12 Mbps
//        Keep Flow as VIOLATED (rate=5, latency=30) to simulate "当前观测很差"
// ------------------------------------------------------------
MATCH (lb:Device {id: "LB-EDGE-01", scenario: "QOS_DEMO"})
MATCH (lb)-[ua:CONNECTED_TO {scenario: "QOS_DEMO"}]->(:Device {id: "Router-A", scenario: "QOS_DEMO"})
MATCH (lb)-[ub:CONNECTED_TO {scenario: "QOS_DEMO"}]->(:Device {id: "Router-B", scenario: "QOS_DEMO"})
MATCH (lb)-[uc:CONNECTED_TO {scenario: "QOS_DEMO"}]->(:Device {id: "Router-C", scenario: "QOS_DEMO"})
SET ua.lb_weight = 80.0,
    ub.lb_weight = 10.0,
    uc.lb_weight = 10.0;

WITH 12.0 AS traffic_mbps
MATCH (lb:Device {id: "LB-EDGE-01", scenario: "QOS_DEMO"})
MATCH (lb)-[u:CONNECTED_TO {scenario: "QOS_DEMO"}]->(r:Device {scenario: "QOS_DEMO"})
WHERE r.id IN ["Router-A","Router-B","Router-C"]
WITH lb, traffic_mbps, collect(u) AS uplinks
WITH lb, traffic_mbps, uplinks, reduce(s=0.0, x IN uplinks | s + toFloat(coalesce(x.lb_weight, 0.0))) AS w_sum
UNWIND uplinks AS u
WITH lb, u, endNode(u) AS r, traffic_mbps, w_sum, toFloat(coalesce(u.lb_weight, 0.0)) AS w
WITH lb, u, r, CASE WHEN w_sum = 0 THEN 0.0 ELSE (traffic_mbps * w / w_sum) END AS share
SET u.load = share
WITH lb, r, share
MATCH (r)-[back:CONNECTED_TO {scenario: "QOS_DEMO"}]->(lb)
SET back.load = share
WITH r, share
MATCH (r)-[e:CONNECTED_TO {scenario: "QOS_DEMO"}]->(app:Device {id: "LB-APP-01", scenario: "QOS_DEMO"})
SET e.load = share
WITH r, share, app
MATCH (app)-[e2:CONNECTED_TO {scenario: "QOS_DEMO"}]->(r)
SET e2.load = share
RETURN r.id AS branch, share AS assigned_mbps
ORDER BY assigned_mbps DESC;

MATCH (f:Flow {id: "FLOW-001", scenario: "QOS_DEMO"})
SET f.rate = 5.0,
    f.latency = 30.0,
    f.status = "VIOLATED";

// ------------------------------------------------------------
// 7-POST) Post-fix (shift to B/C): weights 20/40/40, distribute traffic=12 Mbps
//         Update Flow to OK (rate=12, latency=12) to simulate "修复后观测改善"
// ------------------------------------------------------------
MATCH (lb:Device {id: "LB-EDGE-01", scenario: "QOS_DEMO"})
MATCH (lb)-[ua:CONNECTED_TO {scenario: "QOS_DEMO"}]->(:Device {id: "Router-A", scenario: "QOS_DEMO"})
MATCH (lb)-[ub:CONNECTED_TO {scenario: "QOS_DEMO"}]->(:Device {id: "Router-B", scenario: "QOS_DEMO"})
MATCH (lb)-[uc:CONNECTED_TO {scenario: "QOS_DEMO"}]->(:Device {id: "Router-C", scenario: "QOS_DEMO"})
SET ua.lb_weight = 20.0,
    ub.lb_weight = 40.0,
    uc.lb_weight = 40.0;

WITH 12.0 AS traffic_mbps
MATCH (lb:Device {id: "LB-EDGE-01", scenario: "QOS_DEMO"})
MATCH (lb)-[u:CONNECTED_TO {scenario: "QOS_DEMO"}]->(r:Device {scenario: "QOS_DEMO"})
WHERE r.id IN ["Router-A","Router-B","Router-C"]
WITH lb, traffic_mbps, collect(u) AS uplinks
WITH lb, traffic_mbps, uplinks, reduce(s=0.0, x IN uplinks | s + toFloat(coalesce(x.lb_weight, 0.0))) AS w_sum
UNWIND uplinks AS u
WITH lb, u, endNode(u) AS r, traffic_mbps, w_sum, toFloat(coalesce(u.lb_weight, 0.0)) AS w
WITH lb, u, r, CASE WHEN w_sum = 0 THEN 0.0 ELSE (traffic_mbps * w / w_sum) END AS share
SET u.load = share
WITH lb, r, share
MATCH (r)-[back:CONNECTED_TO {scenario: "QOS_DEMO"}]->(lb)
SET back.load = share
WITH r, share
MATCH (r)-[e:CONNECTED_TO {scenario: "QOS_DEMO"}]->(app:Device {id: "LB-APP-01", scenario: "QOS_DEMO"})
SET e.load = share
WITH r, share, app
MATCH (app)-[e2:CONNECTED_TO {scenario: "QOS_DEMO"}]->(r)
SET e2.load = share;

MATCH (f:Flow {id: "FLOW-001", scenario: "QOS_DEMO"})
SET f.rate = 12.0,
    f.latency = 12.0,
    f.status = "OK";

// ------------------------------------------------------------
// D) Branch pressure/latency view (run after PRE or POST)
//    Path = LB-EDGE-01 -> Router-X -> LB-APP-01
// ------------------------------------------------------------
MATCH (lb:Device {id: "LB-EDGE-01", scenario: "QOS_DEMO"})-[u:CONNECTED_TO {scenario: "QOS_DEMO"}]->(r:Device {scenario: "QOS_DEMO"})
WHERE r.id IN ["Router-A","Router-B","Router-C"]
MATCH (r)-[e:CONNECTED_TO {scenario: "QOS_DEMO"}]->(app:Device {id: "LB-APP-01", scenario: "QOS_DEMO"})
WITH
  r, u, e,
  (u.load / u.capacity) AS u_rho,
  (e.load / e.capacity) AS e_rho,
  CASE WHEN u.load >= u.capacity THEN 1000.0 ELSE (10.0 / (u.capacity - u.load)) END AS u_queue_ms,
  CASE WHEN e.load >= e.capacity THEN 1000.0 ELSE (10.0 / (e.capacity - e.load)) END AS e_queue_ms
RETURN
  r.id AS branch,
  u.lb_weight AS lb_weight,
  u.load AS assigned_mbps,
  round(u_rho * 1000.0) / 1000.0 AS uplink_rho,
  round(e_rho * 1000.0) / 1000.0 AS egress_rho,
  (u.base_latency + u_queue_ms + e.base_latency + e_queue_ms) AS est_path_latency_ms
ORDER BY est_path_latency_ms DESC, assigned_mbps DESC;
