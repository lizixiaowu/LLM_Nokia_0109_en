from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Dict, Optional

from langchain_openai import ChatOpenAI


@dataclass(frozen=True)
class OpenAICompatibleConfig:
    """
    OpenAI-compatible LLM configuration (can also be used for DeepSeek, etc.).
    OpenAI 兼容的 LLM 配置（也可用于 DeepSeek 等）。
    """

    api_key: str
    base_url: Optional[str]
    model: str


def load_openai_compatible_config() -> Optional[OpenAICompatibleConfig]:
    api_key = (os.getenv("OPENAI_API_KEY") or "").strip()
    if not api_key:
        return None

    base_url = (os.getenv("OPENAI_BASE_URL") or "").strip() or None
    model = (os.getenv("OPENAI_MODEL") or "").strip() or "gpt-4o-mini"
    return OpenAICompatibleConfig(api_key=api_key, base_url=base_url, model=model)


def build_chat_llm(
    *,
    temperature: float = 0.2,
    streaming: bool = False,
) -> Optional[ChatOpenAI]:
    cfg = load_openai_compatible_config()
    if not cfg:
        return None

    return ChatOpenAI(
        model=cfg.model,
        api_key=cfg.api_key,
        base_url=cfg.base_url,
        temperature=temperature,
        streaming=streaming,
    )


def llm_label() -> str:
    cfg = load_openai_compatible_config()
    if not cfg:
        return "LLM(disabled)"
    return f"LLM(model={cfg.model}, base_url={cfg.base_url or '<default>'})"


def strip_markdown_code_fence(text: str) -> str:
    """
    Handle common LLM outputs: ```json\n{...}\n``` / ```\n{...}\n```
    处理 LLM 常见输出：```json\n{...}\n``` / ```\n{...}\n```
    """

    s = (text or "").strip()
    if not s.startswith("```"):
        return s

    first_nl = s.find("\n")
    if first_nl == -1:
        return s

    body = s[first_nl + 1 :].strip()
    if body.endswith("```"):
        body = body[: -3].strip()
    return body


def try_parse_json_object(text: str) -> Optional[Dict[str, Any]]:
    """
    Try to parse LLM output into a JSON object (dict).
    - First, try json.loads directly
    - Then, try removing Markdown code fences
    - Then, try extracting the substring from the first '{' to the last '}'

    尝试把 LLM 输出解析为 JSON object（dict）。
    - 先直接 json.loads
    - 再尝试去掉 Markdown code fence
    - 再尝试截取第一个 '{' 到最后一个 '}' 的子串
    """

    raw = (text or "").strip()
    if not raw:
        return None

    for candidate in (raw, strip_markdown_code_fence(raw)):
        try:
            obj = json.loads(candidate)
            return obj if isinstance(obj, dict) else None
        except Exception:
            pass

    # Compatible with cases where the LLM outputs explanations plus multiple JSON blocks:
    # - Extract top-level `{...}` substrings one by one
    # - Search from back to front for the last parsable JSON object
    #
    # 兼容“LLM 输出了多段解释 + 多个 JSON”的情况：
    # - 逐个提取顶层 `{...}` 子串
    # - 从后往前找最后一个可解析的 JSON object
    candidates = _extract_json_object_candidates(raw)
    for candidate in reversed(candidates):
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    return None


def _extract_json_object_candidates(text: str) -> list[str]:
    """
    Extract all “top-level JSON object” candidate substrings from a text
    (based on brace matching, ignoring braces inside strings).

    从一段文本中提取所有“顶层 JSON object”候选子串
    （基于大括号配对，忽略字符串内的括号）。
    """

    s = text or ""
    out: list[str] = []
    depth = 0
    start: Optional[int] = None
    in_str = False
    escape = False

    for i, ch in enumerate(s):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == "\"":
                in_str = False
            continue

        if ch == "\"":
            in_str = True
            continue

        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
            continue

        if ch == "}":
            if depth <= 0:
                continue
            depth -= 1
            if depth == 0 and start is not None:
                out.append(s[start : i + 1])
                start = None

    return out
