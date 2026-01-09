import uvicorn
import json
from .adk_base_agent import ADKA2ABaseAgent
from .agent_card_generator import AGENT_CONFIGS, generate_agent_card
from models.a2a_models import RemediationPlan, CLIConfig
from langchain_openai import ChatOpenAI
from typing import Dict, Any
import os
from .llm_utils import invoke_pydantic, model_dump

AGENT_NAME = "Config Generation Agent"
CONFIG = AGENT_CONFIGS[AGENT_NAME]

# Load .env for OPENAI_API_KEY / OPENAI_MODEL (optional)
from dotenv import load_dotenv
load_dotenv()

class ConfigGenerationAgent(ADKA2ABaseAgent):
    """ADK Dedicated Class for Configuration Generation (Transformer)"""
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # 初始化 OpenAI
        self.llm = ChatOpenAI(
            model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            base_url=os.getenv("OPENAI_BASE_URL"),
        )

    def process_message(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        params = payload.get("params", {})
        remediation_plan_dict = params.get("remediation_plan")
        if not remediation_plan_dict:
            raise ValueError("Missing remediation_plan in payload.")
            
        # 这里的转换主要是为了校验格式，实际发给 Prompt 可以直接用 dict
        remediation_plan = RemediationPlan(**remediation_plan_dict)
        
        print(f"[{self.agent_name}] Converting plan {remediation_plan.plan_id} to CLI text using Gemini.")
        
        # === NEW CODE START: 使用 Gemini 生成 ===
        prompt = f"""
        You are a Senior Network Engineer expert in Cisco IOS.
        
        [Input Data: Remediation Plan]
        {json.dumps(remediation_plan_dict, indent=2)}

        [Task]
        Convert the above Remediation Plan into a COMPLETE, EXECUTABLE Cisco IOS configuration block.
        
        [CRITICAL SYNTAX REQUIREMENTS]
        1. Start with 'configure terminal'.
        2. Enter the specific interface (e.g., if plan says 'interface_to_Router-C', you must infer or use a placeholder like 'GigabitEthernet1/0/2' if known, or keep the variable).
        3. Apply the changes (ip route, etc.).
        4. End with 'end'.
        5. MUST include 'write memory' to save config.
        
        [Example Output]
        configure terminal
        interface GigabitEthernet1/0/2
          no shutdown
        exit
        ip route 192.168.2.0 255.255.255.0 10.1.1.2
        end
        write memory
        
        Output valid JSON matching CLIConfig schema.
        """

        try:
            print(f"[{self.agent_name}] Invoking OpenAI API... (Translating JSON to CLI)")
            generated_config = invoke_pydantic(self.llm, prompt, CLIConfig)

            if not generated_config:
                raise ValueError("LLM returned empty response.")

            # 调试打印，验证是不是真的生成了
            print(f"DEBUG: Gemini Generated CLI:\n{generated_config.cli_text}")

            return {"cli_config": model_dump(generated_config)}

        except Exception as e:
            print(f"[{self.agent_name}] Error generating config with LLM: {e}")
            raise
        # === NEW CODE END ===

card = generate_agent_card(AGENT_NAME, CONFIG["port"], CONFIG["description"], CONFIG["capability"], CONFIG["params"], CONFIG["returns"])
agent = ConfigGenerationAgent(AGENT_NAME, "localhost", CONFIG["port"], card)

if __name__ == "__main__":
    print(f"Starting {AGENT_NAME} on port {CONFIG['port']}...")
    uvicorn.run(agent.app, host=agent.host, port=agent.port)
