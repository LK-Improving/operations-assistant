import type { AttachmentRef, DatasetColumnMeta, DatasetFacetOption } from '@/types/protocol';

export type BadgeTone = 'success' | 'warning' | 'error' | 'primary' | 'neutral' | 'outline';

export interface ValueBadgeMeta {
  label: string;
  tone: BadgeTone;
}

export type SearchFieldType = 'text' | 'select' | 'dateRange' | 'numberRange';

export interface SelectOptionItem {
  value: string;
  label: string;
  count?: number;
}

export interface SearchFieldConfig {
  key: string;
  column: string;
  label: string;
  type: SearchFieldType;
  matchMode?: 'contains' | 'eq';
  placeholder?: string;
  options?: SelectOptionItem[];
  valueMap?: Record<string, ValueBadgeMeta>;
  facetColumn?: boolean;
  unit?: string;
  primary?: boolean;
  columnType?: string;
}

export type ColumnFormat = 'text' | 'id' | 'money' | 'number' | 'date' | 'badge' | 'percent';

export interface ColumnLinkTarget {
  to: string;
  title: string;
}

export interface TableColumnConfig {
  key: string;
  column?: string;
  label: string;
  format: ColumnFormat;
  sortable?: boolean;
  align?: 'left' | 'right' | 'center';
  valueMap?: Record<string, ValueBadgeMeta>;
  linkTo?: (row: Record<string, unknown>) => ColumnLinkTarget | null;
  compute?: (row: Record<string, unknown>) => string | number | null;
}

export interface QuickTabConfig {
  column: string;
  allLabel: string;
  items: Array<{ value: string; label: string }>;
}

export type BusinessModuleKey = 'orders' | 'order_items' | 'refunds' | 'products' | 'users';

export interface BusinessModuleConfig {
  key: BusinessModuleKey;
  title: string;
  subtitle: string;
  routePath: string;
  tableAlias: string;
  defaultFilename: string;
  recordName: string;
  primaryKeyColumn: string;
  defaultSortBy?: string;
  defaultSortDir?: 'asc' | 'desc';
  quickTabs?: QuickTabConfig;
  searchFields: SearchFieldConfig[];
  columns: TableColumnConfig[];
  facetColumns: string[];
}

export const CORE_TABLE_ALIASES = new Set<string>([
  'orders',
  'order_items',
  'refunds',
  'products',
  'users',
]);

export const ORDER_STATUS_MAP: Record<string, ValueBadgeMeta> = {
  paid: { label: '已支付', tone: 'success' },
  refunded: { label: '已退款', tone: 'warning' },
  cancelled: { label: '已取消', tone: 'neutral' },
  test: { label: '测试单', tone: 'outline' },
};

export const REFUND_STATUS_MAP: Record<string, ValueBadgeMeta> = {
  approved: { label: '已通过', tone: 'success' },
  pending: { label: '审核中', tone: 'warning' },
  rejected: { label: '已拒绝', tone: 'error' },
};

export const PRODUCT_STATUS_MAP: Record<string, ValueBadgeMeta> = {
  active: { label: '在售中', tone: 'success' },
  discontinued: { label: '已下架', tone: 'neutral' },
};

export const MEMBER_LEVEL_MAP: Record<string, ValueBadgeMeta> = {
  钻石: { label: '钻石会员', tone: 'primary' },
  铂金: { label: '铂金会员', tone: 'success' },
  金卡: { label: '金卡会员', tone: 'warning' },
  银卡: { label: '银卡会员', tone: 'neutral' },
  普通: { label: '普通会员', tone: 'outline' },
};

export function getBadgeToneClass(tone: BadgeTone): string {
  switch (tone) {
    case 'success':
      return 'bg-success-container text-on-success-container border-success/20';
    case 'warning':
      return 'bg-warning-container text-on-warning-container border-warning-border';
    case 'error':
      return 'bg-error-container text-error border-error-border';
    case 'primary':
      return 'bg-primary-container text-on-primary-container border-primary/25';
    case 'neutral':
      return 'bg-surface-subtle text-on-surface-muted border-border-subtle';
    case 'outline':
    default:
      return 'bg-surface text-on-surface-muted border-border-subtle';
  }
}

function mapToOptions(map: Record<string, ValueBadgeMeta>): SelectOptionItem[] {
  return Object.entries(map).map(([value, meta]) => ({ value, label: meta.label }));
}

export const BUSINESS_MODULES: Record<BusinessModuleKey, BusinessModuleConfig> = {
  orders: {
    key: 'orders',
    title: '订单管理',
    subtitle: '按订单号、状态、渠道、下单日期与金额查询全渠道订单，并查看商品明细与退款记录。',
    routePath: '/business/orders',
    tableAlias: 'orders',
    defaultFilename: 'orders.csv',
    recordName: '订单',
    primaryKeyColumn: 'order_id',
    defaultSortBy: 'order_date',
    defaultSortDir: 'desc',
    quickTabs: {
      column: 'order_status',
      allLabel: '全部订单',
      items: [
        { value: 'paid', label: '已支付' },
        { value: 'refunded', label: '已退款' },
        { value: 'cancelled', label: '已取消' },
        { value: 'test', label: '测试单' },
      ],
    },
    facetColumns: ['order_status', 'channel', 'payment_method'],
    searchFields: [
      {
        key: 'order_id',
        column: 'order_id',
        label: '订单编号',
        type: 'text',
        placeholder: '输入订单编号，如 ORD000001',
        primary: true,
      },
      {
        key: 'user_id',
        column: 'user_id',
        label: '用户编号',
        type: 'text',
        placeholder: '输入用户编号，如 U00001',
        primary: true,
      },
      {
        key: 'order_status',
        column: 'order_status',
        label: '订单状态',
        type: 'select',
        options: mapToOptions(ORDER_STATUS_MAP),
        valueMap: ORDER_STATUS_MAP,
        facetColumn: true,
        primary: true,
      },
      {
        key: 'channel',
        column: 'channel',
        label: '销售渠道',
        type: 'select',
        options: [
          { value: '自然搜索', label: '自然搜索' },
          { value: '信息流广告', label: '信息流广告' },
          { value: '社交种草', label: '社交种草' },
          { value: '达人直播', label: '达人直播' },
          { value: '会员专享', label: '会员专享' },
        ],
        facetColumn: true,
        primary: true,
      },
      {
        key: 'payment_method',
        column: 'payment_method',
        label: '支付方式',
        type: 'select',
        options: [
          { value: '支付宝', label: '支付宝' },
          { value: '微信支付', label: '微信支付' },
          { value: '银行卡', label: '银行卡' },
          { value: '会员储值', label: '会员储值' },
        ],
        facetColumn: true,
      },
      {
        key: 'shipping_city',
        column: 'shipping_city',
        label: '收货城市',
        type: 'text',
        placeholder: '输入城市名称，如 上海、成都',
      },
      {
        key: 'order_date',
        column: 'order_date',
        label: '下单日期',
        type: 'dateRange',
        columnType: 'DATE',
      },
      {
        key: 'paid_amount',
        column: 'paid_amount',
        label: '实付金额',
        type: 'numberRange',
        unit: '元',
      },
    ],
    columns: [
      { key: 'order_id', column: 'order_id', label: '订单编号', format: 'id', sortable: true },
      { key: 'order_date', column: 'order_date', label: '下单日期', format: 'date', sortable: true },
      {
        key: 'user_id',
        column: 'user_id',
        label: '用户编号',
        format: 'id',
        sortable: true,
        linkTo: (row) => {
          const uid = String(row.user_id ?? '').trim();
          return uid
            ? { to: `/business/users?user_id=${encodeURIComponent(uid)}`, title: `查看用户 ${uid}` }
            : null;
        },
      },
      {
        key: 'order_status',
        column: 'order_status',
        label: '订单状态',
        format: 'badge',
        sortable: true,
        valueMap: ORDER_STATUS_MAP,
      },
      { key: 'channel', column: 'channel', label: '销售渠道', format: 'text', sortable: true },
      {
        key: 'payment_method',
        column: 'payment_method',
        label: '支付方式',
        format: 'text',
        sortable: true,
      },
      {
        key: 'shipping_city',
        column: 'shipping_city',
        label: '收货城市',
        format: 'text',
        sortable: true,
      },
      {
        key: 'paid_amount',
        column: 'paid_amount',
        label: '实付金额',
        format: 'money',
        align: 'right',
        sortable: true,
      },
    ],
  },

  order_items: {
    key: 'order_items',
    title: '订单明细管理',
    subtitle: '查询每笔订单对应的商品购买数量、单价、优惠扣减与实付小计明细。',
    routePath: '/business/order-items',
    tableAlias: 'order_items',
    defaultFilename: 'order_items.csv',
    recordName: '订单明细',
    primaryKeyColumn: 'item_id',
    defaultSortBy: 'item_id',
    defaultSortDir: 'asc',
    facetColumns: [],
    searchFields: [
      {
        key: 'order_id',
        column: 'order_id',
        label: '关联订单号',
        type: 'text',
        placeholder: '输入订单号，如 ORD000001',
        primary: true,
      },
      {
        key: 'sku_id',
        column: 'sku_id',
        label: '商品编码',
        type: 'text',
        placeholder: '输入商品编码，如 SKU0001',
        primary: true,
      },
      {
        key: 'item_id',
        column: 'item_id',
        label: '明细编号',
        type: 'text',
        placeholder: '输入明细编号，如 ITM0000001',
        primary: true,
      },
      {
        key: 'line_amount',
        column: 'line_amount',
        label: '实付小计',
        type: 'numberRange',
        unit: '元',
        primary: true,
      },
      {
        key: 'quantity',
        column: 'quantity',
        label: '购买数量',
        type: 'numberRange',
        unit: '件',
      },
      {
        key: 'unit_price',
        column: 'unit_price',
        label: '商品单价',
        type: 'numberRange',
        unit: '元',
      },
      {
        key: 'discount_amount',
        column: 'discount_amount',
        label: '优惠金额',
        type: 'numberRange',
        unit: '元',
      },
    ],
    columns: [
      { key: 'item_id', column: 'item_id', label: '明细编号', format: 'id', sortable: true },
      {
        key: 'order_id',
        column: 'order_id',
        label: '关联订单号',
        format: 'id',
        sortable: true,
        linkTo: (row) => {
          const oid = String(row.order_id ?? '').trim();
          return oid
            ? { to: `/business/orders?order_id=${encodeURIComponent(oid)}`, title: `查看订单 ${oid}` }
            : null;
        },
      },
      {
        key: 'sku_id',
        column: 'sku_id',
        label: '商品编码',
        format: 'id',
        sortable: true,
        linkTo: (row) => {
          const sku = String(row.sku_id ?? '').trim();
          return sku
            ? {
                to: `/business/products?sku_id=${encodeURIComponent(sku)}`,
                title: `查看商品 ${sku}`,
              }
            : null;
        },
      },
      {
        key: 'quantity',
        column: 'quantity',
        label: '购买数量',
        format: 'number',
        align: 'right',
        sortable: true,
      },
      {
        key: 'unit_price',
        column: 'unit_price',
        label: '商品单价',
        format: 'money',
        align: 'right',
        sortable: true,
      },
      {
        key: 'discount_amount',
        column: 'discount_amount',
        label: '优惠金额',
        format: 'money',
        align: 'right',
        sortable: true,
      },
      {
        key: 'line_amount',
        column: 'line_amount',
        label: '实付小计',
        format: 'money',
        align: 'right',
        sortable: true,
      },
    ],
  },

  refunds: {
    key: 'refunds',
    title: '退款管理',
    subtitle: '跟踪和核查售后退款单，支持按审核状态、退款原因、日期与金额筛选。',
    routePath: '/business/refunds',
    tableAlias: 'refunds',
    defaultFilename: 'refunds.csv',
    recordName: '退款单',
    primaryKeyColumn: 'refund_id',
    defaultSortBy: 'refund_date',
    defaultSortDir: 'desc',
    quickTabs: {
      column: 'refund_status',
      allLabel: '全部退款单',
      items: [
        { value: 'pending', label: '审核中' },
        { value: 'approved', label: '已通过' },
        { value: 'rejected', label: '已拒绝' },
      ],
    },
    facetColumns: ['refund_status', 'refund_reason'],
    searchFields: [
      {
        key: 'refund_id',
        column: 'refund_id',
        label: '退款单号',
        type: 'text',
        placeholder: '输入退款单号，如 REF000001',
        primary: true,
      },
      {
        key: 'order_id',
        column: 'order_id',
        label: '关联订单号',
        type: 'text',
        placeholder: '输入订单号，如 ORD000001',
        primary: true,
      },
      {
        key: 'refund_status',
        column: 'refund_status',
        label: '审核状态',
        type: 'select',
        options: mapToOptions(REFUND_STATUS_MAP),
        valueMap: REFUND_STATUS_MAP,
        facetColumn: true,
        primary: true,
      },
      {
        key: 'refund_reason',
        column: 'refund_reason',
        label: '退款原因',
        type: 'select',
        options: [
          { value: '尺码不合', label: '尺码不合' },
          { value: '质量瑕疵', label: '质量瑕疵' },
          { value: '物流破损', label: '物流破损' },
          { value: '拍错/多拍', label: '拍错/多拍' },
          { value: '不想要了', label: '不想要了' },
          { value: '价格保护', label: '价格保护' },
        ],
        facetColumn: true,
        primary: true,
      },
      {
        key: 'refund_date',
        column: 'refund_date',
        label: '退款日期',
        type: 'dateRange',
        columnType: 'DATE',
      },
      {
        key: 'refund_amount',
        column: 'refund_amount',
        label: '退款金额',
        type: 'numberRange',
        unit: '元',
      },
    ],
    columns: [
      { key: 'refund_id', column: 'refund_id', label: '退款单号', format: 'id', sortable: true },
      {
        key: 'order_id',
        column: 'order_id',
        label: '关联订单号',
        format: 'id',
        sortable: true,
        linkTo: (row) => {
          const oid = String(row.order_id ?? '').trim();
          return oid
            ? { to: `/business/orders?order_id=${encodeURIComponent(oid)}`, title: `查看订单 ${oid}` }
            : null;
        },
      },
      {
        key: 'refund_date',
        column: 'refund_date',
        label: '退款日期',
        format: 'date',
        sortable: true,
      },
      {
        key: 'refund_amount',
        column: 'refund_amount',
        label: '退款金额',
        format: 'money',
        align: 'right',
        sortable: true,
      },
      {
        key: 'refund_reason',
        column: 'refund_reason',
        label: '退款原因',
        format: 'text',
        sortable: true,
      },
      {
        key: 'refund_status',
        column: 'refund_status',
        label: '审核状态',
        format: 'badge',
        sortable: true,
        valueMap: REFUND_STATUS_MAP,
      },
    ],
  },

  products: {
    key: 'products',
    title: '商品管理',
    subtitle: '维护和查询在售商品目录，支持按商品名称、类目、品牌、售价及上架状态筛选。',
    routePath: '/business/products',
    tableAlias: 'products',
    defaultFilename: 'products.csv',
    recordName: '商品',
    primaryKeyColumn: 'sku_id',
    defaultSortBy: 'sku_id',
    defaultSortDir: 'asc',
    quickTabs: {
      column: 'status',
      allLabel: '全部商品',
      items: [
        { value: 'active', label: '在售中' },
        { value: 'discontinued', label: '已下架' },
      ],
    },
    facetColumns: ['status', 'category', 'sub_category', 'brand'],
    searchFields: [
      {
        key: 'product_name',
        column: 'product_name',
        label: '商品名称',
        type: 'text',
        placeholder: '输入商品名称关键词，如 轻薄本',
        primary: true,
      },
      {
        key: 'sku_id',
        column: 'sku_id',
        label: '商品编码',
        type: 'text',
        placeholder: '输入商品编码，如 SKU0001',
        primary: true,
      },
      {
        key: 'category',
        column: 'category',
        label: '一级类目',
        type: 'select',
        options: [
          { value: '数码电子', label: '数码电子' },
          { value: '家用电器', label: '家用电器' },
          { value: '服饰鞋帽', label: '服饰鞋帽' },
          { value: '家居生活', label: '家居生活' },
          { value: '美妆个护', label: '美妆个护' },
        ],
        facetColumn: true,
        primary: true,
      },
      {
        key: 'brand',
        column: 'brand',
        label: '商品品牌',
        type: 'select',
        facetColumn: true,
        primary: true,
      },
      {
        key: 'sub_category',
        column: 'sub_category',
        label: '二级类目',
        type: 'select',
        facetColumn: true,
      },
      {
        key: 'status',
        column: 'status',
        label: '上架状态',
        type: 'select',
        options: mapToOptions(PRODUCT_STATUS_MAP),
        valueMap: PRODUCT_STATUS_MAP,
        facetColumn: true,
      },
      {
        key: 'list_price',
        column: 'list_price',
        label: '吊牌价',
        type: 'numberRange',
        unit: '元',
      },
    ],
    columns: [
      { key: 'sku_id', column: 'sku_id', label: '商品编码', format: 'id', sortable: true },
      {
        key: 'product_name',
        column: 'product_name',
        label: '商品名称',
        format: 'text',
        sortable: true,
      },
      { key: 'category', column: 'category', label: '一级类目', format: 'text', sortable: true },
      {
        key: 'sub_category',
        column: 'sub_category',
        label: '二级类目',
        format: 'text',
        sortable: true,
      },
      { key: 'brand', column: 'brand', label: '品牌', format: 'text', sortable: true },
      {
        key: 'list_price',
        column: 'list_price',
        label: '吊牌价',
        format: 'money',
        align: 'right',
        sortable: true,
      },
      {
        key: 'unit_cost',
        column: 'unit_cost',
        label: '单位成本',
        format: 'money',
        align: 'right',
        sortable: true,
      },
      {
        key: '__margin_pct',
        label: '参考毛利率',
        format: 'percent',
        align: 'right',
        compute: (row) => {
          const price = Number(row.list_price);
          const cost = Number(row.unit_cost);
          if (!Number.isFinite(price) || !Number.isFinite(cost) || price <= 0) return null;
          return ((price - cost) / price) * 100;
        },
      },
      {
        key: 'status',
        column: 'status',
        label: '上架状态',
        format: 'badge',
        sortable: true,
        valueMap: PRODUCT_STATUS_MAP,
      },
    ],
  },

  users: {
    key: 'users',
    title: '用户管理',
    subtitle: '查看会员与用户档案，按姓名、会员等级、所在大区城市及获客渠道快速检索。',
    routePath: '/business/users',
    tableAlias: 'users',
    defaultFilename: 'users.csv',
    recordName: '用户',
    primaryKeyColumn: 'user_id',
    defaultSortBy: 'signup_date',
    defaultSortDir: 'desc',
    quickTabs: {
      column: 'member_level',
      allLabel: '全部用户',
      items: [
        { value: '钻石', label: '钻石会员' },
        { value: '铂金', label: '铂金会员' },
        { value: '金卡', label: '金卡会员' },
        { value: '银卡', label: '银卡会员' },
        { value: '普通', label: '普通会员' },
      ],
    },
    facetColumns: ['member_level', 'region', 'acquisition_channel'],
    searchFields: [
      {
        key: 'username',
        column: 'username',
        label: '用户姓名',
        type: 'text',
        placeholder: '输入用户姓名关键词',
        primary: true,
      },
      {
        key: 'user_id',
        column: 'user_id',
        label: '用户编号',
        type: 'text',
        placeholder: '输入用户编号，如 U00001',
        primary: true,
      },
      {
        key: 'member_level',
        column: 'member_level',
        label: '会员等级',
        type: 'select',
        options: mapToOptions(MEMBER_LEVEL_MAP),
        valueMap: MEMBER_LEVEL_MAP,
        facetColumn: true,
        primary: true,
      },
      {
        key: 'region',
        column: 'region',
        label: '所在大区',
        type: 'select',
        options: [
          { value: '华东', label: '华东' },
          { value: '华北', label: '华北' },
          { value: '华南', label: '华南' },
          { value: '华中', label: '华中' },
          { value: '西南', label: '西南' },
          { value: '西北', label: '西北' },
          { value: '东北', label: '东北' },
        ],
        facetColumn: true,
        primary: true,
      },
      {
        key: 'city',
        column: 'city',
        label: '所在城市',
        type: 'text',
        placeholder: '输入城市名称，如 上海、杭州',
      },
      {
        key: 'acquisition_channel',
        column: 'acquisition_channel',
        label: '获客渠道',
        type: 'select',
        options: [
          { value: '自然搜索', label: '自然搜索' },
          { value: '信息流广告', label: '信息流广告' },
          { value: '社交种草', label: '社交种草' },
          { value: '老客推荐', label: '老客推荐' },
          { value: '达人直播', label: '达人直播' },
        ],
        facetColumn: true,
      },
      {
        key: 'signup_date',
        column: 'signup_date',
        label: '注册日期',
        type: 'dateRange',
        columnType: 'DATE',
      },
    ],
    columns: [
      { key: 'user_id', column: 'user_id', label: '用户编号', format: 'id', sortable: true },
      { key: 'username', column: 'username', label: '用户姓名', format: 'text', sortable: true },
      {
        key: 'member_level',
        column: 'member_level',
        label: '会员等级',
        format: 'badge',
        sortable: true,
        valueMap: MEMBER_LEVEL_MAP,
      },
      { key: 'region', column: 'region', label: '所在大区', format: 'text', sortable: true },
      { key: 'city', column: 'city', label: '所在城市', format: 'text', sortable: true },
      {
        key: 'acquisition_channel',
        column: 'acquisition_channel',
        label: '获客渠道',
        format: 'text',
        sortable: true,
      },
      {
        key: 'signup_date',
        column: 'signup_date',
        label: '注册日期',
        format: 'date',
        sortable: true,
      },
    ],
  },
};

export function getTableAlias(ref: AttachmentRef): string {
  const raw = ref.metadata?.table_alias;
  if (typeof raw === 'string' && raw.trim()) return raw.trim().toLowerCase();
  const base = ref.filename.replace(/\.[^.]+$/, '').replace(/[^a-zA-Z0-9_]+/g, '_').toLowerCase();
  return base && !/^\d/.test(base) ? base : '';
}

export function getFriendlyTableName(ref: AttachmentRef): string {
  const desc = typeof ref.metadata?.description === 'string' ? ref.metadata.description.trim() : '';
  const strippedFilename = ref.filename.replace(/\.(csv|tsv|xlsx|parquet)$/i, '').trim();
  return strippedFilename || desc || '未命名数据表';
}

export function isCoreBusinessDataset(ref: AttachmentRef): boolean {
  const alias = getTableAlias(ref);
  if (CORE_TABLE_ALIASES.has(alias)) return true;
  const stem = ref.filename.replace(/\.[^.]+$/, '').toLowerCase();
  return CORE_TABLE_ALIASES.has(stem);
}

export function findDatasetForAlias(
  datasets: AttachmentRef[],
  targetAlias: string,
): AttachmentRef | null {
  const target = targetAlias.toLowerCase();
  const byAlias = datasets.filter((d) => getTableAlias(d) === target);
  if (byAlias.length > 0) {
    const preferred =
      byAlias.find((d) => d.metadata?.persistent === true) ??
      byAlias.find((d) => d.metadata?.dataset_group === 'ecommerce_demo') ??
      byAlias[0];
    return preferred;
  }
  const byStem = datasets.find(
    (d) => d.filename.replace(/\.[^.]+$/, '').toLowerCase() === target,
  );
  return byStem ?? null;
}

function isNumericColType(colType: string): boolean {
  const upper = colType.toUpperCase();
  return ['INT', 'DOUBLE', 'FLOAT', 'DECIMAL', 'NUMERIC', 'REAL', 'HUGEINT'].some((t) =>
    upper.includes(t),
  );
}

function isDateColType(colType: string): boolean {
  const upper = colType.toUpperCase();
  return upper.includes('DATE') || upper.includes('TIME');
}

function isMoneyColumnName(name: string): boolean {
  return /(金额|单价|成本|利润|价格|售价|费用|总额|小计|收入|营收|price|amount|cost|profit|revenue|gmv)/i.test(
    name,
  );
}

function isIdColumnName(name: string): boolean {
  return /(编号|单号|编码|号码|ID$|_id$)/i.test(name);
}

export function buildCustomTableSchema(
  tableColumns: DatasetColumnMeta[],
  facets: Record<string, DatasetFacetOption[]>,
): { searchFields: SearchFieldConfig[]; columns: TableColumnConfig[] } {
  const columns: TableColumnConfig[] = tableColumns.map((col) => {
    const isNum = isNumericColType(col.type);
    const isDate = isDateColType(col.type);
    const isMoney = isNum && isMoneyColumnName(col.name);
    let format: ColumnFormat = 'text';
    let align: 'left' | 'right' = 'left';
    if (isMoney) {
      format = 'money';
      align = 'right';
    } else if (isNum) {
      format = 'number';
      align = 'right';
    } else if (isDate) {
      format = 'date';
    } else if (isIdColumnName(col.name)) {
      format = 'id';
    }
    return {
      key: col.name,
      column: col.name,
      label: col.name,
      format,
      align,
      sortable: true,
    };
  });

  // 为自定义表按字段名称智能生成查询表单：低基数分类字段 -> 下拉选择；日期 -> 起止日期；数值 -> 区间；文本 -> 关键词输入
  const searchFields: SearchFieldConfig[] = tableColumns.map((col, idx) => {
    const facetItems = facets[col.name];
    if (facetItems && facetItems.length >= 2) {
      return {
        key: col.name,
        column: col.name,
        label: col.name,
        type: 'select',
        options: facetItems.map((item) => ({
          value: item.value,
          label: item.value,
          count: item.count,
        })),
        facetColumn: true,
        primary: idx < 4,
        columnType: col.type,
      };
    }
    if (isDateColType(col.type)) {
      return {
        key: col.name,
        column: col.name,
        label: col.name,
        type: 'dateRange',
        primary: idx < 4,
        columnType: col.type,
      };
    }
    if (isNumericColType(col.type)) {
      return {
        key: col.name,
        column: col.name,
        label: col.name,
        type: 'numberRange',
        unit: isMoneyColumnName(col.name) ? '元' : undefined,
        primary: idx < 4,
        columnType: col.type,
      };
    }
    return {
      key: col.name,
      column: col.name,
      label: col.name,
      type: 'text',
      placeholder: `输入${col.name}关键词`,
      primary: idx < 4,
      columnType: col.type,
    };
  });

  // 确保默认第一行优先露出最重要的 4 个文本/下拉字段，避免首屏全是数字区间
  const preferredPrimary: SearchFieldConfig[] = [];
  const rest: SearchFieldConfig[] = [];
  for (const field of searchFields) {
    if (preferredPrimary.length < 4 && (field.type === 'text' || field.type === 'select')) {
      preferredPrimary.push({ ...field, primary: true });
    } else {
      rest.push({ ...field, primary: false });
    }
  }
  while (preferredPrimary.length < 4 && rest.length > 0) {
    const next = rest.shift();
    if (next) preferredPrimary.push({ ...next, primary: true });
  }

  return {
    searchFields: [...preferredPrimary, ...rest],
    columns,
  };
}

export function formatBusinessCellValue(
  raw: unknown,
  format: ColumnFormat,
  valueMap?: Record<string, ValueBadgeMeta>,
): { text: string; badge?: ValueBadgeMeta; isMono: boolean } {
  if (raw === null || raw === undefined || raw === '') {
    return { text: '—', isMono: false };
  }
  if (format === 'badge') {
    const key = String(raw).trim();
    const mapped = valueMap?.[key];
    if (mapped) {
      return { text: mapped.label, badge: mapped, isMono: false };
    }
    return {
      text: key,
      badge: { label: key, tone: 'neutral' },
      isMono: false,
    };
  }
  if (format === 'money') {
    const num = Number(raw);
    if (Number.isFinite(num)) {
      return {
        text: `¥${num.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`,
        isMono: true,
      };
    }
    return { text: String(raw), isMono: true };
  }
  if (format === 'percent') {
    const num = Number(raw);
    if (Number.isFinite(num)) {
      return { text: `${num.toFixed(1)}%`, isMono: true };
    }
    return { text: '—', isMono: true };
  }
  if (format === 'number') {
    const num = Number(raw);
    if (Number.isFinite(num)) {
      return {
        text: Number.isInteger(num)
          ? num.toLocaleString('zh-CN')
          : num.toLocaleString('zh-CN', { maximumFractionDigits: 2 }),
        isMono: true,
      };
    }
    return { text: String(raw), isMono: true };
  }
  if (format === 'id' || format === 'date') {
    return { text: String(raw), isMono: true };
  }
  if (typeof raw === 'boolean') {
    return { text: raw ? '是' : '否', isMono: false };
  }
  return { text: String(raw), isMono: false };
}
