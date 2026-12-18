import { useMemo, useState, type FormEvent } from "react";
import { streamQuestion } from "./api";
import { emptyView, type ConversionView, type OperationsView } from "./types";

type Turn = { role: "user" | "assistant"; text: string };

const TOKEN_KEY = "ops-auth-token";

export function App() {
  const [sessionId, setSessionId] = useState(() => crypto.randomUUID());
  const [token, setToken] = useState(
    () => sessionStorage.getItem(TOKEN_KEY) || import.meta.env.VITE_AUTH_TOKEN || "",
  );
  const [draft, setDraft] = useState("昨天的运营数据怎么样？");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [progress, setProgress] = useState<string[]>([]);
  const [view, setView] = useState<OperationsView>(emptyView);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const conversion = view.conversion;

  async function ask(event: FormEvent) {
    event.preventDefault();
    const message = draft.trim();
    if (!message || busy) return;
    if (!token.trim()) {
      setNotice("请先填写本地访问令牌。令牌只发给本机 API，不会发送给模型供应商。");
      return;
    }
    sessionStorage.setItem(TOKEN_KEY, token.trim());
    setBusy(true);
    setNotice("");
    setProgress([]);
    setDraft("");
    setTurns((items) => [...items, { role: "user", text: message }, { role: "assistant", text: "" }]);
    const controller = new AbortController();
    try {
      await streamQuestion(
        sessionId,
        message,
        token.trim(),
        {
          onTool: (name, phase, ok) => {
            const line = phase === "call" ? `正在查询 ${name}` : ok ? `已收到 ${name} 回执` : `${name} 回执失败`;
            setProgress((items) => [...items, line]);
          },
          onAnswer: (text) => {
            setTurns((items) => {
              const next = [...items];
              next[next.length - 1] = { role: "assistant", text };
              return next;
            });
          },
          onOperations: setView,
          onError: setNotice,
        },
        controller.signal,
      );
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      setNotice(error instanceof Error ? error.message : "连接中断，请重试。");
    } finally {
      setBusy(false);
    }
  }

  function newSession() {
    setSessionId(crypto.randomUUID());
    setTurns([]);
    setProgress([]);
    setView(emptyView);
    setNotice("");
    setDraft("");
  }

  return (
    <div className="app">
      <header>
        <div>
          <p className="eyebrow">Operations</p>
          <h1>运营分析工作台</h1>
        </div>
        <div className="header-actions">
          <span className="badge">{view.source || "本地模拟数据"}</span>
          <button type="button" onClick={newSession} disabled={busy}>
            新建会话
          </button>
        </div>
      </header>
      {notice ? <p className="notice">{notice}</p> : null}
      <main>
        <section className="chat">
          <div className="token-row">
            <label htmlFor="token">访问令牌</label>
            <input
              id="token"
              type="password"
              autoComplete="off"
              value={token}
              onChange={(event) => setToken(event.target.value)}
              placeholder="本地 Bearer token"
            />
          </div>
          <div className="transcript">
            {turns.length === 0 ? <p className="muted">输入问题后，这里只展示经过证据约束的回答。</p> : null}
            {turns.map((turn, index) => (
              <article key={`${turn.role}-${index}`} className={turn.role}>
                <span>{turn.role === "user" ? "你" : "助手"}</span>
                <p>{turn.text || (busy ? "正在整理已验证结果…" : "")}</p>
              </article>
            ))}
            {progress.length > 0 ? (
              <ul className="progress">
                {progress.map((line, index) => (
                  <li key={`${line}-${index}`}>{line}</li>
                ))}
              </ul>
            ) : null}
          </div>
          <form onSubmit={ask}>
            <textarea
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              rows={3}
              placeholder="例如：为什么今天转化率下降？"
            />
            <button type="submit" disabled={busy}>
              {busy ? "分析中" : "发送"}
            </button>
          </form>
        </section>
        <aside>
          <section>
            <h2>整体指标</h2>
            {view.metrics.length === 0 ? (
              <p className="muted">还没有已验证的指标回执。</p>
            ) : (
              <div className="cards">
                {view.metrics.map((metric) => (
                  <article key={metric.day}>
                    <header>
                      <strong>{metric.day}</strong>
                      <span>{metric.source}</span>
                    </header>
                    <dl>
                      <div>
                        <dt>UV</dt>
                        <dd>{metric.visitors.toLocaleString("zh-CN")}</dd>
                      </div>
                      <div>
                        <dt>支付买家</dt>
                        <dd>{metric.paying_buyers.toLocaleString("zh-CN")}</dd>
                      </div>
                      <div>
                        <dt>GMV</dt>
                        <dd>{metric.gmv_yuan.toLocaleString("zh-CN")} 元</dd>
                      </div>
                      <div>
                        <dt>转化率</dt>
                        <dd>{metric.conversion_pct}%</dd>
                      </div>
                    </dl>
                  </article>
                ))}
              </div>
            )}
          </section>
          <Contribution conversion={conversion} />
        </aside>
      </main>
    </div>
  );
}

function Contribution({ conversion }: { conversion: ConversionView }) {
  const rows = useMemo(
    () => [
      ["流量占比效应", conversion.mix_effect, conversion.mix_effect_label],
      ["渠道转化率效应", conversion.rate_effect, conversion.rate_effect_label],
      ["交叉项", conversion.interaction, conversion.interaction_label],
    ],
    [conversion],
  );
  const scale = Math.max(...rows.map((row) => Math.abs(Number(row[1] ?? 0))), 0.0001);

  return (
    <section>
      <h2>转化率贡献</h2>
      {conversion.status === "not_requested" ? <p className="muted">当前问题未请求转化率分解。</p> : null}
      {conversion.status === "insufficient" ? <p className="warn">{conversion.message}</p> : null}
      {conversion.status === "ok" ? (
        <>
          <p className="compare">
            {conversion.current_day} 对比 {conversion.baseline_day} · 整体变化 {conversion.overall_change_label}
          </p>
          <ul className="bars">
            {rows.map(([name, value, label]) => {
              const numeric = Number(value ?? 0);
              const width = `${Math.max(8, (Math.abs(numeric) / scale) * 100)}%`;
              return (
                <li key={String(name)}>
                  <div>
                    <span>{name}</span>
                    <strong className={numeric < 0 ? "down" : numeric > 0 ? "up" : ""}>{label}</strong>
                  </div>
                  <div className="track">
                    <i className={numeric < 0 ? "down" : "up"} style={{ width }} />
                  </div>
                </li>
              );
            })}
          </ul>
          <p className="muted">来源：{conversion.source || "本地模拟数据"}。效应由服务端计算，页面不重新分解。</p>
        </>
      ) : null}
    </section>
  );
}
