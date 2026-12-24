import { describe, expect, it } from 'vitest';
import {
  BUSINESS_MODULES,
  buildCustomTableSchema,
  formatBusinessCellValue,
  ORDER_STATUS_MAP,
} from '../config';
import {
  buildDatasetFilters,
  countActiveSearchFields,
  extractInitialValuesFromSearch,
  mergeSelectOptions,
} from '../filterBuilder';

describe('business field-name query builder', () => {
  it('translates Chinese business order query fields into structured backend filters', () => {
    const fields = BUSINESS_MODULES.orders.searchFields;
    const filters = buildDatasetFilters(
      fields,
      {
        order_id: ' ORD0001 ',
        order_status: 'paid',
        channel: '自然搜索',
        order_date: { start: '2026-03-01', end: '2026-03-31' },
        paid_amount: { min: '100', max: '1500.5' },
      },
      { order_date: 'DATE', paid_amount: 'DOUBLE' },
    );

    expect(filters).toEqual([
      { column: 'order_id', op: 'contains', value: 'ORD0001' },
      { column: 'order_status', op: 'eq', value: 'paid' },
      { column: 'channel', op: 'eq', value: '自然搜索' },
      { column: 'order_date', op: 'gte', value: '2026-03-01' },
      { column: 'order_date', op: 'lte', value: '2026-03-31' },
      { column: 'paid_amount', op: 'gte', value: 100 },
      { column: 'paid_amount', op: 'lte', value: 1500.5 },
    ]);
    expect(
      countActiveSearchFields(fields, {
        order_id: 'ORD0001',
        order_status: 'paid',
        paid_amount: { min: '100', max: '' },
      }),
    ).toBe(3);
  });

  it('expands date range boundaries for TIMESTAMP columns to cover the whole end day', () => {
    const { searchFields } = buildCustomTableSchema(
      [{ name: '注册时间', type: 'TIMESTAMP' }],
      {},
    );
    const filters = buildDatasetFilters(
      searchFields,
      { 注册时间: { start: '2026-06-01', end: '2026-06-30' } },
      { 注册时间: 'TIMESTAMP' },
    );
    expect(filters).toEqual([
      { column: '注册时间', op: 'gte', value: '2026-06-01 00:00:00' },
      { column: '注册时间', op: 'lte', value: '2026-06-30 23:59:59' },
    ]);
  });

  it('auto-builds field-name controls and formats for custom Chinese Excel tables', () => {
    const schema = buildCustomTableSchema(
      [
        { name: '订单编号', type: 'VARCHAR' },
        { name: '销售日期', type: 'DATE' },
        { name: '商品类别', type: 'VARCHAR' },
        { name: '销售金额', type: 'BIGINT' },
        { name: '支付方式', type: 'VARCHAR' },
      ],
      {
        商品类别: [
          { value: '家用电器', count: 400 },
          { value: '数码电子', count: 350 },
        ],
        支付方式: [
          { value: '支付宝', count: 500 },
          { value: '微信支付', count: 250 },
        ],
      },
    );

    const byKey = Object.fromEntries(schema.searchFields.map((f) => [f.key, f]));
    expect(byKey['订单编号'].type).toBe('text');
    expect(byKey['商品类别'].type).toBe('select');
    expect(byKey['支付方式'].type).toBe('select');
    expect(byKey['销售日期'].type).toBe('dateRange');
    expect(byKey['销售金额'].type).toBe('numberRange');
    expect(byKey['销售金额'].unit).toBe('元');

    const colByKey = Object.fromEntries(schema.columns.map((c) => [c.key, c]));
    expect(colByKey['销售金额'].format).toBe('money');
    expect(colByKey['订单编号'].format).toBe('id');
  });

  it('merges Chinese status labels with live facet counts and parses URL filters', () => {
    const statusField = BUSINESS_MODULES.orders.searchFields.find((f) => f.key === 'order_status')!;
    const merged = mergeSelectOptions(statusField, {
      order_status: [
        { value: 'paid', count: 21000 },
        { value: 'refunded', count: 2200 },
        { value: 'vip_hold', count: 5 },
      ],
    });
    expect(merged.find((m) => m.value === 'paid')).toEqual({
      value: 'paid',
      label: '已支付',
      count: 21000,
    });
    expect(merged.find((m) => m.value === 'vip_hold')).toEqual({
      value: 'vip_hold',
      label: 'vip_hold',
      count: 5,
    });

    const parsed = extractInitialValuesFromSearch(
      '?order_id=ORD000012&order_status=refunded',
      BUSINESS_MODULES.orders.searchFields,
    );
    expect(parsed).toEqual({
      order_id: 'ORD000012',
      order_status: 'refunded',
    });

    const badge = formatBusinessCellValue('paid', 'badge', ORDER_STATUS_MAP);
    expect(badge.text).toBe('已支付');
    expect(badge.badge?.tone).toBe('success');

    const money = formatBusinessCellValue(1934.3, 'money');
    expect(money.text).toBe('¥1,934.30');
  });
});
