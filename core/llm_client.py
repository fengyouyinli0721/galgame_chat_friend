"""OpenAI 兼容多渠道路由客户端。

一个主渠道 + 若干备用渠道：任一渠道超时、连不上、被限流或返回 5xx，自动切到下一条，
并把“这次是谁答的”记下来，下次优先用最近成功的渠道（避免每次都先踩超时那条）。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

import httpx

JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)

# 这些情况属于“换条渠道还有救”，不当作致命错误
_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 522, 524}


class LLMError(RuntimeError):
    """LLM 请求或解析异常。"""


class LLMUnavailable(LLMError):
    """渠道暂时不可用（超时 / 断连 / 限流 / 5xx），可切换下一条。"""


@dataclass
class LLMProvider:
    """一条 OpenAI 兼容渠道。"""

    name: str = "主渠道"
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = "gemini-2.5-flash"
    timeout_sec: float | None = None
    enabled: bool = True
    # 额外请求体字段（例如 DeepSeek 的 thinking.type=disabled 关掉思考）
    extra_body: dict[str, Any] = field(default_factory=dict)
    _last_error: str = field(default="", repr=False)

    @classmethod
    def from_dict(cls, raw: dict[str, Any], index: int = 0) -> "LLMProvider":
        extra = raw.get("extra_body")
        return cls(
            name=str(raw.get("name") or f"渠道{index + 1}").strip(),
            base_url=str(raw.get("base_url") or "").strip().rstrip("/"),
            api_key=str(raw.get("api_key") or "").strip(),
            model=str(raw.get("model") or "").strip(),
            timeout_sec=(float(raw["timeout_sec"]) if raw.get("timeout_sec") else None),
            enabled=bool(raw.get("enabled", True)),
            extra_body=dict(extra) if isinstance(extra, dict) else {},
        )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "base_url": self.base_url,
            "api_key": self.api_key,
            "model": self.model,
            "enabled": self.enabled,
        }
        if self.timeout_sec:
            data["timeout_sec"] = self.timeout_sec
        if self.extra_body:
            data["extra_body"] = dict(self.extra_body)
        return data

    def is_complete(self) -> bool:
        return bool(self.base_url and self.model and self.api_key)

    def masked_key(self) -> str:
        key = self.api_key
        if len(key) <= 8:
            return "***" if key else "(空)"
        return f"{key[:4]}…{key[-4:]}"


class OpenAICompatClient:
    """单条渠道的同步客户端（也可作为 MultiProviderClient 的一条线路）。"""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.85,
        max_tokens: int = 512,
        timeout_sec: float = 30.0,
        name: str = "主渠道",
        extra_body: dict[str, Any] | None = None,
    ) -> None:
        self.name = name
        self.temperature = float(temperature)
        self.max_tokens = int(max_tokens)
        self.timeout_sec = float(timeout_sec)
        self.extra_body: dict[str, Any] = dict(extra_body or {})
        # 某些模型不接受非默认 temperature，遇到 400 后自动降级为“不传 temperature”
        self._drop_temperature = False
        self.provider = LLMProvider(name=name, base_url=base_url, api_key=api_key, model=model)
        self.apply_provider(self.provider)

    # ---- 兼容旧接口 ----
    @property
    def base_url(self) -> str:
        return self.provider.base_url

    @property
    def api_key(self) -> str:
        return self.provider.api_key

    @property
    def model(self) -> str:
        return self.provider.model

    def apply_provider(self, provider: LLMProvider) -> None:
        self.provider = provider
        self.provider.base_url = (provider.base_url or "https://api.openai.com/v1").rstrip("/")
        self.provider.model = (provider.model or "gemini-2.5-flash").strip()
        self.provider.api_key = (provider.api_key or "").strip()
        if provider.extra_body:
            self.extra_body = dict(provider.extra_body)

    def update(
        self,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.85,
        max_tokens: int = 512,
        timeout_sec: float = 30.0,
    ) -> None:
        self.temperature = float(temperature)
        self.max_tokens = int(max_tokens)
        self.timeout_sec = float(timeout_sec)
        self.apply_provider(LLMProvider(name=self.name, base_url=base_url, api_key=api_key, model=model))

    def is_configured(self) -> bool:
        return self.provider.is_complete()

    def _effective_timeout(self) -> float:
        return float(self.provider.timeout_sec or self.timeout_sec)

    def chat_completion(self, messages: list[dict[str, str]]) -> str:
        p = self.provider
        if not p.api_key:
            raise LLMError(f"[{p.name}] 尚未填写 API Key")

        url = f"{p.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {p.api_key}", "Content-Type": "application/json"}
        payload: dict[str, Any] = {
            "model": p.model,
            "messages": messages,
            "max_tokens": self.max_tokens,
        }
        if not self._drop_temperature:
            payload["temperature"] = self.temperature
        for key, value in self.extra_body.items():
            if key not in ("model", "messages"):
                payload[key] = value

        try:
            with httpx.Client(timeout=self._effective_timeout()) as client:
                resp = client.post(url, headers=headers, json=payload)
                # 某些模型（如新的 Claude）不接受非默认 temperature：自动去掉再试一次
                if (
                    resp.status_code == 400
                    and not self._drop_temperature
                    and "temperature" in resp.text.lower()
                ):
                    self._drop_temperature = True
                    payload.pop("temperature", None)
                    resp = client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise LLMUnavailable(f"[{p.name}] 请求超时（{self._effective_timeout():.0f}s）") from exc
        except Exception as exc:  # 连接失败、DNS、TLS 等
            raise LLMUnavailable(f"[{p.name}] 连接失败：{exc}") from exc

        if resp.status_code >= 400:
            detail = resp.text[:200].strip()
            msg = f"[{p.name}] HTTP {resp.status_code}：{detail}"
            if resp.status_code in _RETRYABLE_STATUS:
                raise LLMUnavailable(msg)
            raise LLMError(msg)

        try:
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            return str(content or "").strip()
        except Exception as exc:
            raise LLMUnavailable(f"[{p.name}] 响应结构异常：{exc}") from exc

    def probe(self) -> tuple[bool, str]:
        """最小连通性测试，返回 (是否可用, 说明)。"""
        try:
            reply = self.chat_completion([{"role": "user", "content": "回复 ok"}])
            return True, reply[:40] or "ok"
        except LLMError as exc:
            return False, str(exc)


class MultiProviderClient:
    """按顺序尝试多条渠道，失败自动切换，并记住最近成功的那条。"""

    def __init__(
        self,
        providers: Iterable[LLMProvider],
        temperature: float = 0.85,
        max_tokens: int = 512,
        timeout_sec: float = 30.0,
        on_switch: Callable[[str, str], None] | None = None,
    ) -> None:
        self.temperature = float(temperature)
        self.max_tokens = int(max_tokens)
        self.timeout_sec = float(timeout_sec)
        self.on_switch = on_switch
        self.providers: list[OpenAICompatClient] = []
        self._last_good = 0
        self.load(providers)

    # ---- 构建 / 更新 ----
    def load(self, providers: Iterable[LLMProvider]) -> None:
        self.providers = [
            OpenAICompatClient(
                base_url=p.base_url,
                api_key=p.api_key,
                model=p.model,
                temperature=self.temperature,
                max_tokens=self.max_tokens,
                timeout_sec=float(p.timeout_sec or self.timeout_sec),
                name=p.name,
                extra_body=dict(p.extra_body),
            )
            for p in providers
            if p.enabled
        ]
        self._last_good = 0

    def update_from_config(self, llm_cfg: dict[str, Any] | None) -> None:
        cfg = llm_cfg or {}
        self.temperature = float(cfg.get("temperature", self.temperature))
        self.max_tokens = int(cfg.get("max_tokens", self.max_tokens))
        self.timeout_sec = float(cfg.get("timeout_sec", self.timeout_sec))
        self.load(
            providers_from_config(
                cfg,
                temperature=self.temperature,
                max_tokens=self.max_tokens,
                timeout_sec=self.timeout_sec,
            )
        )

    def configured_providers(self) -> list[OpenAICompatClient]:
        return [c for c in self.providers if c.is_configured()]

    def is_configured(self) -> bool:
        return bool(self.configured_providers())

    @property
    def active_name(self) -> str:
        usable = self.configured_providers()
        if not usable:
            return "未配置"
        return usable[min(self._last_good, len(usable) - 1)].name

    def describe(self) -> str:
        total = len(self.providers)
        if total == 0:
            return "未配置渠道"
        if total == 1:
            return self.providers[0].name
        return f"{self.active_name}（共 {total} 条渠道，超时自动切换）"

    # ---- 调用 ----
    def chat_completion(self, messages: list[dict[str, str]]) -> str:
        usable = self.configured_providers()
        if not usable:
            raise LLMError("尚未配置可用的 LLM 渠道，请点击顶栏「设置」填写。")

        order = usable[self._last_good:] + usable[:self._last_good]
        errors: list[str] = []
        for client in order:
            try:
                text = client.chat_completion(messages)
                idx = usable.index(client)
                if idx != self._last_good:
                    self._last_good = idx
                    if self.on_switch is not None:
                        try:
                            self.on_switch(client.name, "；".join(errors))
                        except Exception:
                            pass
                return text
            except LLMUnavailable as exc:
                errors.append(str(exc))
                continue
        raise LLMError("所有渠道都失败了：" + " | ".join(errors[:4]))


def providers_from_config(
    llm_cfg: dict[str, Any] | None,
    temperature: float = 0.85,
    max_tokens: int = 512,
    timeout_sec: float = 30.0,
) -> list[LLMProvider]:
    """从 llm 配置块解析渠道列表：主渠道字段 + providers 备用列表。"""
    cfg = llm_cfg or {}
    providers: list[LLMProvider] = []

    primary_extra = cfg.get("extra_body")
    primary = LLMProvider(
        name=str(cfg.get("name") or "主渠道"),
        base_url=str(cfg.get("base_url") or ""),
        api_key=str(cfg.get("api_key") or ""),
        model=str(cfg.get("model") or ""),
        timeout_sec=float(cfg["timeout_sec"]) if cfg.get("timeout_sec") else timeout_sec,
        enabled=bool(cfg.get("enabled", True)),
        extra_body=dict(primary_extra) if isinstance(primary_extra, dict) else {},
    )
    if primary.is_complete():
        providers.append(primary)

    for idx, raw in enumerate(cfg.get("providers") or []):
        if not isinstance(raw, dict):
            continue
        item = LLMProvider.from_dict(raw, idx)
        if not item.is_complete():
            continue
        # 与主渠道完全重复的备用项不重复加载
        if any(
            p.base_url == item.base_url and p.model == item.model and p.api_key == item.api_key
            for p in providers
        ):
            continue
        providers.append(item)
    return providers


def build_llm_client(llm_cfg: dict[str, Any] | None, on_switch: Callable[[str, str], None] | None = None) -> MultiProviderClient:
    """按配置构造多通道路由客户端（app.py / 设置保存后共用）。"""
    cfg = llm_cfg or {}
    temperature = float(cfg.get("temperature", 0.85))
    max_tokens = int(cfg.get("max_tokens", 512))
    timeout_sec = float(cfg.get("timeout_sec", 30))
    return MultiProviderClient(
        providers_from_config(cfg, temperature, max_tokens, timeout_sec),
        temperature=temperature,
        max_tokens=max_tokens,
        timeout_sec=timeout_sec,
        on_switch=on_switch,
    )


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

    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = text.find(open_ch)
        end = text.rfind(close_ch)
        if start != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except Exception:
                continue
    return None
