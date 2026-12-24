import { emptyOperationsView } from '@/types/protocol';
import type { ChatSession } from '@/types/uiBlocks';

const SESSIONS_STORAGE_KEY = 'ops-workbench-sessions-v2';
const MAX_STORED_SESSIONS = 30;

export function createEmptySession(): ChatSession {
  const now = Date.now();
  return {
    id: typeof crypto !== 'undefined' && crypto.randomUUID ? crypto.randomUUID() : `sess-${now}`,
    title: '新对话',
    subtitle: '等待提问',
    status: 'ready',
    messages: [],
    operations: emptyOperationsView,
    createdAt: now,
    updatedAt: now,
  };
}

export function loadStoredSessions(): ChatSession[] {
  if (typeof window === 'undefined') return [createEmptySession()];
  try {
    const raw = window.localStorage.getItem(SESSIONS_STORAGE_KEY);
    if (!raw) return [createEmptySession()];
    const parsed = JSON.parse(raw) as ChatSession[];
    if (!Array.isArray(parsed) || parsed.length === 0) {
      return [createEmptySession()];
    }
    // 恢复中断状态并兼容归一化历史 waiting_approval，避免页面刷新后卡在 running
    return parsed.map((session) => {
      const rawStatus = session.status as string;
      const normalizedStatus =
        rawStatus === 'running'
          ? 'ready'
          : rawStatus === 'waiting_approval'
            ? 'awaiting_approval'
            : session.status;
      return {
        ...session,
        status: normalizedStatus,
        messages: (session.messages ?? []).map((msg) => {
          if (msg.role !== 'assistant') return msg;
          const msgStatus = msg.meta?.status as string;
          if (msgStatus === 'streaming') {
            return { ...msg, meta: { ...msg.meta, status: 'completed' } };
          }
          if (msgStatus === 'waiting_approval') {
            return { ...msg, meta: { ...msg.meta, status: 'awaiting_approval' } };
          }
          return msg;
        }),
      };
    });
  } catch {
    return [createEmptySession()];
  }
}

export function saveStoredSessions(sessions: ChatSession[]): void {
  if (typeof window === 'undefined') return;
  try {
    const trimmed = sessions.slice(0, MAX_STORED_SESSIONS);
    window.localStorage.setItem(SESSIONS_STORAGE_KEY, JSON.stringify(trimmed));
  } catch {
    // 忽略配额溢出，避免阻断对话
  }
}

export interface SessionGroup {
  label: string;
  items: ChatSession[];
}

export function groupSessionsByRecency(sessions: ChatSession[], now = Date.now()): SessionGroup[] {
  const startOfToday = new Date(now);
  startOfToday.setHours(0, 0, 0, 0);
  const todayMs = startOfToday.getTime();
  const yesterdayMs = todayMs - 24 * 60 * 60 * 1000;
  const sevenDaysMs = todayMs - 7 * 24 * 60 * 60 * 1000;

  const groups: Record<string, ChatSession[]> = {
    今天: [],
    昨天: [],
    '近 7 天': [],
    更早: [],
  };

  const sorted = [...sessions].sort((a, b) => b.updatedAt - a.updatedAt);
  for (const session of sorted) {
    if (session.updatedAt >= todayMs) {
      groups['今天'].push(session);
    } else if (session.updatedAt >= yesterdayMs) {
      groups['昨天'].push(session);
    } else if (session.updatedAt >= sevenDaysMs) {
      groups['近 7 天'].push(session);
    } else {
      groups['更早'].push(session);
    }
  }

  return Object.entries(groups)
    .filter(([, items]) => items.length > 0)
    .map(([label, items]) => ({ label, items }));
}

export function formatSessionTimestamp(ts: number, now = Date.now()): string {
  const date = new Date(ts);
  const startOfToday = new Date(now);
  startOfToday.setHours(0, 0, 0, 0);
  const yesterdayMs = startOfToday.getTime() - 24 * 60 * 60 * 1000;

  const hh = String(date.getHours()).padStart(2, '0');
  const mm = String(date.getMinutes()).padStart(2, '0');
  if (ts >= yesterdayMs) {
    return `${hh}:${mm}`;
  }
  return `${date.getMonth() + 1}月${date.getDate()}日`;
}
