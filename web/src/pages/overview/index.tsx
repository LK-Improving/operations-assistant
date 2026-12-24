import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  ArrowRight,
  BookOpen,
  Database,
  MessageSquare,
  RefreshCw,
  Search,
  Settings,
} from 'lucide-react';
import { Link } from 'umi';
import { TrendLineChart, type TrendMetricKey } from '@/components/TrendLineChart';
import { BreakdownBarsBlock } from '@/components/ui-blocks';
import { useWorkbench } from '@/context/WorkbenchContext';
import {
  ApiHttpError,
  fetchKnowledgeStats,
  fetchMetricsChannels,
  fetchMetricsOverview,
  fetchMetricsTrend,
} from '@/services/api';
import {
  QUICK_DATE_PRESETS,
  getShanghaiDateString,
  isIsoDate,
  resolveQuickDateValue,
} from '@/services/dates';
import { buildBreakdownBarsBlock } from '@/services/messageParser';
import {
  emptyOperationsView,
  type ChannelBreakdownResponse,
  type KnowledgeStatsResponse,
  type MetricsOverviewResponse,
  type MetricsTrendResponse,
} from '@/types/protocol';

const TREND_TABS: Array<{ key: TrendMetricKey; label: string }> = [
  { key: 'net_gmv_yuan', label: '净成交 GMV' },
  { key: 'gmv_yuan', label: 'GMV' },
  { key: 'visitors', label: '访客数' },
  { key: 'conversion_pct', label: '支付转化率' },
];

function formatDeltaBadge(
  value: number | null | undefined,
  unit: '%' | 'pp',
): { label: string; toneClass: string } | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null;
  const rounded = Number(value.toFixed(2));
  if (rounded === 0) {
    return {
      label: `0${unit}`,
      toneClass: 'bg-surface-subtle text-on-surface-muted',
    };
  }
  const arrow = rounded > 0 ? '↑' : '↓';
  return {
    label: `${arrow}${Math.abs(rounded)}${unit}`,
    toneClass:
      rounded > 0
        ? 'bg-success-container text-on-success-container'
        : 'bg-error-container text-error',
  };
}

function formatMoney(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
  return `¥${value.toLocaleString('zh-CN', { maximumFractionDigits: 2 })}`;
}

export default function OverviewPage() {
  const { connection, goToLogin, dataSourceStatus, refreshDataSourceStatus } = useWorkbench();
  const hasToken = Boolean(connection.token.trim());

  const [todayAnchor, setTodayAnchor] = useState<string>(() => getShanghaiDateString(0));
  const [selectedDate, setSelectedDate] = useState<string>(() => getShanghaiDateString(-1));
  const [trendDays, setTrendDays] = useState<7 | 30>(30);
  const [metricTab, setMetricTab] = useState<TrendMetricKey>('net_gmv_yuan');

  const quickDates = useMemo(
    () =>
      QUICK_DATE_PRESETS.map((preset) => ({
        ...preset,
        value: resolveQuickDateValue(preset, todayAnchor),
      })),
    [todayAnchor],
  );

  const [overview, setOverview] = useState<MetricsOverviewResponse | null>(null);
  const [trend, setTrend] = useState<MetricsTrendResponse | null>(null);
  const [channels, setChannels] = useState<ChannelBreakdownResponse | null>(null);
  const [kbStats, setKbStats] = useState<KnowledgeStatsResponse | null>(null);
  const [kbError, setKbError] = useState<string | null>(null);

  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    if (!hasToken) {
      setOverview(null);
      setTrend(null);
      setChannels(null);
      setKbStats(null);
      setError(null);
      setKbError(null);
      return;
    }
    const currentToday = getShanghaiDateString(0);
    setTodayAnchor((prev) => (prev === currentToday ? prev : currentToday));
    const opts = { apiBase: connection.apiBase, token: connection.token };
    setLoading(true);
    setError(null);
    setKbError(null);

    try {
      const [ov, tr, ch] = await Promise.all([
        fetchMetricsOverview(opts, selectedDate),
        fetchMetricsTrend(opts, { days: trendDays }),
        fetchMetricsChannels(opts, { date: selectedDate }),
      ]);
      setOverview(ov);
      setTrend(tr);
      setChannels(ch);
      void refreshDataSourceStatus();
    } catch (err) {
      setOverview(null);
      setTrend(null);
      setChannels(null);
      setError(err instanceof Error ? err.message : '加载运营指标失败，请检查后端服务。');
    }

    try {
      const stats = await fetchKnowledgeStats(opts);
      setKbStats(stats);
    } catch (err) {
      setKbStats(null);
      if (err instanceof ApiHttpError && err.status === 503) {
        setKbError('知识库服务未启用（ENABLED_EXTENSIONS 需包含 rag）');
      } else {
        setKbError(err instanceof Error ? err.message : '知识库统计加载失败');
      }
    } finally {
      setLoading(false);
    }
  }, [connection.apiBase, connection.token, hasToken, refreshDataSourceStatus, selectedDate, trendDays]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const breakdownBlock = useMemo(() => {
    if (!channels?.conversion_analysis) return null;
    return buildBreakdownBarsBlock({
      ...emptyOperationsView,
      source: channels.source,
      conversion: channels.conversion_analysis,
    });
  }, [channels]);

  const kpiCards = useMemo(() => {
    if (!overview?.found) return [];
    const totalDeduction =
      (overview.cancelled_yuan ?? 0) +
      (overview.test_order_yuan ?? 0) +
      (overview.refund_yuan ?? 0);
    return [
      {
        key: 'uv',
        label: '访客数 (UV)',
        value: overview.visitors !== null ? overview.visitors.toLocaleString('zh-CN') : '—',
        delta: formatDeltaBadge(overview.visitors_change_pct, '%'),
        hint: overview.previous_date ? `对比 ${overview.previous_date}` : '暂无前一日基线',
      },
      {
        key: 'buyers',
        label: '支付买家',
        value: overview.paying_buyers !== null ? overview.paying_buyers.toLocaleString('zh-CN') : '—',
        delta: formatDeltaBadge(overview.buyers_change_pct, '%'),
        hint: overview.paid_orders !== null ? `有效订单 ${overview.paid_orders} 笔` : '已剔除取消/测试单',
      },
      {
        key: 'gmv',
        label: 'GMV',
        value: formatMoney(overview.gmv_yuan),
        delta: formatDeltaBadge(overview.gmv_change_pct, '%'),
        hint:
          overview.yoy_gmv_change_pct !== null
            ? `同比 ${overview.yoy_gmv_change_pct > 0 ? '+' : ''}${overview.yoy_gmv_change_pct}%`
            : '暂无去年同期基线',
      },
      {
        key: 'net_gmv',
        label: '净成交 GMV',
        value: formatMoney(overview.net_gmv_yuan),
        delta: formatDeltaBadge(overview.net_gmv_change_pct, '%'),
        hint: `扣减 ¥${totalDeduction.toLocaleString('zh-CN', { maximumFractionDigits: 2 })}`,
      },
      {
        key: 'cvr',
        label: '支付转化率',
        value:
          overview.conversion_pct !== null ? `${Number(overview.conversion_pct.toFixed(2))}%` : '—',
        delta: formatDeltaBadge(overview.conversion_change_pp, 'pp'),
        hint: overview.previous_date ? `环比 ${overview.previous_date}` : '暂无前一日基线',
      },
    ];
  }, [overview]);

  return (
    <div className="flex-1 min-h-0 overflow-y-auto p-2xl bg-canvas-bg">
      <div style={{ maxWidth: '1040px' }} className="w-full mx-auto flex flex-col gap-xl">
        {/* 顶部控制栏 */}
        <section className="bg-surface border border-border-subtle rounded-md shadow-sm p-xl flex flex-wrap items-center justify-between gap-md">
          <div>
            <div className="flex items-center gap-sm flex-wrap">
              <h1 className="m-0 font-headline text-headline-lg text-on-surface">运营分析概览</h1>
              {dataSourceStatus ? (
                <span className="inline-flex items-center gap-xs px-sm py-0.5 rounded-full bg-primary-container text-on-primary-container font-label text-label-sm">
                  <Database className="w-3.5 h-3.5" aria-hidden="true" />
                  {dataSourceStatus.label}
                  {dataSourceStatus.latest_metric_date
                    ? ` · 最新 ${dataSourceStatus.latest_metric_date}`
                    : ''}
                </span>
              ) : null}
            </div>
            <p className="m-0 mt-xs font-body text-body-sm text-on-surface-muted">
              直连数据库运营指标与知识库统计（不依赖对话缓存）；净成交与区间转化率严格按服务端 Decimal 口径核算。
            </p>
          </div>

          <div className="flex items-center gap-sm flex-wrap">
            {quickDates.map((item) => {
              const isActive = selectedDate === item.value;
              return (
                <button
                  key={item.label}
                  type="button"
                  aria-pressed={isActive}
                  title={item.value}
                  onClick={() => {
                    const currentToday = getShanghaiDateString(0);
                    setTodayAnchor((prev) => (prev === currentToday ? prev : currentToday));
                    setSelectedDate(resolveQuickDateValue(item, currentToday));
                  }}
                  className={`px-md py-xs rounded border font-label text-label-md transition-colors duration-state-change ${
                    isActive
                      ? 'bg-primary text-on-primary border-primary'
                      : 'bg-surface text-on-surface-muted border-border-subtle hover:bg-surface-subtle'
                  }`}
                >
                  {item.label}
                </button>
              );
            })}
            <input
              type="date"
              aria-label="选择统计日期"
              value={isIsoDate(selectedDate) ? selectedDate : ''}
              onChange={(e) => {
                if (isIsoDate(e.target.value)) {
                  const currentToday = getShanghaiDateString(0);
                  setTodayAnchor((prev) => (prev === currentToday ? prev : currentToday));
                  setSelectedDate(e.target.value);
                }
              }}
              className="px-sm py-xs rounded border border-border-subtle bg-surface font-mono text-mono-sm text-on-surface"
            />
            <button
              type="button"
              onClick={() => void loadAll()}
              disabled={loading || !hasToken}
              className="inline-flex items-center gap-xs px-md py-xs rounded border border-border-subtle bg-surface text-on-surface-muted hover:bg-surface-subtle disabled:opacity-50 font-label text-label-md"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
              <span>刷新</span>
            </button>
            <Link
              to="/assistant"
              className="inline-flex items-center gap-xs px-md py-xs rounded bg-primary text-on-primary hover:bg-primary-hover transition-colors duration-state-change no-underline font-label text-label-md"
            >
              <MessageSquare className="w-3.5 h-3.5" aria-hidden="true" />
              <span>进入助手</span>
              <ArrowRight className="w-3.5 h-3.5" aria-hidden="true" />
            </Link>
          </div>
        </section>

        {/* 未配置令牌状态 */}
        {!hasToken ? (
          <section className="bg-surface border border-border-subtle rounded-md p-2xl text-center flex flex-col items-center gap-md">
            <Settings className="w-8 h-8 text-warning" aria-hidden="true" />
            <div>
              <h2 className="m-0 font-headline text-headline-md text-on-surface">
                尚未登录
              </h2>
              <p className="m-0 mt-xs font-body text-body-sm text-on-surface-muted">
                请先登录账号以查看真实数据库指标与知识库统计。
              </p>
            </div>
            <button
              type="button"
              onClick={goToLogin}
              className="px-lg py-sm rounded bg-primary text-on-primary hover:bg-primary-hover font-label text-label-lg"
            >
              前往登录
            </button>
          </section>
        ) : null}

        {/* 请求错误态 */}
        {hasToken && error ? (
          <section className="bg-error-container border border-error-border rounded-md p-lg flex items-center justify-between gap-md">
            <div className="flex items-center gap-sm text-error">
              <AlertCircle className="w-5 h-5 shrink-0" aria-hidden="true" />
              <span className="font-body text-body-sm">{error}</span>
            </div>
            <button
              type="button"
              onClick={() => void loadAll()}
              className="px-md py-xs rounded border border-error-border bg-surface text-error font-label text-label-md shrink-0"
            >
              重试
            </button>
          </section>
        ) : null}

        {/* 5 张核心 KPI 卡片 */}
        {hasToken && !error && overview ? (
          overview.found ? (
            <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-md">
              {kpiCards.map((card) => (
                <div
                  key={card.key}
                  className="bg-surface border border-border-subtle rounded-md shadow-sm p-lg flex flex-col justify-between gap-sm"
                >
                  <div className="flex items-center justify-between gap-xs">
                    <span className="font-label text-label-md text-on-surface-muted">
                      {card.label}
                    </span>
                    {card.delta ? (
                      <span
                        className={`px-xs py-0.5 rounded font-mono text-[11px] font-medium ${card.delta.toneClass}`}
                      >
                        {card.delta.label}
                      </span>
                    ) : (
                      <span className="px-xs py-0.5 rounded bg-surface-subtle text-on-surface-muted font-label text-[11px]">
                        无基线
                      </span>
                    )}
                  </div>
                  <div className="font-mono text-kpi-num text-on-surface tabular-nums">
                    {card.value}
                  </div>
                  <div className="font-body text-[12px] text-on-surface-muted">{card.hint}</div>
                </div>
              ))}
            </section>
          ) : (
            <section className="bg-surface border border-dashed border-border-subtle rounded-md p-xl text-center">
              <p className="m-0 font-body text-body-md text-on-surface">
                {overview.message || '当前日期暂无运营指标记录。'}
              </p>
              <p className="m-0 mt-xs font-body text-body-sm text-on-surface-muted">
                数据库未录入该日期数据，系统不会回退模拟数值。可执行{' '}
                <code className="font-mono text-mono-sm bg-surface-subtle px-xs py-0.5 rounded">
                  uv run python scripts/seed_metrics.py --tenant-id &lt;tenant_id&gt;
                </code>{' '}
                导入样本。
              </p>
            </section>
          )
        ) : null}

        {/* 近 7 / 30 天趋势图 + 加权汇总 */}
        {hasToken && !error && trend ? (
          <section className="bg-surface border border-border-subtle rounded-md shadow-sm p-xl flex flex-col gap-lg">
            <div className="flex flex-wrap items-center justify-between gap-md">
              <div>
                <h2 className="m-0 font-headline text-headline-md text-on-surface">
                  近 {trendDays} 天运营趋势
                </h2>
                <p className="m-0 mt-0.5 font-mono text-mono-sm text-on-surface-muted">
                  {trend.range_start} ~ {trend.range_end} · 区间加权转化率{' '}
                  {trend.summary.weighted_conversion_pct !== null
                    ? `${trend.summary.weighted_conversion_pct.toFixed(2)}%`
                    : '—'}
                  （总买家 / 总访客）
                </p>
              </div>
              <div className="flex items-center gap-sm flex-wrap">
                <div className="inline-flex rounded border border-border-subtle overflow-hidden">
                  {TREND_TABS.map((tab) => (
                    <button
                      key={tab.key}
                      type="button"
                      onClick={() => setMetricTab(tab.key)}
                      className={`px-md py-xs font-label text-label-md transition-colors duration-state-change ${
                        metricTab === tab.key
                          ? 'bg-primary-container text-on-primary-container'
                          : 'bg-surface text-on-surface-muted hover:bg-surface-subtle'
                      }`}
                    >
                      {tab.label}
                    </button>
                  ))}
                </div>
                <div className="inline-flex rounded border border-border-subtle overflow-hidden">
                  {([7, 30] as const).map((d) => (
                    <button
                      key={d}
                      type="button"
                      onClick={() => setTrendDays(d)}
                      className={`px-md py-xs font-label text-label-md ${
                        trendDays === d
                          ? 'bg-primary text-on-primary'
                          : 'bg-surface text-on-surface-muted hover:bg-surface-subtle'
                      }`}
                    >
                      近{d}天
                    </button>
                  ))}
                </div>
              </div>
            </div>

            <TrendLineChart points={trend.points} metricKey={metricTab} />

            <div className="grid grid-cols-2 sm:grid-cols-4 gap-md pt-md border-t border-border-subtle">
              <div>
                <div className="font-label text-label-sm text-on-surface-muted">区间累计 UV</div>
                <div className="font-mono text-mono-md text-on-surface mt-0.5 tabular-nums">
                  {trend.summary.total_visitors.toLocaleString('zh-CN')}
                </div>
              </div>
              <div>
                <div className="font-label text-label-sm text-on-surface-muted">区间累计 GMV</div>
                <div className="font-mono text-mono-md text-on-surface mt-0.5 tabular-nums">
                  {formatMoney(trend.summary.total_gmv_yuan)}
                </div>
              </div>
              <div>
                <div className="font-label text-label-sm text-on-surface-muted">区间累计净成交</div>
                <div className="font-mono text-mono-md text-on-surface mt-0.5 tabular-nums">
                  {formatMoney(trend.summary.total_net_gmv_yuan)}
                </div>
              </div>
              <div>
                <div className="font-label text-label-sm text-on-surface-muted">
                  区间累计退款
                </div>
                <div className="font-mono text-mono-md text-on-surface mt-0.5 tabular-nums">
                  {formatMoney(trend.summary.total_refund_yuan)}
                </div>
              </div>
            </div>
          </section>
        ) : null}

        {/* 下半区：渠道拆解表格 + 知识库状态 */}
        {hasToken && !error ? (
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-xl">
            <section className="lg:col-span-2 bg-surface border border-border-subtle rounded-md shadow-sm p-xl flex flex-col gap-md">
              <div className="flex flex-wrap items-center justify-between gap-sm">
                <div>
                  <h2 className="m-0 font-headline text-headline-md text-on-surface">
                    分渠道转化拆解（{channels?.metric_date || selectedDate}）
                  </h2>
                  <p className="m-0 mt-0.5 font-body text-[12px] text-on-surface-muted">
                    {channels?.attribution_note || '互斥归因（无跨渠道去重，渠道合计与整体严格一致）'}
                  </p>
                </div>
              </div>

              {channels?.found && channels.channels.length > 0 ? (
                <>
                  <div className="overflow-x-auto">
                    <table className="w-full border-collapse text-left">
                      <thead>
                        <tr className="border-b border-border-subtle text-on-surface-muted font-label text-label-sm">
                          <th className="py-sm pr-md font-medium">渠道</th>
                          <th className="py-sm px-sm font-medium text-right">访客 (UV)</th>
                          <th className="py-sm px-sm font-medium text-right">占比</th>
                          <th className="py-sm px-sm font-medium text-right">买家</th>
                          <th className="py-sm px-sm font-medium text-right">净成交额</th>
                          <th className="py-sm pl-sm font-medium text-right">转化率</th>
                        </tr>
                      </thead>
                      <tbody>
                        {channels.channels.map((row) => (
                          <tr
                            key={row.channel}
                            className="border-b border-border-subtle/70 last:border-b-0 font-body text-body-sm"
                          >
                            <td className="py-sm pr-md text-on-surface font-medium">
                              {row.channel}
                            </td>
                            <td className="py-sm px-sm text-right font-mono text-mono-sm tabular-nums">
                              {row.visitors.toLocaleString('zh-CN')}
                            </td>
                            <td className="py-sm px-sm text-right font-mono text-mono-sm text-on-surface-muted tabular-nums">
                              {row.visitor_share_pct.toFixed(2)}%
                            </td>
                            <td className="py-sm px-sm text-right font-mono text-mono-sm tabular-nums">
                              {row.paying_buyers.toLocaleString('zh-CN')}
                            </td>
                            <td className="py-sm px-sm text-right font-mono text-mono-sm tabular-nums">
                              {formatMoney(row.net_gmv_yuan)}
                            </td>
                            <td className="py-sm pl-sm text-right font-mono text-mono-sm font-semibold text-primary tabular-nums">
                              {row.conversion_pct.toFixed(2)}%
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  {breakdownBlock ? (
                    <div className="pt-sm">
                      <BreakdownBarsBlock block={breakdownBlock} />
                    </div>
                  ) : null}
                </>
              ) : (
                <div className="py-xl text-center font-body text-body-sm text-on-surface-muted">
                  当前日期暂无分渠道明细数据。
                </div>
              )}
            </section>

            {/* 知识库状态统计卡片 */}
            <section className="bg-surface border border-border-subtle rounded-md shadow-sm p-xl flex flex-col justify-between gap-lg">
              <div>
                <div className="flex items-center justify-between gap-sm">
                  <h2 className="m-0 font-headline text-headline-md text-on-surface flex items-center gap-xs">
                    <BookOpen className="w-4 h-4 text-primary" aria-hidden="true" />
                    <span>知识库状态</span>
                  </h2>
                  {kbStats ? (
                    <span className="font-mono text-mono-sm text-on-surface-muted">
                      {kbStats.kb_count} 个库
                    </span>
                  ) : null}
                </div>
                <p className="m-0 mt-xs font-body text-[12px] text-on-surface-muted">
                  {kbStats?.scope === 'published_only'
                    ? '当前身份仅展示已发布文档统计。'
                    : '统计已按当前租户严格隔离。'}
                </p>

                {kbError ? (
                  <div className="mt-lg rounded bg-warning-container border border-warning-border p-md font-body text-body-sm text-on-warning-container">
                    {kbError}
                  </div>
                ) : kbStats ? (
                  <div className="mt-lg grid grid-cols-2 gap-md">
                    <div className="rounded bg-success-container p-md">
                      <div className="font-label text-label-sm text-on-success-container">
                        已发布
                      </div>
                      <div className="font-mono text-mono-lg text-on-success-container mt-xs tabular-nums">
                        {kbStats.published}
                      </div>
                    </div>
                    <div className="rounded bg-surface-subtle p-md">
                      <div className="font-label text-label-sm text-on-surface-muted">
                        待发布 (indexed)
                      </div>
                      <div className="font-mono text-mono-lg text-on-surface mt-xs tabular-nums">
                        {kbStats.scope === 'all' ? kbStats.indexed : '—'}
                      </div>
                    </div>
                    <div className="rounded bg-surface-subtle p-md">
                      <div className="font-label text-label-sm text-on-surface-muted">
                        已下架
                      </div>
                      <div className="font-mono text-mono-lg text-on-surface mt-xs tabular-nums">
                        {kbStats.scope === 'all' ? kbStats.disabled : '—'}
                      </div>
                    </div>
                    <div className="rounded bg-error-container p-md">
                      <div className="font-label text-label-sm text-error">索引失败</div>
                      <div className="font-mono text-mono-lg text-error mt-xs tabular-nums">
                        {kbStats.scope === 'all' ? kbStats.failed : '—'}
                      </div>
                    </div>
                  </div>
                ) : (
                  <div className="mt-lg py-xl text-center font-body text-body-sm text-on-surface-muted">
                    加载中…
                  </div>
                )}
              </div>

              <div className="flex flex-col gap-sm">
                <Link
                  to="/knowledge"
                  className="inline-flex items-center justify-center gap-xs px-md py-sm rounded bg-primary-container text-on-primary-container hover:bg-primary/10 no-underline font-label text-label-md"
                >
                  <BookOpen className="w-4 h-4" aria-hidden="true" />
                  <span>管理知识库</span>
                </Link>
                <Link
                  to="/retrieval"
                  className="inline-flex items-center justify-center gap-xs px-md py-sm rounded border border-border-subtle bg-surface text-on-surface hover:bg-surface-subtle no-underline font-label text-label-md"
                >
                  <Search className="w-4 h-4" aria-hidden="true" />
                  <span>检索调试</span>
                </Link>
              </div>
            </section>
          </div>
        ) : null}
      </div>
    </div>
  );
}
