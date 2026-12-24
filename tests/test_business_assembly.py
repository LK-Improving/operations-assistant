from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import httpx
import pytest

import cli
from config.settings import Settings
from core.context import AgentState, RuntimeContext
from core.engine import END, EngineRuntime, StateGraph
from core.events import AgentEvent, EventType
from core.llm import LLMClient, LLMResponse, LLMStreamChunk
from core.registry import ToolRegistry
from domain.bootstrap import BusinessAssembly, build_business_assembly
from domain.mock_llm import operations_mock_handler
from domain.tools.metrics import register_metrics_tools
from server.app import create_app
from tests.metrics_helpers import create_seeded_metrics_service

GRAPH_NAME = "custom_business_agent"
MARKER = "custom-business-executed"


async def _custom_reply(
    state: AgentState,
    ctx: RuntimeContext,
    _runtime: EngineRuntime,
) -> AsyncIterator[AgentEvent]:
    state.final_answer = MARKER
    state.add_assistant_message(MARKER)
    yield AgentEvent(
        type=EventType.TEXT_DELTA,
        data={"delta": MARKER},
        trace_id=ctx.trace_id,
        session_id=ctx.session_id,
        node="custom_reply",
    )
    yield AgentEvent(
        type=EventType.TEXT_DONE,
        data={"content": MARKER},
        trace_id=ctx.trace_id,
        session_id=ctx.session_id,
        node="custom_reply",
    )


def _custom_assembly(*, mock_mode: bool = False) -> BusinessAssembly:
    del mock_mode
    graph = (
        StateGraph(GRAPH_NAME)
        .add_node("custom_reply", _custom_reply)
        .set_entry_point("custom_reply")
        .add_edge("custom_reply", END)
        .compile()
    )
    return BusinessAssembly(
        graph=graph,
        fallback_prompt_name="custom_fallback",
        mock_handler=None,
    )


def test_default_assembly_keeps_operations_contract() -> None:
    plain = build_business_assembly(mock_mode=False)
    mocked = build_business_assembly(mock_mode=True)

    assert plain.graph.name == "operations_assistant"
    assert set(plain.graph.nodes) == {"operations_agent"}
    assert plain.fallback_prompt_name == "assistant"
    assert plain.mock_handler is None
    assert mocked.graph.name == "operations_assistant"
    assert mocked.fallback_prompt_name == "assistant"
    assert mocked.mock_handler is operations_mock_handler
    assert "get_metrics" not in inspect.getsource(LLMClient._stream_mock)
    assert "refund_order" not in inspect.getsource(LLMClient._stream_mock)


@pytest.mark.asyncio
async def test_operations_tool_registration_stays_idempotent(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'idem.db').as_posix()}"
    db, metrics_svc = await create_seeded_metrics_service(db_url)
    try:
        reg = ToolRegistry()
        register_metrics_tools(reg, metrics_svc)
        before = [item["name"] for item in reg.list_tools()]
        register_metrics_tools(reg, metrics_svc)
        after = [item["name"] for item in reg.list_tools()]

        assert before == after
        assert before.count("get_metrics") == 1
        assert before.count("get_channel_metrics") == 1
        assert not {"lookup_order", "refund_order"}.intersection(before)
    finally:
        await db.dispose()


def test_mock_mode_override_does_not_replace_external_client(jwt_settings: Settings) -> None:
    disabled = create_app(jwt_settings, mock_mode=False)
    assert disabled.state.container.llm.mock_mode is False
    assert disabled.state.container.llm._mock_handler is None
    assert disabled.state.container.engine.graph.name == "operations_assistant"

    inherited = create_app(jwt_settings)
    assert inherited.state.container.llm.mock_mode is True
    assert inherited.state.container.llm._mock_handler is operations_mock_handler

    forced = create_app(
        jwt_settings.model_copy(update={"llm_mock_mode": False}),
        mock_mode=True,
    )
    assert forced.state.container.llm.mock_mode is True
    assert forced.state.container.llm._mock_handler is operations_mock_handler

    async def external_handler(
        messages: list[dict[str, object]],
        tools: list[dict[str, object]] | None,
    ) -> AsyncIterator[LLMStreamChunk]:
        del messages, tools
        yield LLMStreamChunk(
            type="done",
            response=LLMResponse(content="external-unused", model="mock-llm"),
        )

    external = LLMClient(mock_mode=True, mock_handler=external_handler)
    wrapped = create_app(jwt_settings, mock_mode=False, llm_client=external)
    assert wrapped.state.container.llm is external
    assert external.mock_mode is True
    assert external._mock_handler is external_handler
    assert wrapped.state.container.engine.fallback_prompt_name == "assistant"


@pytest.mark.asyncio
async def test_metrics_mock_respects_visibility_and_fallback() -> None:
    llm = LLMClient(mock_mode=True, mock_handler=operations_mock_handler)
    hidden = await llm.achat([{"role": "user", "content": "昨日运营指标"}])
    assert hidden.tool_calls == []
    assert "无法使用" in hidden.content

    summary = await llm.achat(
        [
            {"role": "system", "content": "已达到最大步数 max_steps，禁止调用任何工具"},
            {"role": "user", "content": "继续"},
        ],
    )
    assert summary.tool_calls == []
    assert "步数上限" in summary.content


@pytest.mark.asyncio
async def test_metrics_schema_permissions_and_values(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'perm.db').as_posix()}"
    db, metrics_svc = await create_seeded_metrics_service(db_url)
    try:
        reg = ToolRegistry()
        register_metrics_tools(reg, metrics_svc)
        spec = reg.get_tool("get_metrics")
        assert spec is not None and not spec.requires_approval
        assert "read" in spec.tags
        guest = RuntimeContext(tenant_id="tenant-a")
        params = reg.get_openai_tools(guest)[0]["function"]["parameters"]
        assert "ctx" not in params["properties"]
        assert "day" in params["properties"]
        outsider = RuntimeContext(tenant_id="tenant-a", roles=("external",))
        assert reg.get_openai_tools(outsider) == []
        denied = await reg.execute_tool(
            "get_metrics", {"day": "昨天", "ctx": {"roles": ["admin"]}}, outsider
        )
        assert denied.permission_denied
        invalid = await reg.execute_tool("get_metrics", {"day": "上周"}, guest)
        assert not invalid.ok
        result = await reg.execute_tool("get_metrics", {"day": "昨天"}, guest)
        assert result.ok
        payload = json.loads(result.content)
        assert payload["found"] is True
        assert payload["source"] == "SQLite"
        assert payload["day"] == "昨天"
        assert payload["visitors"] == 12400
        assert payload["paying_buyers"] == 620
        assert payload["gmv_yuan"] == 118500
        assert payload["net_gmv_yuan"] == 110000
        assert payload["conversion_pct"] == 5.0
        assert payload["previous_day"] == "前天"
        assert payload["gmv_change_pct"] == 8.15
        assert payload["conversion_change_pp"] == 0.04
        missing = json.loads(
            (await reg.execute_tool("get_metrics", {"day": "2020-01-01"}, guest)).content
        )
        assert missing["found"] is False
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_metrics_chat(
    jwt_settings: Settings,
    sign_token: Callable[..., str],
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'chat.db').as_posix()}"
    db, metrics_svc = await create_seeded_metrics_service(db_url)
    app = create_app(jwt_settings, mock_mode=True, metrics_service=metrics_svc)
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"Authorization": f"Bearer {sign_token()}"},
            ) as client,
        ):
            for text, expected, call_count in [
                ("你好", "运营助手", 0),
                ("帮我修改GMV", "只读", 0),
                ("上周的运营指标", "仅支持", 0),
                ("查询运营指标", "上升0.04个百分点", 1),
                ("今天的支付转化率呢", "下降0.5个百分点", 1),
            ]:
                response = await client.post("/api/v1/chat/sync", json={"message": text})
                assert response.status_code == 200
                body = response.json()
                assert body["status"] == "completed"
                assert expected in body["answer"]
                assert "```json" not in body["answer"]
                saved = await app.state.container.checkpoint_store.get_latest_checkpoint(
                    body["session_id"]
                )
                assert saved is not None
                results = [m for m in saved.state.messages if m["role"] == "tool"]
                assert len(results) == call_count
                if call_count:
                    payload = json.loads(results[0]["content"])
                    assert payload["source"] == "SQLite"
                    assert payload["day"] == ("今天" if "今天" in text else "昨天")
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_server_executes_replaced_business_graph(
    jwt_settings: Settings,
    sign_token: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[bool] = []

    def factory(*, mock_mode: bool = False) -> BusinessAssembly:
        calls.append(mock_mode)
        return _custom_assembly(mock_mode=mock_mode)

    monkeypatch.setattr(sys.modules["server.app"], "build_business_assembly", factory)
    app = create_app(jwt_settings, mock_mode=False)
    assert calls == [False]
    assert app.state.container.llm.mock_mode is False
    assert app.state.container.llm._mock_handler is None
    assert app.state.container.engine.graph.name == GRAPH_NAME
    assert app.state.container.engine.fallback_prompt_name == "custom_fallback"

    headers = {"Authorization": f"Bearer {sign_token()}"}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client,
    ):
        response = await client.post(
            "/api/v1/chat/sync",
            headers=headers,
            json={"message": "hello"},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "completed"
    assert body["answer"] == MARKER
    saved = await app.state.container.checkpoint_store.get_latest_checkpoint(body["session_id"])
    assert saved is not None
    assert saved.graph_name == GRAPH_NAME
    assert saved.state.final_answer == MARKER


def _isolated_cli_settings() -> Settings:
    return Settings(
        _env_file=None,
        llm_mock_mode=False,
        tracing_enabled=False,
        enabled_extensions="fakeext",
        app_env="test",
        checkpoint_backend="memory",
    )


async def _run_cli(
    monkeypatch: pytest.MonkeyPatch,
    script: list[str],
    calls: list[bool],
    shutdowns: list[str],
    *,
    error: Exception | None = None,
) -> None:
    def factory(*, mock_mode: bool = False) -> BusinessAssembly:
        calls.append(mock_mode)
        return _custom_assembly(mock_mode=mock_mode)

    class _Manager:
        def __init__(self) -> None:
            self.context = type(
                "ExtensionContext",
                (),
                {"before_run_hooks": [], "after_run_hooks": []},
            )()

        async def startup(self) -> None:
            return None

        async def shutdown(self) -> None:
            shutdowns.append("shutdown")

    pending = list(script)

    def fake_input(_prompt: str = "") -> str:
        if pending:
            return pending.pop(0)
        if error is not None:
            raise error
        raise EOFError

    monkeypatch.setattr(cli, "build_business_assembly", factory)
    monkeypatch.setattr(cli, "get_settings", _isolated_cli_settings)
    monkeypatch.setattr(
        "extensions.loader.load_enabled_extensions",
        lambda *_args, **_kwargs: _Manager(),
    )
    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setattr("sys.argv", ["cli.py"])
    await cli.main()


@pytest.mark.asyncio
async def test_cli_executes_replaced_business_graph(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[bool] = []
    shutdowns: list[str] = []
    await _run_cli(monkeypatch, ["hello custom"], calls, shutdowns)
    output = capsys.readouterr().out
    assert calls == [False]
    assert shutdowns == ["shutdown"]
    assert f"graph={GRAPH_NAME}" in output
    assert MARKER in output


@pytest.mark.asyncio
async def test_cli_shutdown_on_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[bool] = []
    shutdowns: list[str] = []
    await _run_cli(monkeypatch, ["/exit"], calls, shutdowns)
    assert calls == [False]
    assert shutdowns == ["shutdown"]


@pytest.mark.asyncio
async def test_cli_shutdown_when_loop_raises(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[bool] = []
    shutdowns: list[str] = []
    with pytest.raises(RuntimeError, match="cli-loop-boom"):
        await _run_cli(
            monkeypatch,
            ["hello custom"],
            calls,
            shutdowns,
            error=RuntimeError("cli-loop-boom"),
        )
    output = capsys.readouterr().out
    assert calls == [False]
    assert shutdowns == ["shutdown"]
    assert f"graph={GRAPH_NAME}" in output
    assert MARKER in output


def _run_isolated(code: str) -> subprocess.CompletedProcess[str]:
    project_root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(project_root) + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=project_root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_importing_bootstrap_does_not_register_operations_business() -> None:
    result = _run_isolated(
        "\n".join(
            [
                "import sys",
                "import domain.bootstrap",
                "from core.registry import registry",
                "names = [item['name'] for item in registry.list_tools()]",
                "assert 'get_metrics' not in names, names",
                "assert 'refund_order' not in names, names",
                "assert 'domain.graphs' not in sys.modules",
                "assert 'domain.graphs.operations' not in sys.modules",
                "assert 'domain.tools.metrics' not in sys.modules",
            ]
        )
    )
    assert result.returncode == 0, result.stderr


def test_default_assembly_does_not_register_hardcoded_tools() -> None:
    result = _run_isolated(
        "\n".join(
            [
                "import domain.bootstrap",
                "from core.registry import registry",
                "from domain.mock_llm import operations_mock_handler",
                "first = domain.bootstrap.build_business_assembly(mock_mode=False)",
                "second = domain.bootstrap.build_business_assembly(mock_mode=True)",
                "names = [item['name'] for item in registry.list_tools()]",
                "assert names == [], names",
                "assert first.graph.name == 'operations_assistant'",
                "assert set(first.graph.nodes) == {'operations_agent'}",
                "assert second.graph.name == first.graph.name",
                "assert first.mock_handler is None",
                "assert second.mock_handler is operations_mock_handler",
            ]
        )
    )
    assert result.returncode == 0, result.stderr
