#!/bin/bash
# 启动所有智能体
# 确保已安装依赖：pip install -r requirements.txt
# 确保 OPENAI_API_KEY 已设置 (可选：OPENAI_MODEL / OPENAI_BASE_URL)
# 运行前请确保当前目录是 qos-system/ 

# 清理占用端口的旧进程（避免 8006 已被旧 Orchestrator 占用导致启动失败/触发到旧服务）
kill_port() {
    local port=$1
    local pids
    pids=$(lsof -ti tcp:$port 2>/dev/null || true)
    if [ -n "$pids" ]; then
        echo "Port $port is in use by PID(s): $pids. Killing..."
        kill $pids 2>/dev/null || true
        sleep 1
        pids=$(lsof -ti tcp:$port 2>/dev/null || true)
        if [ -n "$pids" ]; then
            echo "Port $port still in use. Force killing PID(s): $pids"
            kill -9 $pids 2>/dev/null || true
        fi
    fi
}

# 在启动前清理 8001-8006
for p in 8001 8002 8003 8004 8005 8006; do
    kill_port $p
done

# 函数：启动一个 Agent (使用 -m 选项，解决导入问题)
start_agent() {
    local agent_module=$1 # 格式：agents.1_qos_monitor
    local port=$2
    
    echo "Starting $agent_module on port $port..."
    # 使用 venv 的 python -m 启动模块
    ./venv/bin/python -m $agent_module &
    echo $! > ${agent_module}.pid
}

# 清理旧的 PID 文件
rm -f *.pid

# 启动 5 个 ADK 智能体 和 1 个 LangGraph 智能体
start_agent agents.1_qos_monitor 8001
start_agent agents.2_qos_remediation 8002
start_agent agents.3_config_generator 8003
start_agent agents.4_config_validator 8004
start_agent agents.5_config_executor 8005

# 关键：增加等待时间，确保所有 Agents 的 Server 都已启动
echo "Waiting 10 seconds for all Agents to initialize and open ports..."
sleep 10 

# 启动 编排 Agent
start_agent agents.6_orchestrator 8006
# 增加对 Orchestrator 启动后的等待时间，确保 8006 端口被监听
echo "Waiting 5 seconds for Orchestrator to complete discovery and listen on 8006..."
sleep 5 

# --- 触发流程 ---
echo "--- Triggering QoS Fix Chain via Orchestrator (Port 8006) ---"
# 确保端口是 8006
curl -X POST http://localhost:8006/a2a \
     -H "Content-Type: application/json" \
     -d '{
         "sender_id": "ExternalTrigger", 
         "receiver_id": "Orchestration Agent", 
         "payload": {"capability": "start_qos_chain", "params": {}}
     }'

echo ""
echo "--- Clean Up (Stopping Agents) ---"
for pid_file in *.pid; do
    if [ -f "$pid_file" ]; then
        # 使用 pkill -F 结束进程
        pkill -F $pid_file 
        rm $pid_file
    fi
done

echo "System run complete."
