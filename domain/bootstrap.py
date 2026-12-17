from __future__ import annotations

from dataclasses import dataclass

from core.engine import CompiledGraph
from core.llm import MockLLMHandler
from domain.mock_llm import operations_mock_handler


@dataclass(frozen=True)
class BusinessAssembly:
    """CLI 与 Server 共用的业务装配结果。"""

    graph: CompiledGraph
    fallback_prompt_name: str
    mock_handler: MockLLMHandler | None = None


def build_business_assembly(*, mock_mode: bool = False) -> BusinessAssembly:
    import domain.tools  # noqa: F401 仅在装配时注册业务工具
    from domain.graphs import build_operations_graph

    return BusinessAssembly(
        graph=build_operations_graph(),
        fallback_prompt_name="assistant",
        mock_handler=operations_mock_handler if mock_mode else None,
    )
