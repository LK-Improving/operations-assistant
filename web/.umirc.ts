import fs from 'node:fs';
import path from 'node:path';
import { defineConfig } from 'umi';

/**
 * 兼容读取 web/.env 中的 UMI_APP_* 与历史 VITE_* 环境变量，
 * 避免本地已有 web/.env 迁移到 Umi 4 后失效。
 */
function readLocalEnv(): Record<string, string> {
  const result: Record<string, string> = {};
  const envFiles = ['.env', '.env.local'];
  for (const filename of envFiles) {
    const filePath = path.resolve(__dirname, filename);
    if (!fs.existsSync(filePath)) continue;
    const raw = fs.readFileSync(filePath, 'utf8');
    for (const rawLine of raw.split(/\r?\n/)) {
      const line = rawLine.trim();
      if (!line || line.startsWith('#')) continue;
      const eq = line.indexOf('=');
      if (eq <= 0) continue;
      const key = line.slice(0, eq).trim();
      let value = line.slice(eq + 1).trim();
      if (
        (value.startsWith('"') && value.endsWith('"')) ||
        (value.startsWith("'") && value.endsWith("'"))
      ) {
        value = value.slice(1, -1);
      }
      result[key] = value;
    }
  }
  return result;
}

const localEnv = readLocalEnv();
const apiBase =
  process.env.UMI_APP_API_BASE ??
  process.env.VITE_API_BASE ??
  localEnv.UMI_APP_API_BASE ??
  localEnv.VITE_API_BASE ??
  '';
const authToken =
  process.env.UMI_APP_AUTH_TOKEN ??
  process.env.VITE_AUTH_TOKEN ??
  localEnv.UMI_APP_AUTH_TOKEN ??
  localEnv.VITE_AUTH_TOKEN ??
  '';
const maxUploadMb =
  process.env.UMI_APP_MAX_UPLOAD_MB ??
  process.env.VITE_MAX_UPLOAD_MB ??
  localEnv.UMI_APP_MAX_UPLOAD_MB ??
  localEnv.VITE_MAX_UPLOAD_MB ??
  '20';

export default defineConfig({
  title: '运营助手 - 运营分析工作台',
  npmClient: 'npm',
  plugins: ['@umijs/plugins/dist/tailwindcss'],
  tailwindcss: {},
  hash: true,
  mfsu: false,
  esbuildMinifyIIFE: true,
  define: {
    'process.env.UMI_APP_API_BASE': apiBase,
    'process.env.UMI_APP_AUTH_TOKEN': authToken,
    'process.env.UMI_APP_MAX_UPLOAD_MB': maxUploadMb,
  },
  proxy: {
    '/api': {
      target: 'http://127.0.0.1:8000',
      changeOrigin: true,
    },
    '/health': {
      target: 'http://127.0.0.1:8000',
      changeOrigin: true,
    },
  },
  routes: [
    { path: '/login', component: '@/pages/login/index', title: '登录 - 运营助手' },
    { path: '/', component: '@/pages/assistant/index', title: '运营助手 - 运营分析工作台' },
    { path: '/assistant', component: '@/pages/assistant/index', title: '运营助手 - 运营分析工作台' },
    { path: '/overview', component: '@/pages/overview/index', title: '概览 - 运营分析工作台' },
    { path: '/business', redirect: '/business/orders' },
    {
      path: '/business/orders',
      component: '@/pages/business/orders/index',
      title: '订单管理 - 运营分析工作台',
    },
    {
      path: '/business/order-items',
      component: '@/pages/business/order-items/index',
      title: '订单明细管理 - 运营分析工作台',
    },
    {
      path: '/business/refunds',
      component: '@/pages/business/refunds/index',
      title: '退款管理 - 运营分析工作台',
    },
    {
      path: '/business/products',
      component: '@/pages/business/products/index',
      title: '商品管理 - 运营分析工作台',
    },
    {
      path: '/business/users',
      component: '@/pages/business/users/index',
      title: '用户管理 - 运营分析工作台',
    },
    {
      path: '/business/custom',
      component: '@/pages/business/custom/index',
      title: '自定义数据表 - 运营分析工作台',
    },
    { path: '/datasets', redirect: '/business/orders' },
    { path: '/knowledge', component: '@/pages/knowledge/index', title: '知识库 - 运营分析工作台' },
    { path: '/retrieval', component: '@/pages/retrieval/index', title: '检索调试 - 运营分析工作台' },
  ],
  links: [
    {
      rel: 'stylesheet',
      href: 'https://fonts.googleapis.com/css2?family=Noto+Sans+SC:wght@400;500;600;700&display=swap',
    },
    {
      rel: 'stylesheet',
      href: 'https://fonts.googleapis.com/css2?family=Source+Code+Pro:wght@500;600;700&display=swap',
    },
  ],
});
