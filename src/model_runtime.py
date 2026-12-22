"""模型创建、用量统计和 LangChain 中间件工厂。"""

from __future__ import annotations

import os
from dataclasses import dataclass

from langchain.agents.middleware import wrap_model_call
from langchain_openai import ChatOpenAI


def build_llm() -> ChatOpenAI:
    """根据 .env / 环境变量创建 DeepSeek（OpenAI 兼容）模型客户端。"""
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        raise SystemExit("缺少 DEEPSEEK_API_KEY，请在 agent/.env 中配置。")

    max_tokens = os.getenv("MODEL_MAX_TOKENS")
    return ChatOpenAI(
        model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
        api_key=api_key,
        base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        temperature=float(os.getenv("MODEL_TEMPERATURE", "0")),
        timeout=float(os.getenv("MODEL_TIMEOUT", "60")),
        max_retries=int(os.getenv("MODEL_MAX_RETRIES", "2")),
        **({"max_tokens": int(max_tokens)} if max_tokens else {}),
    )


@dataclass
class UsageTracker:
    """累计本次提问期间所有模型调用（父 Agent + 子 Agent 共享）的 token 用量。"""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    cache_read_tokens: int = 0

    def reset(self) -> None:
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.total_tokens = 0
        self.cache_read_tokens = 0

    def add_message(self, message) -> None:
        usage = getattr(message, "usage_metadata", None)
        if not isinstance(usage, dict):
            return
        self.calls += 1
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        total_tokens = int(usage.get("total_tokens") or (input_tokens + output_tokens))
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.total_tokens += total_tokens
        details = usage.get("input_token_details")
        if isinstance(details, dict):
            self.cache_read_tokens += int(details.get("cache_read") or 0)

    def format(self) -> str:
        if self.calls == 0:
            return ""
        text = (
            f"🔢 用量: {self.calls} 次模型调用, "
            f"输入 {self.input_tokens} / 输出 {self.output_tokens} / 总计 {self.total_tokens} tokens"
        )
        if self.cache_read_tokens:
            text += f"（缓存命中 {self.cache_read_tokens}）"
        return text


def make_usage_middleware(tracker: UsageTracker):
    """每次模型调用后用 LangChain wrap_model_call 中间件统计 usage。"""

    @wrap_model_call
    def usage_middleware(request, handler):
        response = handler(request)
        result = getattr(response, "result", None)
        if isinstance(result, (list, tuple)):
            for message in result:
                tracker.add_message(message)
        else:
            tracker.add_message(response)
        return response

    return usage_middleware
