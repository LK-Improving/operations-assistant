from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from openai import AsyncOpenAI
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from config.settings import Settings


class LLMConfigError(RuntimeError):
    """LLM 客户端配置缺失或非法。"""


class LLMProtocolError(RuntimeError):
    """流式工具调用协议不合法，拒绝组装为可执行调用。"""


class ToolCallRequest(BaseModel):
    """单次模型发起的工具调用请求。"""

    id: str
    name: str
    arguments_raw: str = "{}"
    arguments: dict[str, Any] = Field(default_factory=dict)

    def to_openai_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": self.arguments_raw,
            },
        }


def _remember_protocol_error(errors: list[str], message: str) -> None:
    if message not in errors:
        errors.append(message)


@dataclass
class _ToolCallBuffer:
    call_id: str = ""
    name: str = ""
    arguments: str = ""
    saw_function: bool = False
    rejected: bool = False


def _accumulate_tool_delta(
    tc_delta: Any,
    buffers: dict[int, _ToolCallBuffer],
    errors: list[str],
) -> None:
    """按显式 index 聚合增量。缺失或非法 index 不猜测归属。"""
    index = getattr(tc_delta, "index", None)
    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        _remember_protocol_error(errors, "流式工具调用缺少 index，无法确定归属。")
        return

    buf = buffers.setdefault(index, _ToolCallBuffer())
    if buf.rejected:
        return

    incoming_id = getattr(tc_delta, "id", None)
    if incoming_id:
        if not isinstance(incoming_id, str):
            buf.rejected = True
            _remember_protocol_error(errors, f"流式工具调用 index={index} 的 id 非法。")
            return
        if buf.call_id and buf.call_id != incoming_id:
            buf.rejected = True
            _remember_protocol_error(errors, f"流式工具调用 index={index} 出现不同的 id。")
            return
        if not buf.call_id:
            buf.call_id = incoming_id

    function = getattr(tc_delta, "function", None)
    if function is None:
        return
    buf.saw_function = True
    fn_name = getattr(function, "name", None)
    fn_args = getattr(function, "arguments", None)
    if isinstance(fn_name, str) and fn_name:
        buf.name += fn_name
    elif fn_name not in (None, ""):
        buf.rejected = True
        _remember_protocol_error(errors, f"流式工具调用 index={index} 的工具名非法。")
        return
    if isinstance(fn_args, str) and fn_args:
        buf.arguments += fn_args
    elif fn_args not in (None, ""):
        buf.rejected = True
        _remember_protocol_error(errors, f"流式工具调用 index={index} 的参数类型非法。")


def _parse_tool_arguments(
    raw: str,
    index: int,
    errors: list[str],
) -> tuple[str, dict[str, Any]] | None:
    # 空参数字符串是合规兼容：等价于无参数对象。空白或其他文本不在此列。
    if raw == "":
        return "{}", {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        _remember_protocol_error(errors, f"流式工具调用 index={index} 的参数不是合法 JSON。")
        return None
    if not isinstance(parsed, dict):
        _remember_protocol_error(errors, f"流式工具调用 index={index} 的参数必须是 JSON 对象。")
        return None
    return raw, parsed


def _finalize_streamed_tool_calls(
    buffers: dict[int, _ToolCallBuffer],
    errors: list[str],
) -> list[ToolCallRequest]:
    """拼装结束后统一校验。任一调用不合法则整批失败，不返回可执行子集。"""
    seen_ids: dict[str, int] = {}
    assembled: list[ToolCallRequest] = []
    for index in sorted(buffers):
        buf = buffers[index]
        if buf.rejected:
            continue
        if not buf.saw_function:
            _remember_protocol_error(errors, f"流式工具调用 index={index} 缺少 function。")
            continue
        if not buf.name.strip():
            _remember_protocol_error(errors, f"流式工具调用 index={index} 的工具名为空。")
            continue
        if not buf.call_id.strip():
            _remember_protocol_error(errors, f"流式工具调用 index={index} 缺少 id。")
            continue
        if buf.call_id in seen_ids:
            _remember_protocol_error(errors, "流式工具调用在不同 index 上出现重复 id，拒绝合并。")
            continue
        seen_ids[buf.call_id] = index
        parsed = _parse_tool_arguments(buf.arguments, index, errors)
        if parsed is None:
            continue
        raw_args, arguments = parsed
        assembled.append(
            ToolCallRequest(
                id=buf.call_id,
                name=buf.name,
                arguments_raw=raw_args,
                arguments=arguments,
            )
        )
    if errors:
        raise LLMProtocolError("；".join(errors))
    return assembled


class LLMResponse(BaseModel):
    """一次完整 LLM 调用的聚合响应。"""

    content: str = ""
    tool_calls: list[ToolCallRequest] = Field(default_factory=list)
    finish_reason: str | None = None
    usage: dict[str, int] | None = None
    model: str = ""


class LLMStreamChunk(BaseModel):
    """LLM 流式输出块（增量文本或结束汇总）。"""

    type: Literal["text_delta", "done"]
    delta: str = ""
    response: LLMResponse | None = None


MockLLMHandler = Callable[
    [list[dict[str, Any]], list[dict[str, Any]] | None],
    AsyncIterator[LLMStreamChunk],
]


class LLMClient:
    """统一 AsyncOpenAI 封装：支持流式文本、流式工具调用组装、无工具兜底请求与本地 Mock 模式。"""

    def __init__(
        self,
        *,
        api_key: str = "",
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini",
        temperature: float = 0.2,
        timeout: float = 60.0,
        max_retries: int = 2,
        enable_thinking: bool | None = None,
        mock_mode: bool = False,
        mock_handler: MockLLMHandler | None = None,
    ) -> None:
        cleaned_url = base_url.strip().rstrip("/")
        if cleaned_url.lower().endswith("/chat/completions"):
            cleaned_url = cleaned_url[: -len("/chat/completions")].rstrip("/")
        self.api_key = api_key
        self.base_url = cleaned_url or "https://api.openai.com/v1"
        self.model = model
        self.temperature = temperature
        self.timeout = timeout
        self.max_retries = max_retries
        self.enable_thinking = enable_thinking
        self.mock_mode = mock_mode
        self._mock_handler = mock_handler
        self._client: AsyncOpenAI | None = None

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        mock_mode: bool | None = None,
        mock_handler: MockLLMHandler | None = None,
    ) -> LLMClient:
        return cls(
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            model=settings.llm_model,
            temperature=settings.llm_temperature,
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
            enable_thinking=settings.llm_enable_thinking,
            mock_mode=settings.llm_mock_mode if mock_mode is None else mock_mode,
            mock_handler=mock_handler,
        )

    def _get_client(self) -> AsyncOpenAI:
        if not self.api_key or self.api_key == "sk-your-api-key-here":
            raise LLMConfigError(
                "未配置有效的 LLM_API_KEY。请在根目录创建 .env 并填入 LLM_API_KEY，"
                "或使用 `uv run python cli.py --mock`（设置 LLM_MOCK_MODE=true）进入本地演练模式。"
            )
        if self._client is None:
            self._client = AsyncOpenAI(
                api_key=self.api_key,
                base_url=self.base_url,
                timeout=self.timeout,
                max_retries=self.max_retries,
            )
        return self._client

    async def astream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        model: str | None = None,
        temperature: float | None = None,
        tool_choice: str | None = None,
    ) -> AsyncGenerator[LLMStreamChunk, None]:
        """流式对话接口。当 tools 为 None 或空列表时，绝不向 API 发送 tools 字段（支持熔断兜底）。"""
        if self.mock_mode:
            if self._mock_handler is not None:
                async for chunk in self._mock_handler(messages, tools):
                    yield chunk
                return
            async for chunk in self._stream_mock(messages=messages, tools=tools):
                yield chunk
            return

        client = self._get_client()
        target_model = model or self.model
        target_temp = self.temperature if temperature is None else temperature

        request_kwargs: dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": target_temp,
            "stream": True,
        }
        if self.enable_thinking is not None:
            request_kwargs["extra_body"] = {"enable_thinking": self.enable_thinking}
        # OpenAI 兼容接口严禁传空数组 tools=[]；且兜底总结时必须完全省略 tools
        if tools:
            request_kwargs["tools"] = tools
            if tool_choice is not None:
                request_kwargs["tool_choice"] = tool_choice

        stream = await client.chat.completions.create(**request_kwargs)

        content_parts: list[str] = []
        tool_call_buffers: dict[int, _ToolCallBuffer] = {}
        protocol_errors: list[str] = []
        finish_reason: str | None = None
        usage_dict: dict[str, int] | None = None

        async for chunk in stream:
            if getattr(chunk, "usage", None):
                usage_dict = {
                    "prompt_tokens": getattr(chunk.usage, "prompt_tokens", 0) or 0,
                    "completion_tokens": getattr(chunk.usage, "completion_tokens", 0) or 0,
                    "total_tokens": getattr(chunk.usage, "total_tokens", 0) or 0,
                }
            if not chunk.choices:
                continue

            choice = chunk.choices[0]
            if choice.finish_reason:
                finish_reason = choice.finish_reason

            delta = choice.delta
            if delta is None:
                continue

            if delta.content:
                content_parts.append(delta.content)
                yield LLMStreamChunk(type="text_delta", delta=delta.content)

            if getattr(delta, "tool_calls", None):
                for tc_delta in delta.tool_calls:
                    _accumulate_tool_delta(tc_delta, tool_call_buffers, protocol_errors)

        tool_calls = _finalize_streamed_tool_calls(tool_call_buffers, protocol_errors)

        yield LLMStreamChunk(
            type="done",
            response=LLMResponse(
                content="".join(content_parts),
                tool_calls=tool_calls,
                finish_reason=finish_reason,
                usage=usage_dict,
                model=target_model,
            ),
        )

    async def achat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        model: str | None = None,
        temperature: float | None = None,
        tool_choice: str | None = None,
    ) -> LLMResponse:
        final_resp: LLMResponse | None = None
        async for chunk in self.astream_chat(
            messages=messages,
            tools=tools,
            model=model,
            temperature=temperature,
            tool_choice=tool_choice,
        ):
            if chunk.type == "done" and chunk.response is not None:
                final_resp = chunk.response
        return final_resp or LLMResponse(model=model or self.model)

    # ------------------------------------------------------------------
    # 本地零依赖流式 Mock 后端（仅在 LLM_MOCK_MODE=true / --mock 时启用）
    # ------------------------------------------------------------------
    @staticmethod
    async def stream_text_chunks(
        text: str,
        *,
        chunk_size: int = 6,
        delay: float = 0.01,
        finish_reason: str = "stop",
        model: str = "mock-llm",
    ) -> AsyncGenerator[LLMStreamChunk, None]:
        """确定性流式分块文本输出工具（可供通用内核与 domain 层 Mock 处理器复用）。"""
        for i in range(0, len(text), chunk_size):
            piece = text[i : i + chunk_size]
            yield LLMStreamChunk(type="text_delta", delta=piece)
            if delay > 0:
                await asyncio.sleep(delay)
        yield LLMStreamChunk(
            type="done",
            response=LLMResponse(
                content=text,
                tool_calls=[],
                finish_reason=finish_reason,
                model=model,
            ),
        )

    async def _stream_text_mock(
        self,
        text: str,
        *,
        finish_reason: str = "stop",
    ) -> AsyncGenerator[LLMStreamChunk, None]:
        async for chunk in self.stream_text_chunks(text, finish_reason=finish_reason):
            yield chunk

    async def _stream_mock(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> AsyncGenerator[LLMStreamChunk, None]:
        """通用 Mock 流：只产出文本增量与完成块，不包含订单或退款剧本。"""
        del tools
        user_text = ""
        for message in reversed(messages):
            if message.get("role") == "user":
                user_text = str(message.get("content", ""))
                break
        reply = f"[Mock LLM] {user_text}".rstrip()
        async for chunk in self._stream_text_mock(reply):
            yield chunk
