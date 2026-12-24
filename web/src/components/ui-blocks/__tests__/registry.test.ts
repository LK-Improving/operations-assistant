import React from 'react';
import { describe, expect, it } from 'vitest';
import {
  createDefaultUiBlockRegistry,
  defaultUiBlockRegistry,
  REGISTERED_CORE_BLOCK_TYPES,
} from '@/components/ui-blocks';

describe('UiBlockRegistry', () => {
  it('默认注册至少 5 类核心动态块', () => {
    for (const type of REGISTERED_CORE_BLOCK_TYPES) {
      expect(defaultUiBlockRegistry.has(type)).toBe(true);
      expect(defaultUiBlockRegistry.get(type)).toBeDefined();
    }
    expect(defaultUiBlockRegistry.listTypes()).toEqual(
      expect.arrayContaining([
        'tool_trace',
        'kpi_strip',
        'breakdown_bars',
        'citations',
        'approval_card',
      ]),
    );
  });

  it('支持按需注册扩展自定义块而不影响全局默认实例', () => {
    const custom = createDefaultUiBlockRegistry();
    const Dummy: React.FC<{ block: any }> = () => null;
    custom.register('kpi_strip', Dummy);
    expect(custom.get('kpi_strip')).toBe(Dummy);
    expect(defaultUiBlockRegistry.get('kpi_strip')).not.toBe(Dummy);
  });
});
