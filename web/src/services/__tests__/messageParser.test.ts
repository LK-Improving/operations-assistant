import { describe, expect, it, vi } from 'vitest';
import { consumeSseFrame } from '@/services/api';
import {
  accumulateResumeMeta,
  buildBreakdownBarsBlock,
  buildCitationsBlock,
  buildKpiStripBlock,
  buildTablePreviewBlock,
  extractTokenUsage,
  formatDurationMs,
  mergeSessionOperations,
  mergeTurnCitations,
  normalizeApprovalRunStatus,
  parseKnowledgeCitations,
  parseMetricsReceipt,
  parsePublishReportReceipt,
  parseTablePreviewReceipt,
  resolveSyncedApprovalState,
  resolveTurnTokenUsage,
  sanitizeAssistantText,
  shouldAcceptTurnCitations,
  shouldAcceptTurnOperations,
  shouldAcceptTurnTables,
} from '@/services/messageParser';
import { emptyOperationsView, type OperationsView } from '@/types/protocol';

describe('sanitizeAssistantText', () => {
  it('彻底移除后端回答头部的 ```json``` 原始代码块', () => {
    const raw = [
      '```json',
      '{',
      '  "source": "PostgreSQL",',
      '  "day": "昨天",',
      '  "visitors": 12400',
      '}',
      '```',
      '按PostgreSQL，昨天有12400名访客，其中620人支付。',
    ].join('\n');

    expect(sanitizeAssistantText(raw, false)).toBe(
      '按PostgreSQL，昨天有12400名访客，其中620人支付。',
    );
  });

  it('在流式输出未闭合 JSON 围栏阶段不泄露原始 JSON', () => {
    expect(sanitizeAssistantText('```', true)).toBe('');
    expect(sanitizeAssistantText('```js', true)).toBe('');
    expect(sanitizeAssistantText('```json\n{"day": "昨天"', true)).toBe('');
    expect(
      sanitizeAssistantText('```json\n{"day": "昨天"}\n```\n按PostgreSQL，昨天', true),
    ).toBe('按PostgreSQL，昨天');
  });

  it('移除无语言标记但主体为纯 JSON 的代码块', () => {
    const raw = '```\n{"a": 1, "b": 2}\n```\n正文分析内容。';
    expect(sanitizeAssistantText(raw, false)).toBe('正文分析内容。');
  });

  it('保留正常展示的 ```sql 查询代码块不被误删', () => {
    const raw = [
      '本次分析使用如下只读查询：',
      '```sql',
      'SELECT channel, SUM(amount) AS gmv FROM data GROUP BY channel ORDER BY gmv DESC',
      '```',
      '自然流量成交额最高。',
    ].join('\n');
    const out = sanitizeAssistantText(raw, false);
    expect(out).toContain('```sql');
    expect(out).toContain('SELECT channel, SUM(amount) AS gmv FROM data');
    expect(sanitizeAssistantText('```sql\nSELECT * FROM data', true)).toContain('SELECT * FROM data');
  });
});

describe('table_preview SSE & block isolation', () => {
  it('解析 table_preview 事件帧并按 run_id 严格隔离，空 tables 返回 null', () => {
    const onTablePreview = vi.fn();
    consumeSseFrame(
      'event: table_preview\ndata: {"type":"table_preview","scope":"turn","run_id":"tr_t1","trace_id":"tr_t1","session_id":"s1","data":{"tables":[{"attachment_id":"att_0123456789ab","filename":"orders.xlsx","sheet_name":"订单明细","engine":"duckdb","sql_executed":"SELECT channel, SUM(gmv) AS total FROM data GROUP BY channel","total_table_rows":120,"columns":["channel","total"],"row_count":2,"truncated":false,"duration_ms":12.3,"rows":[{"channel":"自然流量","total":5000},{"channel":"广告流量","total":3000}]}]}}',
      { onTablePreview },
      '',
    );
    expect(onTablePreview).toHaveBeenCalledTimes(1);
    const [payload, meta] = onTablePreview.mock.calls[0];
    expect(meta).toEqual({ runId: 'tr_t1', traceId: 'tr_t1', scope: 'turn' });
    expect(shouldAcceptTurnTables('tr_t2', meta)).toBe(false);
    expect(shouldAcceptTurnTables('tr_t1', meta)).toBe(true);

    const block = buildTablePreviewBlock([], payload);
    expect(block?.type).toBe('table_preview');
    expect(block?.tables[0].sheet_name).toBe('订单明细');
    expect(block?.tables[0].rows).toHaveLength(2);

    const parsedReceipt = parseTablePreviewReceipt(
      JSON.stringify({
        ok: true,
        attachment_id: 'att_0123456789ab',
        filename: 'orders.csv',
        columns: ['a'],
        rows: [{ a: 1 }],
        total_table_rows: 1,
        truncated: false,
      }),
    );
    expect(parsedReceipt?.filename).toBe('orders.csv');
    expect(buildTablePreviewBlock(parsedReceipt ? [parsedReceipt] : [], { tables: [] })).toBeNull();
  });
});

describe('buildKpiStripBlock', () => {
  it('将 OperationsView.metrics 投影为 4 列 kpi_strip 且不虚构缺失环比', () => {
    const view: OperationsView = {
      ...emptyOperationsView,
      metrics: [
        {
          day: '昨天',
          visitors: 12400,
          paying_buyers: 620,
          gmv_yuan: 118500,
          net_gmv_yuan: 110000,
          conversion_pct: 5.0,
          source: 'PostgreSQL',
        },
      ],
    };

    const receipt = parseMetricsReceipt(
      JSON.stringify({
        source: 'PostgreSQL',
        day: '昨天',
        visitors: 12400,
        paying_buyers: 620,
        gmv_yuan: 118500,
        conversion_pct: 5.0,
        previous_day: '前天',
        gmv_change_pct: 8.15,
        conversion_change_pp: 0.04,
      }),
    );
    expect(receipt).not.toBeNull();
    expect(parseMetricsReceipt(JSON.stringify({ found: false, day: '2020-01-01' }))).toBeNull();

    const block = buildKpiStripBlock(view, receipt ? { 昨天: receipt } : {});
    expect(block).not.toBeNull();
    expect(block?.groups).toHaveLength(1);
    const items = block!.groups[0].items;
    expect(items).toHaveLength(4);
    expect(items.map((i) => i.label)).toEqual(['UV', '支付买家', 'GMV', '转化率']);
    expect(items[0].value).toBe('12,400');
    expect(items[0].delta).toBeUndefined(); // 不造假
    expect(items[2].value).toBe('¥118,500');
    expect(items[2].delta).toEqual({ label: '↑8.15%', tone: 'positive' });
    expect(items[3].value).toBe('5%');
    expect(items[3].delta).toEqual({ label: '↑0.04pp', tone: 'positive' });
  });
});

describe('buildBreakdownBarsBlock', () => {
  it('未请求转化率分解时按需返回 null', () => {
    expect(buildBreakdownBarsBlock(emptyOperationsView)).toBeNull();
  });

  it('证据不足时返回 insufficient 提示块', () => {
    const view: OperationsView = {
      ...emptyOperationsView,
      conversion: {
        ...emptyOperationsView.conversion,
        status: 'insufficient',
        message: '证据不足，不能展示未经验证的转化率分解。',
      },
    };
    const block = buildBreakdownBarsBlock(view);
    expect(block?.status).toBe('insufficient');
    expect(block?.items).toHaveLength(0);
  });

  it('完整分解时分层输出主副指标与三项服务端效应', () => {
    const view: OperationsView = {
      ...emptyOperationsView,
      conversion: {
        status: 'ok',
        current_day: '今天',
        baseline_day: '昨天',
        overall_change: -0.005,
        mix_effect: -0.0075,
        rate_effect: 0.0016667,
        interaction: 0.0008333,
        overall_change_label: '负0.5个百分点',
        mix_effect_label: '负0.75个百分点',
        rate_effect_label: '正0.17个百分点',
        interaction_label: '正0.08个百分点',
        source: 'PostgreSQL',
        message: '',
      },
    };
    const block = buildBreakdownBarsBlock(view);
    expect(block?.status).toBe('ok');
    expect(block?.comparisonLabel).toBe('今天 对比 昨天');
    expect(block?.overallChangeLabel).toBe('整体变化 负0.5个百分点');
    expect(block?.overallPolarity).toBe('negative');
    expect(block?.items).toHaveLength(3);
    expect(block?.items[0].polarity).toBe('negative');
    expect(block?.items[1].polarity).toBe('positive');
  });
});

describe('extractTokenUsage & formatDurationMs', () => {
  it('Token 缺失或为 0 时返回 undefined 不造假', () => {
    expect(extractTokenUsage(undefined).totalTokens).toBeUndefined();
    expect(extractTokenUsage({}).totalTokens).toBeUndefined();
    expect(extractTokenUsage({ total_tokens: 0 }).totalTokens).toBeUndefined();
    expect(extractTokenUsage({ total_tokens: 842 }).totalTokens).toBe(842);
    expect(extractTokenUsage({ prompt_tokens: 100, completion_tokens: 55 }).totalTokens).toBe(155);
  });

  it('耗时格式化准确', () => {
    expect(formatDurationMs(undefined)).toBeNull();
    expect(formatDurationMs(420)).toBe('420ms');
    expect(formatDurationMs(1200)).toBe('1.2s');
  });
});

describe('buildCitationsBlock', () => {
  it('无真实回执时返回 null（不渲染模型幻觉角标），有回执时按需生成胶囊', () => {
    expect(buildCitationsBlock('普通运营总结正文')).toBeNull();
    expect(buildCitationsBlock('模型编造角标 [S99]')).toBeNull();
    const block = buildCitationsBlock('转化率较前日提升 [S1]，幻觉 [S2] 应过滤。', [
      {
        id: 'S1',
        citationId: 'S1a2b3c4d5e',
        title: '净成交统计口径规范',
        excerpt: '定义说明',
        content: '完整切片原文内容',
      },
    ]);
    expect(block?.items).toHaveLength(1);
    expect(block?.items[0].title).toBe('净成交统计口径规范');
    expect(block?.items[0].content).toBe('完整切片原文内容');

    // 权威单轮帧为空时严格返回 null（防跨轮串台）
    expect(
      buildCitationsBlock('你好', [{ id: 'S1', title: '上一轮残留' }], { items: [] }),
    ).toBeNull();
  });

  it('解析 SSE citations 帧、校验 run_id 并支持单轮多次检索合并去重', () => {
    const onCitations = vi.fn();
    consumeSseFrame(
      'event: citations\ndata: {"type":"citations","scope":"turn","run_id":"tr_c1","trace_id":"tr_c1","session_id":"s1","data":{"items":[{"id":"S1","citation_id":"S0123456789","title":"退款口径","source":"rules.md","content":"完整规则原文"}]}}',
      { onCitations },
      '',
    );
    expect(onCitations).toHaveBeenCalledWith(
      {
        items: [
          {
            id: 'S1',
            citation_id: 'S0123456789',
            title: '退款口径',
            source: 'rules.md',
            content: '完整规则原文',
          },
        ],
      },
      { runId: 'tr_c1', traceId: 'tr_c1', scope: 'turn' },
    );
    expect(shouldAcceptTurnCitations('tr_c2', { runId: 'tr_c1', scope: 'turn' })).toBe(false);
    expect(shouldAcceptTurnCitations('tr_c2', { runId: 'tr_c2', scope: 'turn' })).toBe(true);

    const first = parseKnowledgeCitations(
      JSON.stringify({
        ok: true,
        results: [
          { marker: 'S1', citation_id: 'Saaaaaaaaaa', chunk_id: 'chk_1', title: '规则 A', content: 'A 原文' },
        ],
      }),
    );
    const second = parseKnowledgeCitations(
      JSON.stringify({
        ok: true,
        results: [
          { marker: 'S1', citation_id: 'Saaaaaaaaaa', chunk_id: 'chk_1', title: '规则 A', content: 'A 原文' },
          { marker: 'S2', citation_id: 'Sbbbbbbbbbb', chunk_id: 'chk_2', title: '规则 B', content: 'B 原文' },
        ],
      }),
    );
    const merged = mergeTurnCitations(first, second);
    expect(merged.map((m) => [m.id, m.chunkId])).toEqual([
      ['S1', 'chk_1'],
      ['S2', 'chk_2'],
    ]);
  });
});

describe('consumeSseFrame', () => {
  it('完整解析后端 SSE 事件帧（含 approval_required / operations / text_done / run_end）', () => {
    const onApprovalRequired = vi.fn();
    const onOperations = vi.fn();
    const onTextDone = vi.fn();
    const onRunEnd = vi.fn();

    consumeSseFrame(
      'event: approval_required\ndata: {"type":"approval_required","data":{"approval_id":"apr_1","tool_call_id":"tc_1","tool_name":"publish_report","arguments":{"day":"昨天"},"required_roles":["admin"]}}',
      { onApprovalRequired },
      '',
    );
    expect(onApprovalRequired).toHaveBeenCalledWith(
      expect.objectContaining({ approval_id: 'apr_1', tool_name: 'publish_report' }),
    );

    consumeSseFrame(
      'event: operations\ndata: {"type":"operations","data":{"source":"PostgreSQL","metrics":[],"conversion":{"status":"not_requested","message":""}}}',
      { onOperations },
      '',
    );
    expect(onOperations).toHaveBeenCalledTimes(1);

    consumeSseFrame(
      'event: text_done\ndata: {"type":"text_done","data":{"content":"最终回复","usage":{"total_tokens":321}}}',
      { onTextDone },
      'delta',
    );
    expect(onTextDone).toHaveBeenCalledWith('最终回复', { total_tokens: 321 }, false);

    consumeSseFrame(
      'event: run_end\ndata: {"type":"run_end","data":{"status":"completed","duration_ms":850.5,"total_steps":2}}',
      { onRunEnd },
      '',
    );
    expect(onRunEnd).toHaveBeenCalledWith(
      expect.objectContaining({ status: 'completed', duration_ms: 850.5, total_steps: 2 }),
    );
  });

  it('透传 operations 帧的 run_id/scope 与 run_end 的 usage，并按 run_id 严格隔离跨轮状态', () => {
    const onOperations = vi.fn();
    const onRunEnd = vi.fn();

    // 第 1 轮：服务端下发带 run_id 与环比字段的单轮 operations 帧
    consumeSseFrame(
      'event: operations\ndata: {"type":"operations","scope":"turn","run_id":"tr_1","trace_id":"tr_1","session_id":"s1","data":{"source":"PostgreSQL","metrics":[{"day":"昨天","visitors":12400,"paying_buyers":620,"gmv_yuan":118500,"conversion_pct":5.0,"source":"PostgreSQL","previous_day":"前天","visitors_change_pct":5.53,"buyers_change_pct":6.35,"gmv_change_pct":8.15,"conversion_change_pp":0.04}],"conversion":{"status":"not_requested","message":""}}}',
      { onOperations },
      '',
    );
    expect(onOperations).toHaveBeenCalledWith(
      expect.objectContaining({
        metrics: [
          expect.objectContaining({
            day: '昨天',
            gmv_change_pct: 8.15,
            conversion_change_pp: 0.04,
          }),
        ],
      }),
      { runId: 'tr_1', traceId: 'tr_1', scope: 'turn' },
    );

    // 即使不传 receiptsByDay，buildKpiStripBlock 仍从 DTO 环比字段保留增幅徽章
    const turn1View = onOperations.mock.calls[0][0] as OperationsView;
    const kpi1 = buildKpiStripBlock(turn1View);
    expect(kpi1?.groups[0].items[0].delta).toEqual({ label: '↑5.53%', tone: 'positive' });
    expect(kpi1?.groups[0].items[1].delta).toEqual({ label: '↑6.35%', tone: 'positive' });
    expect(kpi1?.groups[0].items[2].delta).toEqual({ label: '↑8.15%', tone: 'positive' });
    expect(kpi1?.groups[0].items[3].delta).toEqual({ label: '↑0.04pp', tone: 'positive' });

    // 第 2 轮：run_id 校验拒绝第 1 轮错发帧与 session 级帧，接受本轮空帧且不生成 kpi_strip
    expect(shouldAcceptTurnOperations('tr_2', { runId: 'tr_1', scope: 'turn' })).toBe(false);
    expect(shouldAcceptTurnOperations('tr_2', { runId: 'tr_2', scope: 'session' })).toBe(false);
    expect(shouldAcceptTurnOperations('tr_2', { runId: 'tr_2', scope: 'turn' })).toBe(true);
    expect(buildKpiStripBlock(emptyOperationsView)).toBeNull();

    // 第 2 轮空 operations 不清空会话概览指标
    const mergedAfterGreeting = mergeSessionOperations(turn1View, emptyOperationsView);
    expect(mergedAfterGreeting.metrics).toHaveLength(1);
    expect(mergedAfterGreeting.metrics[0].day).toBe('昨天');

    // run_end 汇总 usage 解析并覆盖末步 text_done 累加（避免双算）
    consumeSseFrame(
      'event: run_end\ndata: {"type":"run_end","data":{"status":"completed","duration_ms":910,"total_steps":2,"usage":{"prompt_tokens":950,"completion_tokens":85,"total_tokens":1035,"llm_calls":2}}}',
      { onRunEnd },
      '',
    );
    expect(onRunEnd).toHaveBeenCalledWith(
      expect.objectContaining({
        usage: {
          prompt_tokens: 950,
          completion_tokens: 85,
          total_tokens: 1035,
          llm_calls: 2,
        },
      }),
    );

    const authoritative = extractTokenUsage(onRunEnd.mock.calls[0][0].usage);
    const fallback = { totalTokens: 610, promptTokens: 550, completionTokens: 60 };
    expect(resolveTurnTokenUsage(authoritative, fallback)).toEqual({
      totalTokens: 1035,
      promptTokens: 950,
      completionTokens: 85,
    });
    expect(resolveTurnTokenUsage(null, fallback)).toEqual(fallback);
  });
});

describe('M4 HITL approval helpers', () => {
  it('统一归一化 awaiting_approval 与历史 waiting_approval 状态', () => {
    expect(normalizeApprovalRunStatus('awaiting_approval')).toBe('awaiting_approval');
    expect(normalizeApprovalRunStatus('waiting_approval')).toBe('awaiting_approval');
    expect(normalizeApprovalRunStatus('paused')).toBe('paused');
    expect(normalizeApprovalRunStatus('error')).toBe('error');
    expect(normalizeApprovalRunStatus('completed')).toBe('completed');
  });

  it('解析 publish_operations_report 的发布/回放/执行中/失败/拒绝回执', () => {
    expect(
      parsePublishReportReceipt(
        JSON.stringify({ ok: true, replayed: false, status: 'published', report_id: 'rpt_1' }),
      ),
    ).toEqual(expect.objectContaining({ status: 'published', reportId: 'rpt_1', replayed: false }));
    expect(
      parsePublishReportReceipt(
        JSON.stringify({
          ok: false,
          error_code: 'REPORT_OUTCOME_UNKNOWN',
          status: 'publishing',
          report_id: 'rpt_2',
        }),
      ),
    ).toEqual(expect.objectContaining({ status: 'publishing', reportId: 'rpt_2' }));
    expect(
      parsePublishReportReceipt(
        JSON.stringify({
          ok: false,
          error_code: 'REPORT_PREVIOUS_FAILED',
          status: 'failed',
          report_id: 'rpt_3',
        }),
      ),
    ).toEqual(expect.objectContaining({ status: 'failed', reportId: 'rpt_3' }));
    expect(
      parsePublishReportReceipt("人工审批已拒绝执行工具 'publish_operations_report'（审批人：admin）。"),
    ).toEqual(expect.objectContaining({ status: 'rejected' }));
  });

  it('恢复轮次基于 initialMeta 快照单次累加耗时与 Token 不双算', () => {
    const base = {
      durationMs: 1200,
      totalTokens: 500,
      promptTokens: 400,
      completionTokens: 100,
    };
    const merged = accumulateResumeMeta(base, 800, {
      totalTokens: 320,
      promptTokens: 250,
      completionTokens: 70,
    });
    expect(merged).toEqual({
      durationMs: 2000,
      totalTokens: 820,
      promptTokens: 650,
      completionTokens: 170,
    });
    // 再次用相同 base + 新值计算仍严格等于 820，不随 flush 次数重复累加
    expect(
      accumulateResumeMeta(base, 800, {
        totalTokens: 320,
        promptTokens: 250,
        completionTokens: 70,
      }).totalTokens,
    ).toBe(820);
  });

  it('刷新回查详情时按 report_status 优先锁定 publishing/failed/rejected/published 只读态', () => {
    const baseDetail = {
      approval_id: 'appr_1',
      session_id: 'sess_1',
      tool_call_id: 'tc_1',
      tool_name: 'publish_operations_report',
      arguments: {},
      status: 'approved' as const,
    };
    expect(resolveSyncedApprovalState(baseDetail).status).toBe('publishing');
    expect(resolveSyncedApprovalState({ ...baseDetail, tool_name: 'other' }).status).toBe('approved');
    expect(
      resolveSyncedApprovalState({ ...baseDetail, report_id: 'rpt_1', report_status: 'publishing' }),
    ).toEqual(expect.objectContaining({ status: 'publishing', reportId: 'rpt_1' }));
    expect(
      resolveSyncedApprovalState({
        ...baseDetail,
        report_id: 'rpt_2',
        report_status: 'failed',
        report_error_message: 'timeout',
      }),
    ).toEqual(
      expect.objectContaining({ status: 'failed', reportId: 'rpt_2', errorMessage: 'timeout' }),
    );
    expect(
      resolveSyncedApprovalState({ ...baseDetail, report_id: 'rpt_3', report_status: 'published' }),
    ).toEqual(expect.objectContaining({ status: 'approved', reportId: 'rpt_3' }));
    expect(
      resolveSyncedApprovalState({ ...baseDetail, status: 'expired' }),
    ).toEqual(expect.objectContaining({ status: 'expired' }));
  });
});
