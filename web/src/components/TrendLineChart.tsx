import React, { useMemo, useState } from 'react';
import type { MetricsTrendPoint } from '@/types/protocol';

export type TrendMetricKey = 'net_gmv_yuan' | 'gmv_yuan' | 'visitors' | 'conversion_pct';

interface TrendLineChartProps {
  points: MetricsTrendPoint[];
  metricKey: TrendMetricKey;
}

const METRIC_META: Record<
  TrendMetricKey,
  { label: string; format: (v: number) => string; axisFormat: (v: number) => string }
> = {
  net_gmv_yuan: {
    label: '净成交 GMV',
    format: (v) => `¥${v.toLocaleString('zh-CN', { maximumFractionDigits: 2 })}`,
    axisFormat: (v) => (v >= 10000 ? `¥${(v / 10000).toFixed(1)}w` : `¥${Math.round(v)}`),
  },
  gmv_yuan: {
    label: 'GMV',
    format: (v) => `¥${v.toLocaleString('zh-CN', { maximumFractionDigits: 2 })}`,
    axisFormat: (v) => (v >= 10000 ? `¥${(v / 10000).toFixed(1)}w` : `¥${Math.round(v)}`),
  },
  visitors: {
    label: '访客数 (UV)',
    format: (v) => `${v.toLocaleString('zh-CN')} 人`,
    axisFormat: (v) => (v >= 10000 ? `${(v / 10000).toFixed(1)}w` : `${Math.round(v)}`),
  },
  conversion_pct: {
    label: '支付转化率',
    format: (v) => `${Number(v.toFixed(2))}%`,
    axisFormat: (v) => `${v.toFixed(1)}%`,
  },
};

export const TrendLineChart: React.FC<TrendLineChartProps> = ({ points, metricKey }) => {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const meta = METRIC_META[metricKey];

  const width = 760;
  const height = 240;
  const padLeft = 58;
  const padRight = 20;
  const padTop = 20;
  const padBottom = 34;
  const chartW = width - padLeft - padRight;
  const chartH = height - padTop - padBottom;

  const geometry = useMemo(() => {
    if (points.length === 0) return null;
    const values = points.map((p) => Number(p[metricKey] ?? 0));
    const rawMin = Math.min(...values);
    const rawMax = Math.max(...values);
    const spread = Math.max(rawMax - rawMin, metricKey === 'conversion_pct' ? 0.5 : Math.max(rawMax * 0.12, 1));
    const yMin = Math.max(0, rawMin - spread * 0.25);
    const yMax = rawMax + spread * 0.18;
    const ySpan = Math.max(yMax - yMin, 1e-6);

    const coords = points.map((point, idx) => {
      const ratioX = points.length === 1 ? 0.5 : idx / (points.length - 1);
      const x = padLeft + ratioX * chartW;
      const val = Number(point[metricKey] ?? 0);
      const y = padTop + chartH - ((val - yMin) / ySpan) * chartH;
      return { x, y, val, point };
    });

    const linePath = coords
      .map((c, idx) => `${idx === 0 ? 'M' : 'L'} ${c.x.toFixed(2)} ${c.y.toFixed(2)}`)
      .join(' ');
    const areaPath =
      coords.length > 0
        ? `${linePath} L ${coords[coords.length - 1].x.toFixed(2)} ${(padTop + chartH).toFixed(2)} L ${coords[0].x.toFixed(2)} ${(padTop + chartH).toFixed(2)} Z`
        : '';

    const yTicks = [0, 0.33, 0.66, 1].map((t) => ({
      y: padTop + chartH - t * chartH,
      value: yMin + t * ySpan,
    }));

    const xTickIndexes =
      points.length <= 7
        ? points.map((_, idx) => idx)
        : Array.from(
            new Set([0, Math.floor((points.length - 1) / 3), Math.floor(((points.length - 1) * 2) / 3), points.length - 1]),
          );

    return { coords, linePath, areaPath, yTicks, xTickIndexes };
  }, [chartH, chartW, metricKey, points]);

  if (!geometry) {
    return (
      <div className="h-[240px] flex items-center justify-center rounded bg-surface-subtle/60 border border-dashed border-border-subtle">
        <span className="font-body text-body-sm text-on-surface-muted">当前区间暂无指标趋势数据</span>
      </div>
    );
  }

  const activePoint = hoverIdx !== null ? geometry.coords[hoverIdx] : null;
  const gradientId = `ops-area-${metricKey}`;

  return (
    <div className="relative w-full select-none">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="w-full h-auto block overflow-visible"
        role="img"
        aria-label={`${meta.label}趋势折线图`}
        onMouseLeave={() => setHoverIdx(null)}
      >
        <defs>
          <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#14382E" stopOpacity="0.18" />
            <stop offset="100%" stopColor="#14382E" stopOpacity="0.01" />
          </linearGradient>
        </defs>

        {/* 水平虚线网格与 Y 轴刻度 */}
        {geometry.yTicks.map((tick, idx) => (
          <g key={idx}>
            <line
              x1={padLeft}
              y1={tick.y}
              x2={padLeft + chartW}
              y2={tick.y}
              stroke="#E5E7EB"
              strokeWidth="1"
              strokeDasharray={idx === 0 ? undefined : '4 4'}
            />
            <text
              x={padLeft - 8}
              y={tick.y + 4}
              textAnchor="end"
              fill="#5D5F5D"
              fontSize="11"
              fontFamily="Source Code Pro, ui-monospace, monospace"
            >
              {meta.axisFormat(tick.value)}
            </text>
          </g>
        ))}

        {/* 面积填充与折线 */}
        <path d={geometry.areaPath} fill={`url(#${gradientId})`} />
        <path
          d={geometry.linePath}
          fill="none"
          stroke="#14382E"
          strokeWidth="2.2"
          strokeLinejoin="round"
          strokeLinecap="round"
        />

        {/* X 轴日期标签 */}
        {geometry.xTickIndexes.map((idx) => {
          const item = geometry.coords[idx];
          if (!item) return null;
          return (
            <text
              key={item.point.metric_date}
              x={item.x}
              y={height - 10}
              textAnchor="middle"
              fill="#5D5F5D"
              fontSize="11"
              fontFamily="Source Code Pro, ui-monospace, monospace"
            >
              {item.point.metric_date.slice(5)}
            </text>
          );
        })}

        {/* 悬浮垂线与焦点圆点 */}
        {activePoint ? (
          <g>
            <line
              x1={activePoint.x}
              y1={padTop}
              x2={activePoint.x}
              y2={padTop + chartH}
              stroke="#2A4D42"
              strokeWidth="1"
              strokeDasharray="3 3"
              opacity="0.6"
            />
            <circle
              cx={activePoint.x}
              cy={activePoint.y}
              r="5"
              fill="#FFFFFF"
              stroke="#14382E"
              strokeWidth="2.5"
            />
          </g>
        ) : null}

        {/* 透明热区，保障悬浮顺滑触发 */}
        {geometry.coords.map((item, idx) => {
          const prevX = idx > 0 ? geometry.coords[idx - 1].x : padLeft;
          const nextX =
            idx < geometry.coords.length - 1 ? geometry.coords[idx + 1].x : padLeft + chartW;
          const left = idx === 0 ? padLeft : (prevX + item.x) / 2;
          const right = idx === geometry.coords.length - 1 ? padLeft + chartW : (item.x + nextX) / 2;
          return (
            <rect
              key={item.point.metric_date}
              x={left}
              y={padTop}
              width={Math.max(8, right - left)}
              height={chartH}
              fill="transparent"
              onMouseEnter={() => setHoverIdx(idx)}
              onFocus={() => setHoverIdx(idx)}
              tabIndex={0}
              aria-label={`${item.point.metric_date} ${meta.label} ${meta.format(item.val)}`}
            />
          );
        })}
      </svg>

      {activePoint ? (
        <div
          style={{
            left: `${Math.min(Math.max((activePoint.x / width) * 100, 14), 86)}%`,
            transform: 'translateX(-50%)',
          }}
          className="pointer-events-none absolute top-1 z-10 rounded-md bg-sidebar-bg text-on-sidebar px-md py-sm shadow-md whitespace-nowrap"
        >
          <div className="font-mono text-mono-sm text-on-sidebar-muted">
            {activePoint.point.metric_date}
          </div>
          <div className="font-mono text-mono-md text-on-sidebar mt-0.5">
            {meta.label}：{meta.format(activePoint.val)}
          </div>
          <div className="font-body text-[11px] text-on-sidebar-muted mt-0.5">
            UV {activePoint.point.visitors.toLocaleString('zh-CN')} · 买家{' '}
            {activePoint.point.paying_buyers.toLocaleString('zh-CN')} · 转化率{' '}
            {activePoint.point.conversion_pct.toFixed(2)}%
          </div>
        </div>
      ) : null}
    </div>
  );
};
