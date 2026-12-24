import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { history } from 'umi';
import { ApiHttpError, deleteRemoteSession, fetchMetricsStatus } from '@/services/api';
import {
  clearStoredToken,
  loadConnectionConfig,
  saveConnectionConfig,
} from '@/services/connection';
import {
  buildSessionScopeId,
  clearStoredSessions,
  createEmptySession,
  loadStoredSessions,
  resolveSessionScope,
  saveStoredSessions,
  type SessionScope,
} from '@/services/sessions';
import type { AttachmentRef, DataSourceStatus } from '@/types/protocol';
import type { ChatSession, ConnectionConfig } from '@/types/uiBlocks';

interface SessionBucket {
  scopeId: string | null;
  scope: SessionScope | null;
  items: ChatSession[];
  activeId: string;
}

function createBucketForScope(scope: SessionScope | null): SessionBucket {
  const items = loadStoredSessions(scope);
  return {
    scopeId: buildSessionScopeId(scope),
    scope,
    items,
    activeId: items[0]?.id ?? createEmptySession().id,
  };
}

interface WorkbenchContextValue {
  connection: ConnectionConfig;
  identityScopeKey: string;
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
  const currentScope = useMemo(() => resolveSessionScope(connection), [connection]);
  const currentScopeId = useMemo(() => buildSessionScopeId(currentScope), [currentScope]);
  const [sessionBucket, setSessionBucket] = useState<SessionBucket>(() =>
    createBucketForScope(resolveSessionScope(loadConnectionConfig())),
  );
  const [dataSourceStatus, setDataSourceStatus] = useState<DataSourceStatus | null>(null);
  const [dataSourceError, setDataSourceError] = useState(false);
  const [pendingMount, setPendingMount] = useState<{
    sessionId: string;
    refs: AttachmentRef[];
  } | null>(null);

  const resetForUnauthenticated = useCallback((prevScope: SessionScope | null) => {
    if (prevScope?.isGuest) {
      clearStoredSessions(prevScope);
    }
    clearStoredToken();
    setDataSourceStatus(null);
    setDataSourceError(false);
    setPendingMount(null);
    setSessionBucket(createBucketForScope(null));
  }, []);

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
        resetForUnauthenticated(currentScope);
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
  }, [connection.apiBase, connection.token, currentScope, resetForUnauthenticated]);

  useEffect(() => {
    void refreshDataSourceStatus();
  }, [refreshDataSourceStatus]);

  // 当身份作用域（租户 + 用户）变化时，原子切换对应会话桶，严禁跨账号/跨租户残留
  useEffect(() => {
    if (sessionBucket.scopeId !== currentScopeId) {
      setSessionBucket(createBucketForScope(currentScope));
      setPendingMount(null);
    }
  }, [currentScope, currentScopeId, sessionBucket.scopeId]);

  // 仅当内存会话桶与当前登录身份完全一致时才落盘，杜绝切换瞬间的竞态串写
  useEffect(() => {
    if (!sessionBucket.scope || sessionBucket.scopeId !== currentScopeId) {
      return;
    }
    saveStoredSessions(sessionBucket.scope, sessionBucket.items);
  }, [sessionBucket, currentScopeId]);

  const sessions = sessionBucket.items;
  const activeSessionId = sessionBucket.activeId;

  // 确保 activeSession 始终指向有效会话
  const activeSession = useMemo(() => {
    return sessions.find((s) => s.id === activeSessionId) ?? sessions[0] ?? createEmptySession();
  }, [sessions, activeSessionId]);

  useEffect(() => {
    if (activeSession.id !== activeSessionId) {
      setSessionBucket((prev) => ({ ...prev, activeId: activeSession.id }));
    }
  }, [activeSession.id, activeSessionId]);

  const updateConnection = useCallback(
    (next: ConnectionConfig) => {
      const saved = saveConnectionConfig(next);
      const nextScope = resolveSessionScope(saved);
      const nextScopeId = buildSessionScopeId(nextScope);
      if (nextScopeId !== currentScopeId) {
        if (currentScope?.isGuest) {
          clearStoredSessions(currentScope);
        }
        setDataSourceStatus(null);
        setDataSourceError(false);
        setPendingMount(null);
        setSessionBucket(createBucketForScope(nextScope));
      }
      setConnection(saved);
    },
    [currentScope, currentScopeId],
  );

  const logoutToken = useCallback(() => {
    resetForUnauthenticated(currentScope);
    setConnection((prev) => ({ ...prev, token: '', authUser: null }));
    history.replace('/login');
  }, [currentScope, resetForUnauthenticated]);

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
    setSessionBucket((prev) => ({ ...prev, activeId: id }));
  }, []);

  const createNewSession = useCallback((): ChatSession => {
    const existingEmpty = sessionBucket.items.find(
      (s) => s.messages.length === 0 && s.status === 'ready',
    );
    if (existingEmpty) {
      setSessionBucket((prev) => ({ ...prev, activeId: existingEmpty.id }));
      return existingEmpty;
    }
    const created = createEmptySession();
    setSessionBucket((prev) => ({
      ...prev,
      items: [created, ...prev.items],
      activeId: created.id,
    }));
    return created;
  }, [sessionBucket.items]);

  const updateSession = useCallback(
    (id: string, updater: (prev: ChatSession) => ChatSession) => {
      setSessionBucket((prev) => ({
        ...prev,
        items: prev.items.map((session) => (session.id === id ? updater(session) : session)),
      }));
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
      setSessionBucket((prev) => {
        const remaining = prev.items.filter((item) => item.id !== id);
        if (remaining.length === 0) {
          const fresh = createEmptySession();
          return { ...prev, items: [fresh], activeId: fresh.id };
        }
        return {
          ...prev,
          items: remaining,
          activeId: id === prev.activeId ? remaining[0].id : prev.activeId,
        };
      });
    },
    [connection.apiBase, connection.token],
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

  const identityScopeKey = currentScopeId ?? 'anonymous';

  const value = useMemo<WorkbenchContextValue>(
    () => ({
      connection,
      identityScopeKey,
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
      identityScopeKey,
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
