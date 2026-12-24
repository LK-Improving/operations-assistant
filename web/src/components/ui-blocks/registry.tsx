import React, { type ComponentType } from 'react';
import type { ApprovalCardBlock as ApprovalCardBlockData, UiBlock, UiBlockType } from '@/types/uiBlocks';
import { ApprovalCardBlock } from './ApprovalCardBlock';
import { BreakdownBarsBlock } from './BreakdownBarsBlock';
import { CitationsBlock } from './CitationsBlock';
import { KpiStripBlock } from './KpiStripBlock';
import { TablePreviewBlock } from './TablePreviewBlock';
import { ToolTraceBlock } from './ToolTraceBlock';

export interface UiBlockActionContext {
  onApprove?: (block: ApprovalCardBlockData, comment?: string) => Promise<void> | void;
  onReject?: (block: ApprovalCardBlockData, comment?: string) => Promise<void> | void;
}

export type UiBlockRenderer<T extends UiBlock = UiBlock> = ComponentType<{
  block: T;
  context?: UiBlockActionContext;
}>;

/**
 * 动态组件注册表（ui_blocks）：
 * 助手消息携带任意有序 UiBlock[]，渲染器按 block.type 从注册表按需查找对应组件，
 * 未来扩展新块只需 register(...)，无需修改对话流主体代码。
 */
export class UiBlockRegistry {
  private readonly renderers = new Map<string, UiBlockRenderer<UiBlock>>();

  register<T extends UiBlock>(type: T['type'], renderer: UiBlockRenderer<T>): this {
    this.renderers.set(type, renderer as UiBlockRenderer<UiBlock>);
    return this;
  }

  get(type: string): UiBlockRenderer<UiBlock> | undefined {
    return this.renderers.get(type);
  }

  has(type: string): boolean {
    return this.renderers.has(type);
  }

  listTypes(): string[] {
    return Array.from(this.renderers.keys());
  }
}

export function createDefaultUiBlockRegistry(): UiBlockRegistry {
  return new UiBlockRegistry()
    .register('tool_trace', ToolTraceBlock)
    .register('kpi_strip', KpiStripBlock)
    .register('breakdown_bars', BreakdownBarsBlock)
    .register('citations', CitationsBlock)
    .register('approval_card', ApprovalCardBlock)
    .register('table_preview', TablePreviewBlock);
}

export const defaultUiBlockRegistry = createDefaultUiBlockRegistry();

export const REGISTERED_CORE_BLOCK_TYPES: readonly UiBlockType[] = [
  'tool_trace',
  'kpi_strip',
  'breakdown_bars',
  'citations',
  'approval_card',
  'table_preview',
] as const;

interface UiBlockListProps {
  blocks: UiBlock[];
  registry?: UiBlockRegistry;
  context?: UiBlockActionContext;
}

export const UiBlockList: React.FC<UiBlockListProps> = ({
  blocks,
  registry = defaultUiBlockRegistry,
  context,
}) => {
  if (!blocks || blocks.length === 0) return null;

  return (
    <>
      {blocks.map((block) => {
        const Component = registry.get(block.type);
        if (!Component) return null;
        return <Component key={block.id} block={block} context={context} />;
      })}
    </>
  );
};
