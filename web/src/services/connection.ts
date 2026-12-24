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

function decodeJwtPayload(token: string): Record<string, unknown> | null {
  const parts = token.trim().split('.');
  if (parts.length !== 3 || !parts[1]) return null;
  try {
    const base64 = parts[1].replace(/-/g, '+').replace(/_/g, '/');
    const padded = base64 + '='.repeat((4 - (base64.length % 4)) % 4);
    const binary =
      typeof atob === 'function'
        ? atob(padded)
        : typeof Buffer !== 'undefined'
          ? Buffer.from(padded, 'base64').toString('binary')
          : '';
    if (!binary) return null;
    const bytes = Uint8Array.from(binary, (c) => c.charCodeAt(0));
    const jsonText = new TextDecoder().decode(bytes);
    const parsed = JSON.parse(jsonText) as unknown;
    return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

export function parseAuthUserFromJwt(token: string): AuthUserMeta | null {
  const claims = decodeJwtPayload(token);
  if (!claims) return null;
  const sub = typeof claims.sub === 'string' ? claims.sub.trim() : '';
  const tenantId = typeof claims.tenant_id === 'string' ? claims.tenant_id.trim() : '';
  const rawRoles = claims.tenant_roles;
  if (!sub || !tenantId || !Array.isArray(rawRoles) || rawRoles.length === 0) {
    return null;
  }
  const roles = rawRoles.map((r) => String(r).trim()).filter(Boolean);
  if (roles.length === 0) return null;
  const expiresAt = typeof claims.exp === 'number' && Number.isFinite(claims.exp) ? claims.exp : 0;
  return { userId: sub, tenantId, roles, expiresAt };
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
      authUser = readStoredAuthUser() ?? parseAuthUserFromJwt(token);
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
  const trimmedToken = config.token.trim();
  const resolvedAuthUser = trimmedToken
    ? (config.authUser ?? parseAuthUserFromJwt(trimmedToken))
    : null;
  const normalized: ConnectionConfig = {
    apiBase: config.apiBase.trim().replace(/\/$/, ''),
    token: trimmedToken,
    workspaceName: config.workspaceName.trim() || '山水编辑部',
    dataModeLabel: config.dataModeLabel.trim(),
    authUser: resolvedAuthUser,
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
