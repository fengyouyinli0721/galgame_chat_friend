"""通用 OpenAI 兼容 LLM 客户端（支持 Gemini 代理 / DeepSeek / Ollama 等）。"""
from __future__ import annotations

import json
import re
from typing import Any

import httpx

JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


class LLMError(RuntimeError):
    """LLM 请求或解析异常。"""


class OpenAICompatClient:
    """轻量同步/异步通用的 OpenAI Chat Completions 客户端。"""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.85,
        max_tokens: int = 512,
        timeout_sec: float = 30.0,
    ) -> None:
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        self.api_key = (api_key or "").strip()
        self.model = (model or "gemini-2.5-flash").strip()
        self.temperature = float(temperature)
        self.max_tokens = int(max_tokens)
        self.timeout_sec = float(timeout_sec)

    def update(
        self,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.85,
        max_tokens: int = 512,
        timeout_sec: float = 30.0,
    ) -> None:
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        self.api_key = (api_key or "").strip()
        self.model = (model or "gemini-2.5-flash").strip()
        self.temperature = float(temperature)
        self.max_tokens = int(max_tokens)
        self.timeout_sec = float(timeout_sec)

    def is_configured(self) -> bool:
        return bool(self.base_url and self.model and self.api_key)

    def chat_completion(self, messages: list[dict[str, str]]) -> str:
        if not self.api_key:
            raise LLMError("尚未填写 API Key，请点击顶栏“设置”配置 LLM 接口。")

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }

        try:
            with httpx.Client(timeout=self.timeout_sec) as client:
                resp = client.post(url, headers=headers, json=payload)
        except Exception as exc:
            raise LLMError(f"请求 LLM 失败：{exc}") from exc

        if resp.status_code >= 400:
            detail = resp.text[:300].strip()
            raise LLMError(f"LLM 返回 HTTP {resp.status_code}：{detail}")

        try:
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            return str(content or "").strip()
        except Exception as exc:
            raise LLMError(f"解析 LLM 响应结构失败：{exc}") from exc


def parse_json_payload(raw_text: str) -> Any:
    """容错提取模型返回的 JSON（兼容 ```json 代码块或夹带前后缀）。"""
    text = (raw_text or "").strip()
    if not text:
        return None

    m = JSON_BLOCK_RE.search(text)
    if m:
        text = m.group(1).strip()

    try:
        return json.loads(text)
    except Exception:
        pass

    # 尝试截取最外层 [] 或 {}
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = text.find(open_ch)
        end = text.rfind(close_ch)
        if start != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except Exception:
                continue
    return None
