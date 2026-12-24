import React, { useEffect, useMemo, useState } from 'react';
import {
  BookOpen,
  ChevronDown,
  FolderKanban,
  Home,
  ListOrdered,
  LogOut,
  MessageSquare,
  Package,
  RotateCcw,
  Search,
  ShoppingBag,
  Table2,
  User,
  Users,
} from 'lucide-react';
import { history, Link, Outlet, useLocation } from 'umi';
import { BrandLogo } from '@/components/BrandLogo';
import { useWorkbench, WorkbenchProvider } from '@/context/WorkbenchContext';

interface NavLeafItem {
  kind: 'link';
  key: string;
  label: string;
  to: string;
  match: (pathname: string) => boolean;
  icon: React.ComponentType<{ className?: string }>;
}

interface NavGroupItem {
  kind: 'group';
  key: string;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
  children: NavLeafItem[];
}

type NavNode = NavLeafItem | NavGroupItem;

const NAV_NODES: NavNode[] = [
  {
    kind: 'link',
    key: 'overview',
    label: '概览',
    to: '/overview',
    match: (p) => p === '/overview',
    icon: Home,
  },
  {
    kind: 'link',
    key: 'assistant',
    label: '运营助手',
    to: '/assistant',
    match: (p) => p === '/' || p === '/assistant',
    icon: MessageSquare,
  },
  {
    kind: 'group',
    key: 'business',
    label: '业务管理',
    icon: FolderKanban,
    children: [
      {
        kind: 'link',
        key: 'business-orders',
        label: '订单管理',
        to: '/business/orders',
        match: (p) => p === '/business/orders' || p === '/business' || p === '/datasets',
        icon: ShoppingBag,
      },
      {
        kind: 'link',
        key: 'business-order-items',
        label: '订单明细管理',
        to: '/business/order-items',
        match: (p) => p === '/business/order-items',
        icon: ListOrdered,
      },
      {
        kind: 'link',
        key: 'business-refunds',
        label: '退款管理',
        to: '/business/refunds',
        match: (p) => p === '/business/refunds',
        icon: RotateCcw,
      },
      {
        kind: 'link',
        key: 'business-products',
        label: '商品管理',
        to: '/business/products',
        match: (p) => p === '/business/products',
        icon: Package,
      },
      {
        kind: 'link',
        key: 'business-users',
        label: '用户管理',
        to: '/business/users',
        match: (p) => p === '/business/users',
        icon: Users,
      },
      {
        kind: 'link',
        key: 'business-custom',
        label: '自定义数据表',
        to: '/business/custom',
        match: (p) => p === '/business/custom',
        icon: Table2,
      },
    ],
  },
  {
    kind: 'link',
    key: 'knowledge',
    label: '知识库',
    to: '/knowledge',
    match: (p) => p === '/knowledge',
    icon: BookOpen,
  },
  {
    kind: 'link',
    key: 'retrieval',
    label: '检索调试',
    to: '/retrieval',
    match: (p) => p === '/retrieval',
    icon: Search,
  },
];

function resolveBreadcrumbs(pathname: string): string[] {
  for (const node of NAV_NODES) {
    if (node.kind === 'link' && node.match(pathname)) {
      return [node.label];
    }
    if (node.kind === 'group') {
      const child = node.children.find((item) => item.match(pathname));
      if (child) {
        return [node.label, child.label];
      }
    }
  }
  return ['运营助手'];
}

function resolveRoleBadge(roles?: string[]): {
  label: string;
  code: string;
  className: string;
} {
  const list = roles ?? [];
  if (list.includes('admin')) {
    return {
      label: '管理员',
      code: 'admin',
      className: 'bg-primary/10 text-primary border-primary/20',
    };
  }
  if (list.includes('user')) {
    return {
      label: '业务成员',
      code: 'user',
      className: 'bg-surface-subtle text-on-surface border-border-subtle',
    };
  }
  if (list.includes('guest')) {
    return {
      label: '访客',
      code: 'guest',
      className: 'bg-warning-container text-on-warning-container border-warning-border',
    };
  }
  return {
    label: '成员',
    code: list[0] || 'member',
    className: 'bg-surface-subtle text-on-surface-muted border-border-subtle',
  };
}

const ShellContent: React.FC = () => {
  const location = useLocation();
  const { connection, identityScopeKey, logoutToken } = useWorkbench();
  const [userMenuOpen, setUserMenuOpen] = useState(false);
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({
    business: true,
  });

  const breadcrumbs = useMemo(() => resolveBreadcrumbs(location.pathname), [location.pathname]);
  const hasToken = Boolean(connection.token.trim());
  const isLoginPage = location.pathname === '/login';
  const displayName = connection.authUser?.userId || '已登录用户';
  const roleBadge = useMemo(
    () => resolveRoleBadge(connection.authUser?.roles),
    [connection.authUser?.roles],
  );

  useEffect(() => {
    for (const node of NAV_NODES) {
      if (node.kind === 'group' && node.children.some((c) => c.match(location.pathname))) {
        setOpenGroups((prev) => (prev[node.key] ? prev : { ...prev, [node.key]: true }));
      }
    }
  }, [location.pathname]);

  useEffect(() => {
    if (!isLoginPage && !hasToken) {
      const target = `${location.pathname}${location.search}`;
      const query =
        target && target !== '/' && target !== '/assistant'
          ? `?redirect=${encodeURIComponent(target)}`
          : '';
      history.replace(`/login${query}`);
    }
  }, [hasToken, isLoginPage, location.pathname, location.search]);

  if (isLoginPage) {
    return <Outlet />;
  }

  if (!hasToken) {
    return null;
  }

  return (
    <div className="h-screen w-full flex bg-canvas-bg text-on-surface overflow-hidden">
      {/* 1. 最左侧固定主导航栏（宽 220px，深墨绿 #123128） */}
      <aside
        aria-label="主导航"
        style={{ width: '220px', minWidth: '220px' }}
        className="h-full bg-sidebar-bg text-on-sidebar flex flex-col shrink-0 select-none overflow-hidden"
      >
        {/* 顶部 Logo */}
        <div className="px-lg py-xl flex items-center gap-md shrink-0">
          <BrandLogo />
          <div className="font-headline text-headline-md text-on-sidebar leading-none whitespace-nowrap">
            运营助手
          </div>
        </div>

        {/* 导航菜单 */}
        <nav className="flex-1 min-h-0 overflow-y-auto px-md pt-sm pb-xl flex flex-col gap-xs">
          {NAV_NODES.map((node) => {
            if (node.kind === 'link') {
              const Icon = node.icon;
              const active = node.match(location.pathname);
              return (
                <Link
                  key={node.key}
                  to={node.to}
                  aria-current={active ? 'page' : undefined}
                  className={`flex items-center gap-md px-md py-sm rounded transition-colors duration-state-change whitespace-nowrap no-underline ${
                    active
                      ? 'bg-sidebar-active text-on-sidebar'
                      : 'text-on-sidebar-muted hover:text-on-sidebar hover:bg-sidebar-active/50'
                  }`}
                >
                  <Icon className="w-[18px] h-[18px] shrink-0" />
                  <span className="font-label text-label-lg">{node.label}</span>
                </Link>
              );
            }

            const GroupIcon = node.icon;
            const isExpanded = Boolean(openGroups[node.key]);
            const hasActiveChild = node.children.some((c) => c.match(location.pathname));

            return (
              <div key={node.key} className="flex flex-col gap-xs">
                <button
                  type="button"
                  aria-expanded={isExpanded}
                  onClick={() =>
                    setOpenGroups((prev) => ({ ...prev, [node.key]: !prev[node.key] }))
                  }
                  className={`w-full flex items-center justify-between gap-sm px-md py-sm rounded transition-colors duration-state-change whitespace-nowrap text-left ${
                    hasActiveChild && !isExpanded
                      ? 'bg-sidebar-active/80 text-on-sidebar'
                      : hasActiveChild
                        ? 'text-on-sidebar hover:bg-sidebar-active/40'
                        : 'text-on-sidebar-muted hover:text-on-sidebar hover:bg-sidebar-active/40'
                  }`}
                >
                  <span className="inline-flex items-center gap-md min-w-0">
                    <GroupIcon className="w-[18px] h-[18px] shrink-0" />
                    <span className="font-label text-label-lg">{node.label}</span>
                  </span>
                  <ChevronDown
                    className={`w-4 h-4 shrink-0 transition-transform duration-state-change ${
                      isExpanded ? 'rotate-180' : ''
                    }`}
                    aria-hidden="true"
                  />
                </button>

                {isExpanded ? (
                  <div className="ml-[20px] pl-sm border-l border-white/15 flex flex-col gap-[2px]">
                    {node.children.map((child) => {
                      const ChildIcon = child.icon;
                      const childActive = child.match(location.pathname);
                      return (
                        <Link
                          key={child.key}
                          to={child.to}
                          aria-current={childActive ? 'page' : undefined}
                          className={`flex items-center gap-sm px-sm py-[7px] rounded transition-colors duration-state-change whitespace-nowrap no-underline ${
                            childActive
                              ? 'bg-sidebar-active text-on-sidebar font-medium'
                              : 'text-on-sidebar-muted hover:text-on-sidebar hover:bg-sidebar-active/50'
                          }`}
                        >
                          <ChildIcon className="w-[15px] h-[15px] shrink-0" />
                          <span className="font-label text-[13px] leading-[18px]">{child.label}</span>
                        </Link>
                      );
                    })}
                  </div>
                ) : null}
              </div>
            );
          })}
        </nav>
      </aside>

      {/* 右侧主工作区容器 */}
      <div className="flex-1 min-w-0 h-full flex flex-col overflow-hidden">
        {/* 2. 顶部通栏（高 56px，纯白底、底边框） */}
        <header
          style={{ height: '56px' }}
          className="bg-surface border-b border-border-subtle px-2xl flex items-center justify-between gap-lg shrink-0"
        >
          {/* 左侧面包屑 */}
          <nav aria-label="面包屑" className="flex items-center gap-sm whitespace-nowrap">
            <span className="font-body text-body-md text-on-surface-muted">工作台</span>
            {breadcrumbs.map((crumb, idx) => {
              const isLast = idx === breadcrumbs.length - 1;
              return (
                <React.Fragment key={crumb}>
                  <span className="text-on-surface-muted">/</span>
                  <span
                    className={
                      isLast
                        ? 'font-headline text-headline-sm text-on-surface'
                        : 'font-body text-body-md text-on-surface-muted'
                    }
                  >
                    {crumb}
                  </span>
                </React.Fragment>
              );
            })}
          </nav>

          {/* 右侧用户菜单（悬浮/点击可退出登录） */}
          <div
            className="relative"
            onMouseEnter={() => setUserMenuOpen(true)}
            onMouseLeave={() => setUserMenuOpen(false)}
            onKeyDown={(e) => {
              if (e.key === 'Escape') setUserMenuOpen(false);
            }}
          >
            <button
              type="button"
              aria-haspopup="menu"
              aria-expanded={userMenuOpen}
              onClick={() => setUserMenuOpen((prev) => !prev)}
              className="min-w-[124px] inline-flex items-center justify-between gap-sm px-sm py-xs rounded hover:bg-surface-subtle transition-colors duration-state-change whitespace-nowrap focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/30"
            >
              <span className="inline-flex items-center gap-sm min-w-0">
                <div className="w-8 h-8 rounded-full border border-border-subtle bg-canvas-bg flex items-center justify-center text-on-surface-muted shrink-0">
                  <User className="w-[16px] h-[16px]" aria-hidden="true" />
                </div>
                <span className="font-label text-label-lg text-on-surface max-w-[140px] truncate">
                  {displayName}
                </span>
                <span
                  className={`inline-flex items-center rounded-full border px-2 py-[1px] font-label text-[11px] leading-[16px] font-medium shrink-0 ${roleBadge.className}`}
                >
                  {roleBadge.label}
                </span>
              </span>
              <ChevronDown
                className={`w-3.5 h-3.5 text-on-surface-muted shrink-0 transition-transform duration-state-change ${
                  userMenuOpen ? 'rotate-180' : ''
                }`}
                aria-hidden="true"
              />
            </button>

            {userMenuOpen ? (
              <div className="absolute right-0 top-full pt-2 z-40 min-w-[184px]">
                <div
                  role="menu"
                  className="w-full rounded-md border border-border-subtle bg-surface shadow-lg p-1"
                >
                  <div className="px-2.5 py-2 border-b border-border-subtle/80 mb-1">
                    <div className="font-label text-[12px] leading-[16px] text-on-surface-muted">
                      当前角色
                    </div>
                    <div className="mt-0.5 flex items-center justify-between gap-sm">
                      <span className="font-label text-[13px] font-medium text-on-surface">
                        {roleBadge.label}
                      </span>
                      <span className="font-mono text-[11px] text-on-surface-muted">
                        {roleBadge.code}
                      </span>
                    </div>
                  </div>
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setUserMenuOpen(false);
                      logoutToken();
                    }}
                    className="w-full flex items-center gap-sm px-1 py-sm rounded text-label-md text-on-surface hover:bg-error-container/70 hover:text-error transition-colors duration-state-change whitespace-nowrap text-left"
                  >
                    <span className="w-8 flex items-center justify-center shrink-0">
                      <LogOut className="w-4 h-4" aria-hidden="true" />
                    </span>
                    <span>退出登录</span>
                  </button>
                </div>
              </div>
            ) : null}
          </div>
        </header>

        {/* 主内容出口（按租户+用户作用域重置页面本地状态，防切换账号残留） */}
        <main
          key={identityScopeKey}
          className="flex-1 min-h-0 min-w-0 overflow-hidden flex flex-col"
        >
          <Outlet />
        </main>
      </div>
    </div>
  );
};

export default function Layout() {
  return (
    <WorkbenchProvider>
      <ShellContent />
    </WorkbenchProvider>
  );
}
