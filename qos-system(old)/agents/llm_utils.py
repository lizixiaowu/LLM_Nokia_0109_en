import json
import re
from typing import Any, Dict, Type, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


def model_dump(model: BaseModel) -> Dict[str, Any]:
    if hasattr(model, "model_dump"):
        return model.model_dump()
    return model.dict()


def model_validate(model_cls: Type[T], data: Any) -> T:
    if hasattr(model_cls, "model_validate"):
        return model_cls.model_validate(data)  # type: ignore[attr-defined]
    return model_cls.parse_obj(data)  # type: ignore[attr-defined]


def _strip_code_fences(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def extract_json_object(text: str) -> Any:
    text = _strip_code_fences(text)
    try:
        return json.loads(text)
    except Exception:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("No JSON object found in LLM output.")
    return json.loads(text[start : end + 1])


def invoke_pydantic(llm: Any, prompt: str, model_cls: Type[T]) -> T:
    if hasattr(model_cls, "model_json_schema"):
        schema = model_cls.model_json_schema()  # type: ignore[attr-defined]
    else:
        schema = model_cls.schema()  # type: ignore[attr-defined]

    full_prompt = (
        f"{prompt}\n\n"
        "Return ONLY valid JSON that matches this JSON schema.\n"
        "Do not wrap in Markdown.\n"
        f"{json.dumps(schema, ensure_ascii=False)}"
    )
    msg = llm.invoke(full_prompt)
    content = getattr(msg, "content", msg)
    data = extract_json_object(str(content))
    return model_validate(model_cls, data)

