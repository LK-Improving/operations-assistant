import type { DatasetFacetOption, DatasetFilterCondition } from '@/types/protocol';
import type { SearchFieldConfig, SelectOptionItem } from './config';

export interface RangeFieldValue {
  min?: string;
  max?: string;
}

export interface DateRangeFieldValue {
  start?: string;
  end?: string;
}

export type FieldValue = string | RangeFieldValue | DateRangeFieldValue;
export type SearchFormValues = Record<string, FieldValue>;

function isDateRangeValue(val: FieldValue | undefined): val is DateRangeFieldValue {
  return typeof val === 'object' && val !== null && ('start' in val || 'end' in val);
}

function isRangeValue(val: FieldValue | undefined): val is RangeFieldValue {
  return typeof val === 'object' && val !== null && ('min' in val || 'max' in val);
}

/**
 * 将面向业务用户的「字段名称查询表单」翻译为后端 /datasets/{id}/query 所需的标准筛选条件数组。
 */
export function buildDatasetFilters(
  fields: SearchFieldConfig[],
  values: SearchFormValues,
  colTypeMap?: Record<string, string>,
): DatasetFilterCondition[] {
  const filters: DatasetFilterCondition[] = [];

  for (const field of fields) {
    const raw = values[field.key];
    if (raw === undefined || raw === null) continue;

    if (field.type === 'text') {
      const text = typeof raw === 'string' ? raw.trim() : '';
      if (!text) continue;
      filters.push({
        column: field.column,
        op: field.matchMode ?? 'contains',
        value: text,
      });
      continue;
    }

    if (field.type === 'select') {
      const selected = typeof raw === 'string' ? raw.trim() : '';
      if (!selected) continue;
      filters.push({
        column: field.column,
        op: 'eq',
        value: selected,
      });
      continue;
    }

    if (field.type === 'dateRange') {
      if (!isDateRangeValue(raw)) continue;
      const start = (raw.start ?? '').trim();
      const end = (raw.end ?? '').trim();
      const colType = (colTypeMap?.[field.column] ?? field.columnType ?? '').toUpperCase();
      const isTimestamp = colType.includes('TIMESTAMP');

      if (start) {
        filters.push({
          column: field.column,
          op: 'gte',
          value: isTimestamp && /^\d{4}-\d{2}-\d{2}$/.test(start) ? `${start} 00:00:00` : start,
        });
      }
      if (end) {
        filters.push({
          column: field.column,
          op: 'lte',
          value: isTimestamp && /^\d{4}-\d{2}-\d{2}$/.test(end) ? `${end} 23:59:59` : end,
        });
      }
      continue;
    }

    if (field.type === 'numberRange') {
      if (!isRangeValue(raw)) continue;
      const minText = (raw.min ?? '').trim();
      const maxText = (raw.max ?? '').trim();
      if (minText !== '') {
        const minNum = Number(minText);
        if (Number.isFinite(minNum)) {
          filters.push({ column: field.column, op: 'gte', value: minNum });
        }
      }
      if (maxText !== '') {
        const maxNum = Number(maxText);
        if (Number.isFinite(maxNum)) {
          filters.push({ column: field.column, op: 'lte', value: maxNum });
        }
      }
    }
  }

  return filters;
}

export function countActiveSearchFields(
  fields: SearchFieldConfig[],
  values: SearchFormValues,
): number {
  let count = 0;
  for (const field of fields) {
    const raw = values[field.key];
    if (!raw) continue;
    if (typeof raw === 'string') {
      if (raw.trim()) count += 1;
    } else if (isDateRangeValue(raw)) {
      if ((raw.start ?? '').trim() || (raw.end ?? '').trim()) count += 1;
    } else if (isRangeValue(raw)) {
      if ((raw.min ?? '').trim() || (raw.max ?? '').trim()) count += 1;
    }
  }
  return count;
}

export function extractInitialValuesFromSearch(
  search: string,
  fields: SearchFieldConfig[],
): SearchFormValues {
  const params = new URLSearchParams(search);
  const values: SearchFormValues = {};
  for (const field of fields) {
    if (field.type === 'text' || field.type === 'select') {
      const direct = params.get(field.key) ?? params.get(field.column);
      if (direct && direct.trim()) {
        values[field.key] = direct.trim();
      }
    } else if (field.type === 'dateRange') {
      const start = params.get(`${field.key}_start`) ?? '';
      const end = params.get(`${field.key}_end`) ?? '';
      if (start || end) {
        values[field.key] = { start, end };
      }
    } else if (field.type === 'numberRange') {
      const min = params.get(`${field.key}_min`) ?? '';
      const max = params.get(`${field.key}_max`) ?? '';
      if (min || max) {
        values[field.key] = { min, max };
      }
    }
  }
  return values;
}

export function mergeSelectOptions(
  field: SearchFieldConfig,
  facets: Record<string, DatasetFacetOption[]>,
): SelectOptionItem[] {
  const live = facets[field.column] ?? [];
  const countByVal = new Map<string, number>();
  for (const item of live) {
    countByVal.set(item.value, item.count);
  }

  const merged: SelectOptionItem[] = [];
  const seen = new Set<string>();

  for (const opt of field.options ?? []) {
    seen.add(opt.value);
    merged.push({
      value: opt.value,
      label: field.valueMap?.[opt.value]?.label ?? opt.label,
      count: countByVal.get(opt.value),
    });
  }

  for (const item of live) {
    if (seen.has(item.value)) continue;
    seen.add(item.value);
    merged.push({
      value: item.value,
      label: field.valueMap?.[item.value]?.label ?? item.value,
      count: item.count,
    });
  }

  return merged;
}
