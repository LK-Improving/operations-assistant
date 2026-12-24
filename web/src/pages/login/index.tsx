import React, { useMemo, useState } from 'react';
import {
  AlertCircle,
  BarChart2,
  Eye,
  EyeOff,
  FileText,
  Loader2,
  ShieldCheck,
  User,
  XCircle,
} from 'lucide-react';
import { history, useLocation } from 'umi';
import { BrandLogo } from '@/components/BrandLogo';
import { useWorkbench } from '@/context/WorkbenchContext';
import { loginAsGuest, loginWithPassword } from '@/services/api';

const HIGHLIGHTS = [
  {
    icon: BarChart2,
    title: '核心指标与异动归因',
    description: '直连业务数仓与本地沙箱，自动拆解转化率与渠道贡献',
  },
  {
    icon: FileText,
    title: '可追溯的运营口径引用',
    description: '每条分析结论均附带标准文档来源，确保数据统计口径一致',
  },
  {
    icon: ShieldCheck,
    title: '人工确认写入正式报表',
    description: '关键复盘报告发布前触发审批卡片，保障生产数据安全',
  },
];

export function resolveSafeRedirect(search: string): string {
  const params = new URLSearchParams(search);
  const raw = (params.get('redirect') || '').trim();
  if (!raw || !raw.startsWith('/') || raw.startsWith('//') || raw.startsWith('/login')) {
    return '/assistant';
  }
  return raw;
}

export default function LoginPage() {
  const location = useLocation();
  const { connection, updateConnection } = useWorkbench();

  const initialUsername =
    connection.authUser?.userId && connection.authUser.userId !== 'guest'
      ? connection.authUser.userId
      : '';
  const [username, setUsername] = useState(initialUsername);
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [loading, setLoading] = useState(false);
  const [guestLoading, setGuestLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');
  const busy = loading || guestLoading;

  const isExpired = useMemo(() => {
    const params = new URLSearchParams(location.search);
    return params.get('expired') === '1';
  }, [location.search]);

  const redirectTarget = useMemo(() => resolveSafeRedirect(location.search), [location.search]);

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    const trimmedUser = username.trim();
    if (!trimmedUser || !password) {
      setErrorMsg('请输入账号和密码。');
      return;
    }
    setLoading(true);
    setErrorMsg('');
    try {
      const result = await loginWithPassword(connection.apiBase, trimmedUser, password);
      updateConnection({
        ...connection,
        token: result.access_token,
        authUser: {
          userId: result.user_id,
          tenantId: result.tenant_id,
          roles: result.tenant_roles,
          expiresAt: result.expires_at,
        },
      });
      setPassword('');
      history.replace(redirectTarget);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : '登录失败，请确认后端服务已启动。');
    } finally {
      setLoading(false);
    }
  }

  async function handleGuestLogin() {
    setGuestLoading(true);
    setErrorMsg('');
    try {
      const result = await loginAsGuest(connection.apiBase);
      updateConnection({
        ...connection,
        token: result.access_token,
        authUser: {
          userId: result.user_id,
          tenantId: result.tenant_id,
          roles: result.tenant_roles,
          expiresAt: result.expires_at,
        },
      });
      setPassword('');
      history.replace(redirectTarget);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : '访客登录失败，请确认后端服务已启动。');
    } finally {
      setGuestLoading(false);
    }
  }

  return (
    <div className="min-h-screen w-full flex flex-col lg:flex-row bg-canvas-bg text-on-surface">
      {/* 左侧品牌与价值说明栏（深墨绿 #123128） */}
      <aside className="hidden lg:flex lg:w-[41.5%] lg:min-w-[420px] lg:max-w-[620px] bg-sidebar-bg text-on-sidebar flex-col px-10 xl:px-14 py-9 shrink-0 select-none">
        <div className="flex items-center gap-md">
          <BrandLogo />
          <span className="font-headline text-headline-md text-on-sidebar leading-none whitespace-nowrap">
            运营助手
          </span>
        </div>

        <div className="my-auto pt-12 pb-6 max-w-[440px]">
          <h1 className="m-0 font-headline text-[24px] leading-[34px] font-semibold tracking-[-0.2px] text-on-sidebar">
            数据洞察与运营分析工作台
          </h1>
          <p className="m-0 mt-md font-body text-[14px] leading-[23px] text-on-sidebar-muted">
            面向企业运营团队的对话式分析平台，将核心指标查询、业务口径检索与复盘报告审批收拢于同一工作流。
          </p>

          <div className="border-t border-on-sidebar/15 my-7" aria-hidden="true" />

          <ul className="m-0 p-0 list-none flex flex-col gap-5">
            {HIGHLIGHTS.map((item) => {
              const Icon = item.icon;
              return (
                <li key={item.title} className="flex items-start gap-md">
                  <div
                    className="w-9 h-9 rounded-lg border border-on-sidebar/15 bg-on-sidebar/[0.04] flex items-center justify-center shrink-0 text-on-sidebar/90 mt-0.5"
                    aria-hidden="true"
                  >
                    <Icon className="w-[17px] h-[17px]" />
                  </div>
                  <div className="min-w-0">
                    <div className="font-headline text-[14px] leading-[20px] font-semibold text-on-sidebar">
                      {item.title}
                    </div>
                    <p className="m-0 mt-1 font-body text-[13px] leading-[19px] text-on-sidebar-muted">
                      {item.description}
                    </p>
                  </div>
                </li>
              );
            })}
          </ul>
        </div>

        <div className="h-4" aria-hidden="true" />
      </aside>

      {/* 右侧登录表单区（暖白底 #F7F7F4） */}
      <main className="flex-1 min-w-0 flex flex-col items-center justify-center px-lg py-2xl">
        {/* 窄屏顶部品牌标识 */}
        <div className="flex lg:hidden items-center gap-sm mb-2xl">
          <div className="rounded-md bg-sidebar-bg p-0.5">
            <BrandLogo />
          </div>
          <span className="font-headline text-headline-lg text-sidebar-bg">运营助手</span>
        </div>

        <section
          aria-labelledby="login-page-title"
          className="w-full max-w-[440px] bg-surface border border-border-subtle rounded-lg px-8 sm:px-10 py-9 shadow-[0_1px_2px_rgba(18,49,40,0.03)]"
        >
          <h2
            id="login-page-title"
            className="m-0 font-headline text-[22px] leading-[30px] font-semibold text-on-surface"
          >
            登录
          </h2>

          {isExpired && !errorMsg ? (
            <div
              role="status"
              className="mt-lg flex items-center gap-xs rounded border border-warning-border bg-warning-container px-md py-sm text-label-sm text-on-warning-container"
            >
              <AlertCircle className="w-4 h-4 shrink-0" aria-hidden="true" />
              <span>登录状态已过期，请重新登录。</span>
            </div>
          ) : null}

          <form onSubmit={handleSubmit} className="mt-6 flex flex-col gap-5">
            <div>
              <label
                htmlFor="login-username"
                className="block font-label text-[13px] leading-[18px] font-medium text-on-surface mb-sm"
              >
                邮箱 / 账号
              </label>
              <input
                id="login-username"
                name="username"
                type="text"
                autoComplete="username"
                autoFocus
                value={username}
                onChange={(e) => {
                  setUsername(e.target.value);
                  setErrorMsg('');
                }}
                placeholder="请输入账号"
                className="w-full h-11 rounded border border-border-subtle bg-surface px-md text-body-md text-on-surface placeholder:text-on-surface-muted/70 focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/15 transition-colors duration-state-change"
              />
            </div>

            <div>
              <label
                htmlFor="login-password"
                className="block font-label text-[13px] leading-[18px] font-medium text-on-surface mb-sm"
              >
                密码
              </label>
              <div className="relative">
                <input
                  id="login-password"
                  name="password"
                  type={showPassword ? 'text' : 'password'}
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => {
                    setPassword(e.target.value);
                    setErrorMsg('');
                  }}
                  placeholder="请输入密码"
                  className="w-full h-11 rounded border border-border-subtle bg-surface pl-md pr-11 text-body-md text-on-surface placeholder:text-on-surface-muted/70 focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/15 transition-colors duration-state-change"
                />
                <button
                  type="button"
                  aria-label={showPassword ? '隐藏密码' : '显示密码'}
                  onClick={() => setShowPassword((prev) => !prev)}
                  className="absolute right-2.5 top-1/2 -translate-y-1/2 p-xs rounded text-on-surface-muted hover:text-on-surface transition-colors duration-state-change"
                >
                  {showPassword ? (
                    <EyeOff className="w-[18px] h-[18px]" aria-hidden="true" />
                  ) : (
                    <Eye className="w-[18px] h-[18px]" aria-hidden="true" />
                  )}
                </button>
              </div>
            </div>

            {errorMsg ? (
              <div
                role="alert"
                className="flex items-center gap-xs rounded border border-error-border bg-error-container px-md py-sm text-label-sm text-error"
              >
                <XCircle className="w-4 h-4 shrink-0" aria-hidden="true" />
                <span>{errorMsg}</span>
              </div>
            ) : null}

            <button
              type="submit"
              disabled={busy}
              className="mt-1 w-full h-11 inline-flex items-center justify-center gap-sm rounded bg-primary text-on-primary hover:bg-primary-hover disabled:opacity-60 font-label text-label-lg font-medium transition-colors duration-state-change focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/35"
            >
              {loading ? <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" /> : null}
              <span>{loading ? '登录中…' : '登录'}</span>
            </button>
          </form>

          <div className="my-5 flex items-center gap-md" aria-hidden="true">
            <div className="flex-1 h-px bg-border-subtle" />
            <span className="font-label text-[12px] text-on-surface-muted">或</span>
            <div className="flex-1 h-px bg-border-subtle" />
          </div>

          <button
            type="button"
            disabled={busy}
            onClick={handleGuestLogin}
            className="w-full h-11 inline-flex items-center justify-center gap-sm rounded border border-border-subtle bg-surface text-on-surface hover:bg-surface-subtle hover:border-primary/40 disabled:opacity-60 font-label text-label-lg font-medium transition-colors duration-state-change focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/30"
          >
            {guestLoading ? (
              <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
            ) : (
              <User className="w-4 h-4 text-on-surface-muted" aria-hidden="true" />
            )}
            <span>{guestLoading ? '正在进入访客模式…' : '访客登录（只读体验）'}</span>
          </button>
        </section>
      </main>
    </div>
  );
}
