import type { OperationsView } from "./types";

export type StreamHandlers = {
  onTool: (name: string, phase: "call" | "result", ok?: boolean) => void;
  onAnswer: (text: string) => void;
  onOperations: (view: OperationsView) => void;
  onError: (message: string) => void;
};

const base = () => (import.meta.env.VITE_API_BASE || "").replace(/\/$/, "");

export async function streamQuestion(
  sessionId: string,
  message: string,
  token: string,
  handlers: StreamHandlers,
  signal: AbortSignal,
): Promise<void> {
  const response = await fetch(`${base()}/api/v1/chat`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ session_id: sessionId, message }),
    signal,
  });
  if (!response.ok || !response.body) {
    throw new Error(response.status === 401 ? "访问令牌无效" : `请求失败（${response.status}）`);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let deltas = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop() ?? "";
    for (const block of blocks) {
      deltas = consumeFrame(block, handlers, deltas);
    }
  }
  if (buffer.trim()) consumeFrame(buffer, handlers, deltas);
}

function consumeFrame(block: string, handlers: StreamHandlers, deltas: string): string {
  let event = "message";
  let data = "";
  for (const line of block.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) data += line.slice(5).trim();
  }
  if (!data) return deltas;
  const payload = JSON.parse(data) as {
    type?: string;
    data?: Record<string, unknown>;
  };
  if (event === "operations") {
    handlers.onOperations(payload.data as OperationsView);
    return deltas;
  }
  const body = payload.data ?? {};
  if (event === "tool_call") {
    handlers.onTool(String(body.tool_name ?? "tool"), "call");
  } else if (event === "tool_result") {
    handlers.onTool(String(body.tool_name ?? "tool"), "result", Boolean(body.ok));
  } else if (event === "text_delta") {
    deltas += String(body.delta ?? "");
    handlers.onAnswer(deltas);
  } else if (event === "text_done") {
    deltas = "";
    handlers.onAnswer(String(body.content ?? ""));
  } else if (event === "error") {
    handlers.onError(`请求失败（${String(body.code ?? "error")}）`);
  }
  return deltas;
}
