import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { history } from 'umi';
import { ApiHttpError, deleteRemoteSession, fetchMetricsStatus } from '@/services/api';
import {
  clearStoredToken,
  loadConnectionConfig,
  saveConnectionConfig,
} from '@/services/connection';
import {
  createEmptySession,
  loadStoredSessions,
  saveStoredSessions,
} from '@/services/sessions';
import type { AttachmentRef, DataSourceStatus } from '@/types/protocol';
import type { ChatSession, ConnectionConfig } from '@/types/uiBlocks';

interface WorkbenchContextValue {
  connection: ConnectionConfig;
  updateConnection: (next: ConnectionConfig) => void;
  logoutToken: () => void;
  goToLogin: () => void;
  sessions: ChatSession[];
  activeSessionId: string;
  activeSession: ChatSession;
  selectSession: (id: string) => void;
  createNewSession: () => ChatSession;
  deleteSession: (id: string) => Promise<void>;
  updateSession: (id: string, updater: (prev: ChatSession) => ChatSession) => void;
  activeSourceLabel: string;
  dataSourceStatus: DataSourceStatus | null;
  dataSourceHealthy: boolean;
  refreshDataSourceStatus: () => Promise<void>;
  mountAttachmentsToNewSession: (refs: AttachmentRef[]) => void;
  consumePendingMountAttachments: () => { sessionId: string; refs: AttachmentRef[] } | null;
}

const WorkbenchContext = createContext<WorkbenchContextValue | null>(null);

export const WorkbenchProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [connection, setConnection] = useState<ConnectionConfig>(() => loadConnectionConfig());
  const [sessions, setSessions] = useState<ChatSession[]>(() => loadStoredSessions());
  const [activeSessionId, setActiveSessionId] = useState<string>(() => {
    const initial = loadStoredSessions();
    return initial[0]?.id ?? createEmptySession().id;
  });
  const [dataSourceStatus, setDataSourceStatus] = useState<DataSourceStatus | null>(null);
  const [dataSourceError, setDataSourceError] = useState(false);
  const [pendingMount, setPendingMount] = useState<{
    sessionId: string;
    refs: AttachmentRef[];
  } | null>(null);

  const refreshDataSourceStatus = useCallback(async () => {
    const trimmedToken = connection.token.trim();
    if (
      !trimmedToken ||
      (typeof window !== 'undefined' && window.location.pathname === '/login')
    ) {
      setDataSourceStatus(null);
      setDataSourceError(false);
      return;
    }
    try {
      const status = await fetchMetricsStatus({
        apiBase: connection.apiBase,
        token: trimmedToken,
      });
      setDataSourceStatus(status);
      setDataSourceError(false);
    } catch (err) {
      setDataSourceStatus(null);
      setDataSourceError(true);
      if (err instanceof ApiHttpError && err.status === 401) {
        clearStoredToken();
        setConnection((prev) => ({ ...prev, token: '', authUser: null }));
        if (typeof window !== 'undefined' && window.location.pathname !== '/login') {
          const target = `${window.location.pathname}${window.location.search}`;
          const params = new URLSearchParams({ expired: '1' });
          if (target && target !== '/' && target !== '/assistant') {
            params.set('redirect', target);
          }
          history.replace(`/login?${params.toString()}`);
        }
      }
    }
  }, [connection.apiBase, connection.token]);

  useEffect(() => {
    void refreshDataSourceStatus();
  }, [refreshDataSourceStatus]);

  useEffect(() => {
    saveStoredSessions(sessions);
  }, [sessions]);

  // 确保 activeSessionId 始终指向有效会话
  const activeSession = useMemo(() => {
    return sessions.find((s) => s.id === activeSessionId) ?? sessions[0] ?? createEmptySession();
  }, [sessions, activeSessionId]);

  useEffect(() => {
    if (activeSession.id !== activeSessionId) {
      setActiveSessionId(activeSession.id);
    }
  }, [activeSession.id, activeSessionId]);

  const updateConnection = useCallback((next: ConnectionConfig) => {
    const saved = saveConnectionConfig(next);
    setConnection(saved);
  }, []);

  const logoutToken = useCallback(() => {
    clearStoredToken();
    setDataSourceStatus(null);
    setDataSourceError(false);
    setConnection((prev) => ({ ...prev, token: '', authUser: null }));
    history.replace('/login');
  }, []);

  const goToLogin = useCallback(() => {
    const target =
      typeof window !== 'undefined' ? `${window.location.pathname}${window.location.search}` : '';
    const query =
      target && target !== '/' && target !== '/assistant' && !target.startsWith('/login')
        ? `?redirect=${encodeURIComponent(target)}`
        : '';
    history.replace(`/login${query}`);
  }, []);

  const selectSession = useCallback((id: string) => {
    setActiveSessionId(id);
  }, []);

  const createNewSession = useCallback((): ChatSession => {
    const existingEmpty = sessions.find(
      (s) => s.messages.length === 0 && s.status === 'ready',
    );
    if (existingEmpty) {
      setActiveSessionId(existingEmpty.id);
      return existingEmpty;
    }
    const created = createEmptySession();
    setSessions((prev) => [created, ...prev]);
    setActiveSessionId(created.id);
    return created;
  }, [sessions]);

  const updateSession = useCallback(
    (id: string, updater: (prev: ChatSession) => ChatSession) => {
      setSessions((prev) =>
        prev.map((session) => (session.id === id ? updater(session) : session)),
      );
    },
    [],
  );

  const deleteSession = useCallback(
    async (id: string) => {
      // 尝试同步清理远端 Checkpoint（失败不阻断本地清理）
      try {
        await deleteRemoteSession(
          { apiBase: connection.apiBase, token: connection.token },
          id,
        );
      } catch {
        // 忽略远端清理异常
      }
      setSessions((prev) => {
        const remaining = prev.filter((item) => item.id !== id);
        if (remaining.length === 0) {
          const fresh = createEmptySession();
          setActiveSessionId(fresh.id);
          return [fresh];
        }
        if (id === activeSessionId) {
          setActiveSessionId(remaining[0].id);
        }
        return remaining;
      });
    },
    [activeSessionId, connection.apiBase, connection.token],
  );

  const dataSourceHealthy = Boolean(dataSourceStatus?.connected) && !dataSourceError;

  const activeSourceLabel = useMemo(() => {
    if (dataSourceStatus?.label) return dataSourceStatus.label;
    if (dataSourceError) return '数据源未连接';
    if (connection.token.trim()) return '检测数据源中…';
    return '未配置访问令牌';
  }, [connection.token, dataSourceError, dataSourceStatus]);

  const mountAttachmentsToNewSession = useCallback(
    (refs: AttachmentRef[]) => {
      if (!refs.length) return;
      const target = createNewSession();
      setPendingMount({ sessionId: target.id, refs: refs.slice(0, 10) });
      history.push('/assistant');
    },
    [createNewSession],
  );

  const consumePendingMountAttachments = useCallback(() => {
    if (!pendingMount) return null;
    const current = pendingMount;
    setPendingMount(null);
    return current;
  }, [pendingMount]);

  const value = useMemo<WorkbenchContextValue>(
    () => ({
      connection,
      updateConnection,
      logoutToken,
      goToLogin,
      sessions,
      activeSessionId: activeSession.id,
      activeSession,
      selectSession,
      createNewSession,
      deleteSession,
      updateSession,
      activeSourceLabel,
      dataSourceStatus,
      dataSourceHealthy,
      refreshDataSourceStatus,
      mountAttachmentsToNewSession,
      consumePendingMountAttachments,
    }),
    [
      connection,
      updateConnection,
      logoutToken,
      goToLogin,
      sessions,
      activeSession,
      selectSession,
      createNewSession,
      deleteSession,
      updateSession,
      activeSourceLabel,
      dataSourceStatus,
      dataSourceHealthy,
      refreshDataSourceStatus,
      mountAttachmentsToNewSession,
      consumePendingMountAttachments,
    ],
  );

  return <WorkbenchContext.Provider value={value}>{children}</WorkbenchContext.Provider>;
};

export function useWorkbench(): WorkbenchContextValue {
  const ctx = useContext(WorkbenchContext);
  if (!ctx) {
    throw new Error('useWorkbench 必须在 WorkbenchProvider 内使用');
  }
  return ctx;
}
