import type { AuthUserMeta, ConnectionConfig } from '@/types/uiBlocks';

const TOKEN_STORAGE_KEY = 'ops-auth-token';
const AUTH_USER_STORAGE_KEY = 'ops-auth-user';
const CONFIG_STORAGE_KEY = 'ops-workbench-connection-meta';

interface StoredMeta {
  apiBase?: string;
  workspaceName?: string;
  dataModeLabel?: string;
}

function getEnvApiBase(): string {
  return (process.env.UMI_APP_API_BASE || '').trim().replace(/\/$/, '');
}

function readStoredMeta(): StoredMeta {
  if (typeof window === 'undefined') return {};
  try {
    const raw = window.localStorage.getItem(CONFIG_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as StoredMeta;
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

function readStoredAuthUser(): AuthUserMeta | null {
  if (typeof window === 'undefined') return null;
  try {
    const raw = window.sessionStorage.getItem(AUTH_USER_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as AuthUserMeta;
    if (!parsed || typeof parsed.userId !== 'string' || !Array.isArray(parsed.roles)) {
      return null;
    }
    return parsed;
  } catch {
    return null;
  }
}

export function loadConnectionConfig(): ConnectionConfig {
  const meta = readStoredMeta();
  let token = '';
  let authUser: AuthUserMeta | null = null;
  if (typeof window !== 'undefined') {
    const sessionToken = window.sessionStorage.getItem(TOKEN_STORAGE_KEY);
    if (sessionToken !== null && sessionToken.trim()) {
      token = sessionToken.trim();
      authUser = readStoredAuthUser();
    }
  }
  return {
    apiBase: (meta.apiBase ?? getEnvApiBase()).trim().replace(/\/$/, ''),
    token,
    workspaceName: (meta.workspaceName || '山水编辑部').trim(),
    dataModeLabel: (meta.dataModeLabel || '').trim(),
    authUser,
  };
}

export function saveConnectionConfig(config: ConnectionConfig): ConnectionConfig {
  const normalized: ConnectionConfig = {
    apiBase: config.apiBase.trim().replace(/\/$/, ''),
    token: config.token.trim(),
    workspaceName: config.workspaceName.trim() || '山水编辑部',
    dataModeLabel: config.dataModeLabel.trim(),
    authUser: config.token.trim() ? (config.authUser ?? null) : null,
  };

  if (typeof window !== 'undefined') {
    if (normalized.token) {
      window.sessionStorage.setItem(TOKEN_STORAGE_KEY, normalized.token);
      if (normalized.authUser) {
        window.sessionStorage.setItem(AUTH_USER_STORAGE_KEY, JSON.stringify(normalized.authUser));
      } else {
        window.sessionStorage.removeItem(AUTH_USER_STORAGE_KEY);
      }
    } else {
      window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
      window.sessionStorage.removeItem(AUTH_USER_STORAGE_KEY);
    }
    const meta: StoredMeta = {
      apiBase: normalized.apiBase,
      workspaceName: normalized.workspaceName,
      dataModeLabel: normalized.dataModeLabel,
    };
    window.localStorage.setItem(CONFIG_STORAGE_KEY, JSON.stringify(meta));
  }
  return normalized;
}

export function clearStoredToken(): void {
  if (typeof window !== 'undefined') {
    window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    window.sessionStorage.removeItem(AUTH_USER_STORAGE_KEY);
  }
}
