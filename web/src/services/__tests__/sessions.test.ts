import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import {
  buildSessionScopeId,
  buildSessionStorageKey,
  clearStoredSessions,
  createEmptySession,
  LEGACY_UNSCOPED_SESSIONS_KEY,
  loadStoredSessions,
  resolveSessionScope,
  saveStoredSessions,
  type SessionScope,
} from '@/services/sessions';
import type { ConnectionConfig } from '@/types/uiBlocks';

function makeMemoryStorage(): Storage {
  const map = new Map<string, string>();
  return {
    get length() {
      return map.size;
    },
    clear() {
      map.clear();
    },
    getItem(key: string) {
      return map.has(key) ? (map.get(key) ?? null) : null;
    },
    key(index: number) {
      return Array.from(map.keys())[index] ?? null;
    },
    removeItem(key: string) {
      map.delete(key);
    },
    setItem(key: string, value: string) {
      map.set(key, String(value));
    },
  };
}

function makeFakeJwt(claims: Record<string, unknown>): string {
  const encode = (obj: Record<string, unknown>) =>
    Buffer.from(JSON.stringify(obj), 'utf-8')
      .toString('base64')
      .replace(/\+/g, '-')
      .replace(/\//g, '_')
      .replace(/=+$/, '');
  return `${encode({ alg: 'RS256', typ: 'JWT' })}.${encode(claims)}.sig`;
}

describe('sessions tenant & user isolation', () => {
  const originalWindow = globalThis.window;
  let localStore: Storage;
  let sessionStore: Storage;

  beforeEach(() => {
    localStore = makeMemoryStorage();
    sessionStore = makeMemoryStorage();
    Object.defineProperty(globalThis, 'window', {
      value: { localStorage: localStore, sessionStorage: sessionStore },
      configurable: true,
      writable: true,
    });
  });

  afterEach(() => {
    Object.defineProperty(globalThis, 'window', {
      value: originalWindow,
      configurable: true,
      writable: true,
    });
  });

  it('isolates stored sessions across users and tenants and clears legacy unscoped key', () => {
    const adminA: SessionScope = { tenantId: 'tenant-a', userId: 'admin', isGuest: false };
    const userA: SessionScope = { tenantId: 'tenant-a', userId: 'user', isGuest: false };
    const guestA: SessionScope = { tenantId: 'tenant-a', userId: 'guest', isGuest: true };
    const adminB: SessionScope = { tenantId: 'tenant-b', userId: 'admin', isGuest: false };

    // 模拟历史未隔离全局 key 中残留的 admin 对话
    localStore.setItem(
      LEGACY_UNSCOPED_SESSIONS_KEY,
      JSON.stringify([{ ...createEmptySession(), id: 'legacy-admin', title: '吴敏强购买记录' }]),
    );

    const adminSession = { ...createEmptySession(), id: 'sess-admin-1', title: '管理员内部复盘' };
    saveStoredSessions(adminA, [adminSession]);

    // 切换为 guest / user / tenant-b admin 均不可见 admin 对话，且历史全局 key 被清除
    const guestLoaded = loadStoredSessions(guestA);
    expect(guestLoaded).toHaveLength(1);
    expect(guestLoaded[0].id).not.toBe('sess-admin-1');
    expect(guestLoaded[0].id).not.toBe('legacy-admin');
    expect(guestLoaded[0].messages).toEqual([]);
    expect(localStore.getItem(LEGACY_UNSCOPED_SESSIONS_KEY)).toBeNull();

    const userLoaded = loadStoredSessions(userA);
    expect(userLoaded[0].id).not.toBe('sess-admin-1');

    const adminBLoaded = loadStoredSessions(adminB);
    expect(adminBLoaded[0].id).not.toBe('sess-admin-1');

    // 切回 tenant-a admin 仅恢复自己的会话
    const adminALoaded = loadStoredSessions(adminA);
    expect(adminALoaded).toHaveLength(1);
    expect(adminALoaded[0].id).toBe('sess-admin-1');
    expect(adminALoaded[0].title).toBe('管理员内部复盘');
  });

  it('stores guest sessions only in sessionStorage and clears them on logout', () => {
    const guestA: SessionScope = { tenantId: 'tenant-a', userId: 'guest', isGuest: true };
    const guestSession = { ...createEmptySession(), id: 'sess-guest-1', title: '访客临时提问' };
    saveStoredSessions(guestA, [guestSession]);

    const guestKey = buildSessionStorageKey(guestA)!;
    expect(sessionStore.getItem(guestKey)).toContain('sess-guest-1');
    expect(localStore.getItem(guestKey)).toBeNull();

    expect(loadStoredSessions(guestA)[0].id).toBe('sess-guest-1');

    clearStoredSessions(guestA);
    expect(sessionStore.getItem(guestKey)).toBeNull();
    expect(loadStoredSessions(guestA)[0].id).not.toBe('sess-guest-1');
  });

  it('resolves scope from authUser, falls back to JWT claims, and returns null when logged out', () => {
    const base: ConnectionConfig = {
      apiBase: '',
      token: '',
      workspaceName: '测试',
      dataModeLabel: '',
      authUser: null,
    };
    expect(resolveSessionScope(base)).toBeNull();

    const jwtToken = makeFakeJwt({
      sub: 'user',
      tenant_id: 'tenant-a',
      tenant_roles: ['user'],
      exp: 9999999999,
    });
    const fromJwt = resolveSessionScope({ ...base, token: jwtToken, authUser: null });
    expect(fromJwt).toEqual({ tenantId: 'tenant-a', userId: 'user', isGuest: false });
    expect(buildSessionScopeId(fromJwt)).toBe('tenant-a::user');

    const guestScope = resolveSessionScope({
      ...base,
      token: 'guest-jwt',
      authUser: { userId: 'guest', tenantId: 'tenant-a', roles: ['guest'], expiresAt: 9999 },
    });
    expect(guestScope).toEqual({ tenantId: 'tenant-a', userId: 'guest', isGuest: true });
  });
});
