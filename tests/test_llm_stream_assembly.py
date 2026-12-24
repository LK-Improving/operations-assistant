from __future__ import annotations

from typing import Any

from core.llm import LLMClient, LLMProtocolError, LLMResponse, LLMStreamChunk

API_KEY = "sk-test-offline"
SECRET = "SUPER_SECRET_ARG"
MESSAGES = [{"role": "user", "content": "hi"}]
TOOL_SCHEMA = [{"type": "function", "function": {"name": "lookup"}}]


class _Box:
    def __init__(self, **kwargs: Any) -> None:
        self.__dict__.update(kwargs)


class _Stream:
    def __init__(
        self,
        chunks: list[Any],
        *,
        fail_after: int | None,
        error: BaseException | None,
    ) -> None:
        self._chunks = list(chunks)
        self._fail_after = fail_after
        self._error = error
        self._index = 0

    def __aiter__(self) -> _Stream:
        return self

    async def __anext__(self) -> Any:
        if self._fail_after is not None and self._index >= self._fail_after:
            raise self._error or RuntimeError("stream failed")
        if self._index >= len(self._chunks):
            raise StopAsyncIteration
        item = self._chunks[self._index]
        self._index += 1
        return item


class _Completions:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.chunks: list[Any] = []
        self.create_error: BaseException | None = None
        self.fail_after: int | None = None
        self.iter_error: BaseException | None = None

    async def create(self, **kwargs: Any) -> _Stream:
        self.calls.append(kwargs)
        if self.create_error is not None:
            raise self.create_error
        return _Stream(self.chunks, fail_after=self.fail_after, error=self.iter_error)


class _ProviderFailure(RuntimeError):
    pass


class _StreamFailure(RuntimeError):
    pass


def _chunk(
    *,
    content: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    finish_reason: str | None = None,
    usage: dict[str, int] | None = None,
) -> _Box:
    deltas = None
    if tool_calls is not None:
        deltas = []
        for spec in tool_calls:
            function = spec.get("function")
            fn = None if function is None else _Box(
                name=function.get("name"),
                arguments=function.get("arguments"),
            )
            payload: dict[str, Any] = {"function": fn}
            if "index" in spec:
                payload["index"] = spec["index"]
            if "id" in spec:
                payload["id"] = spec["id"]
            deltas.append(_Box(**payload))
    return _Box(
        usage=_Box(**usage) if usage else None,
        choices=[
            _Box(
                finish_reason=finish_reason,
                delta=_Box(content=content, tool_calls=deltas),
            )
        ],
    )


def _call(
    index: Any = 0,
    *,
    call_id: str | None = None,
    name: str | None = None,
    arguments: str | None = None,
    include_index: bool = True,
    include_function: bool = True,
) -> dict[str, Any]:
    spec: dict[str, Any] = {}
    if include_index:
        spec["index"] = index
    if call_id is not None:
        spec["id"] = call_id
    if include_function:
        function: dict[str, Any] = {}
        if name is not None:
            function["name"] = name
        if arguments is not None:
            function["arguments"] = arguments
        spec["function"] = function
    else:
        spec["function"] = None
    return spec


def _client(completions: _Completions) -> LLMClient:
    llm = LLMClient(api_key=API_KEY, model="gpt-test", mock_mode=False)
    llm._client = _FakeOpenAI(completions)  # type: ignore[assignment]
    return llm


class _FakeOpenAI:
    def __init__(self, completions: _Completions) -> None:
        self.chat = _Box(completions=completions)


async def _drive(
    client: LLMClient,
    *,
    tools: list[dict[str, Any]] | None = None,
) -> tuple[list[LLMStreamChunk], BaseException | None]:
    chunks: list[LLMStreamChunk] = []
    try:
        async for chunk in client.astream_chat(MESSAGES, tools):
            chunks.append(chunk)
    except Exception as exc:
        return chunks, exc
    return chunks, None


def _done(chunks: list[LLMStreamChunk]) -> LLMResponse:
    assert chunks[-1].type == "done"
    assert chunks[-1].response is not None
    assert all(chunk.type != "done" for chunk in chunks[:-1])
    return chunks[-1].response


def _assert_closed(chunks: list[LLMStreamChunk], exc: BaseException | None, needle: str) -> None:
    assert isinstance(exc, LLMProtocolError)
    message = str(exc)
    assert needle in message
    assert SECRET not in message
    assert API_KEY not in message
    assert all(chunk.type != "done" for chunk in chunks)


async def test_single_tool_fragments_assemble() -> None:
    completions = _Completions()
    raw = '{"city": "paris"}'
    completions.chunks = [
        _chunk(tool_calls=[_call(call_id="call_weather", name="get_weather", arguments="")]),
        _chunk(tool_calls=[_call(arguments=raw[:10])]),
        _chunk(
            tool_calls=[_call(arguments=raw[10:])],
            finish_reason="tool_calls",
            usage={"prompt_tokens": 3, "completion_tokens": 5, "total_tokens": 8},
        ),
    ]
    chunks, exc = await _drive(_client(completions), tools=TOOL_SCHEMA)

    assert exc is None
    response = _done(chunks)
    assert response.model == "gpt-test"
    assert response.content == ""
    assert response.finish_reason == "tool_calls"
    assert response.usage == {"prompt_tokens": 3, "completion_tokens": 5, "total_tokens": 8}
    assert len(response.tool_calls) == 1
    call = response.tool_calls[0]
    assert call.id == "call_weather"
    assert call.name == "get_weather"
    assert call.arguments_raw == raw
    assert call.arguments == {"city": "paris"}
    assert completions.calls[0]["stream"] is True
    assert completions.calls[0]["tools"] == TOOL_SCHEMA


async def test_interleaved_tools_assemble_by_index() -> None:
    completions = _Completions()
    completions.chunks = [
        _chunk(tool_calls=[_call(1, call_id="call_b", name="beta", arguments='{"n":')]),
        _chunk(tool_calls=[_call(0, call_id="call_a", name="alpha", arguments='{"n":')]),
        _chunk(tool_calls=[_call(1, arguments="2}")]),
        _chunk(tool_calls=[_call(0, arguments="1}")], finish_reason="tool_calls"),
    ]
    chunks, exc = await _drive(_client(completions), tools=TOOL_SCHEMA)

    assert exc is None
    calls = _done(chunks).tool_calls
    assert [(call.id, call.name, call.arguments) for call in calls] == [
        ("call_a", "alpha", {"n": 1}),
        ("call_b", "beta", {"n": 2}),
    ]
    assert calls[0].arguments_raw == '{"n":1}'
    assert calls[1].arguments_raw == '{"n":2}'


async def test_text_and_tool_call_mix() -> None:
    completions = _Completions()
    completions.chunks = [
        _chunk(content="结论："),
        _chunk(
            tool_calls=[_call(call_id="call_mix", name="lookup", arguments='{"q":"x"}')]
        ),
        _chunk(content="待查", finish_reason="tool_calls"),
    ]
    chunks, exc = await _drive(_client(completions), tools=TOOL_SCHEMA)

    assert exc is None
    assert [chunk.delta for chunk in chunks if chunk.type == "text_delta"] == ["结论：", "待查"]
    response = _done(chunks)
    assert response.content == "结论：待查"
    assert len(response.tool_calls) == 1
    assert response.tool_calls[0].id == "call_mix"
    assert response.tool_calls[0].arguments == {"q": "x"}


async def test_same_index_continuation_appends_without_new_id() -> None:
    completions = _Completions()
    completions.chunks = [
        _chunk(tool_calls=[_call(call_id="call_lookup", name="look", arguments="")]),
        _chunk(tool_calls=[_call(name="up_", arguments='{"q":"')]),
        _chunk(
            tool_calls=[_call(call_id="call_lookup", name="order", arguments='1"}')],
            finish_reason="tool_calls",
        ),
    ]
    chunks, exc = await _drive(_client(completions), tools=TOOL_SCHEMA)

    assert exc is None
    call = _done(chunks).tool_calls[0]
    assert call.id == "call_lookup"
    assert call.name == "lookup_order"
    assert call.arguments_raw == '{"q":"1"}'
    assert call.arguments == {"q": "1"}


async def test_missing_index_fails_closed() -> None:
    completions = _Completions()
    completions.chunks = [
        _chunk(
            tool_calls=[
                _call(
                    call_id="call_ok",
                    name="lookup",
                    arguments=f'{{"token":"{SECRET}"}}',
                )
            ]
        ),
        _chunk(tool_calls=[_call(None, call_id="call_lost", name="other", arguments="{}")]),
    ]
    chunks, exc = await _drive(_client(completions), tools=TOOL_SCHEMA)
    _assert_closed(chunks, exc, "缺少 index")


async def test_same_index_conflicting_id_fails_closed() -> None:
    completions = _Completions()
    completions.chunks = [
        _chunk(
            tool_calls=[
                _call(
                    call_id="call_a",
                    name="lookup",
                    arguments=f'{{"token":"{SECRET}"}}',
                )
            ]
        ),
        _chunk(tool_calls=[_call(call_id="call_b", name="lookup", arguments="{}")]),
    ]
    chunks, exc = await _drive(_client(completions), tools=TOOL_SCHEMA)
    _assert_closed(chunks, exc, "不同的 id")


async def test_duplicate_id_across_indexes_is_not_merged() -> None:
    completions = _Completions()
    completions.chunks = [
        _chunk(tool_calls=[_call(0, call_id="call_same", name="one", arguments="{}")]),
        _chunk(
            tool_calls=[
                _call(
                    1,
                    call_id="call_same",
                    name="two",
                    arguments=f'{{"token":"{SECRET}"}}',
                )
            ]
        ),
    ]
    chunks, exc = await _drive(_client(completions), tools=TOOL_SCHEMA)
    _assert_closed(chunks, exc, "重复 id")


async def test_invalid_json_is_not_executable() -> None:
    completions = _Completions()
    completions.chunks = [
        _chunk(content="先看"),
        _chunk(
            tool_calls=[
                _call(
                    call_id="call_bad",
                    name="lookup",
                    arguments=f'{{"token": {SECRET}',
                )
            ]
        ),
    ]
    chunks, exc = await _drive(_client(completions), tools=TOOL_SCHEMA)

    assert [chunk.delta for chunk in chunks] == ["先看"]
    _assert_closed(chunks, exc, "不是合法 JSON")


async def test_non_object_json_is_not_executable() -> None:
    completions = _Completions()
    completions.chunks = [
        _chunk(
            tool_calls=[
                _call(
                    call_id="call_list",
                    name="lookup",
                    arguments=f'["{SECRET}"]',
                )
            ]
        )
    ]
    chunks, exc = await _drive(_client(completions), tools=TOOL_SCHEMA)
    _assert_closed(chunks, exc, "JSON 对象")


async def test_empty_tool_name_is_not_executable() -> None:
    completions = _Completions()
    completions.chunks = [
        _chunk(
            tool_calls=[
                _call(
                    call_id="call_blank",
                    name="",
                    arguments=f'{{"token":"{SECRET}"}}',
                )
            ]
        )
    ]
    chunks, exc = await _drive(_client(completions), tools=TOOL_SCHEMA)
    _assert_closed(chunks, exc, "工具名为空")


async def test_missing_function_is_not_executable() -> None:
    completions = _Completions()
    completions.chunks = [
        _chunk(tool_calls=[_call(call_id="call_nofn", include_function=False)])
    ]
    chunks, exc = await _drive(_client(completions), tools=TOOL_SCHEMA)
    _assert_closed(chunks, exc, "缺少 function")


async def test_missing_id_is_not_fabricated() -> None:
    completions = _Completions()
    completions.chunks = [
        _chunk(tool_calls=[_call(name="lookup", arguments=f'{{"token":"{SECRET}"}}')])
    ]
    chunks, exc = await _drive(_client(completions), tools=TOOL_SCHEMA)
    _assert_closed(chunks, exc, "缺少 id")


async def test_empty_argument_string_is_empty_object() -> None:
    completions = _Completions()
    completions.chunks = [
        _chunk(
            tool_calls=[_call(call_id="call_empty", name="ping", arguments="")],
            finish_reason="tool_calls",
        )
    ]
    chunks, exc = await _drive(_client(completions), tools=TOOL_SCHEMA)

    assert exc is None
    call = _done(chunks).tool_calls[0]
    assert call.arguments_raw == "{}"
    assert call.arguments == {}


async def test_whitespace_arguments_are_not_coerced() -> None:
    completions = _Completions()
    completions.chunks = [
        _chunk(tool_calls=[_call(call_id="call_ws", name="ping", arguments="  ")])
    ]
    chunks, exc = await _drive(_client(completions), tools=TOOL_SCHEMA)
    _assert_closed(chunks, exc, "不是合法 JSON")


async def test_create_exception_propagates() -> None:
    completions = _Completions()
    completions.create_error = _ProviderFailure("provider down")
    chunks, exc = await _drive(_client(completions), tools=TOOL_SCHEMA)

    assert chunks == []
    assert isinstance(exc, _ProviderFailure)
    assert not isinstance(exc, LLMProtocolError)


async def test_stream_iteration_exception_does_not_emit_done() -> None:
    completions = _Completions()
    completions.fail_after = 1
    completions.iter_error = _StreamFailure("stream broke")
    completions.chunks = [
        _chunk(content="keep"),
        _chunk(
            tool_calls=[_call(call_id="call_ok", name="lookup", arguments="{}")],
            finish_reason="tool_calls",
        ),
    ]
    chunks, exc = await _drive(_client(completions), tools=TOOL_SCHEMA)

    assert [chunk.delta for chunk in chunks] == ["keep"]
    assert all(chunk.type != "done" for chunk in chunks)
    assert isinstance(exc, _StreamFailure)
    assert SECRET not in str(exc)
    assert API_KEY not in str(exc)


async def test_absent_or_empty_tools_are_omitted() -> None:
    completions = _Completions()
    completions.chunks = [_chunk(content="ok", finish_reason="stop")]
    client = _client(completions)

    none_chunks, none_exc = await _drive(client, tools=None)
    empty_chunks, empty_exc = await _drive(client, tools=[])
    present_chunks, present_exc = await _drive(client, tools=TOOL_SCHEMA)

    assert none_exc is None and empty_exc is None and present_exc is None
    assert _done(none_chunks).content == "ok"
    assert _done(empty_chunks).tool_calls == []
    assert _done(present_chunks).tool_calls == []
    assert "tools" not in completions.calls[0]
    assert "tools" not in completions.calls[1]
    assert completions.calls[2]["tools"] == TOOL_SCHEMA
    assert "tool_choice" not in completions.calls[0]
    assert "tool_choice" not in completions.calls[1]


async def test_enable_thinking_toggle_and_base_url_normalization() -> None:
    completions = _Completions()
    completions.chunks = [_chunk(content="ok", finish_reason="stop")]

    default_client = _client(completions)
    _, exc1 = await _drive(default_client, tools=None)
    assert exc1 is None
    assert "extra_body" not in completions.calls[0]

    no_think_client = LLMClient(
        api_key=API_KEY,
        base_url="https://api.siliconflow.cn/v1/chat/completions",
        model="Qwen/Qwen3-8B",
        enable_thinking=False,
    )
    assert no_think_client.base_url == "https://api.siliconflow.cn/v1"
    no_think_client._client = _FakeOpenAI(completions)  # type: ignore[assignment]
    _, exc2 = await _drive(no_think_client, tools=None)
    assert exc2 is None
    assert completions.calls[1]["extra_body"] == {"enable_thinking": False}
