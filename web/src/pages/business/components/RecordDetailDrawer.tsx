import React, { useEffect, useState } from 'react';
import { ArrowUpRight, Loader2, X } from 'lucide-react';
import { Link } from 'umi';
import { queryDatasetBrowser, type ApiClientOptions } from '@/services/api';
import type { AttachmentRef } from '@/types/protocol';
import {
  findDatasetForAlias,
  formatBusinessCellValue,
  getBadgeToneClass,
  MEMBER_LEVEL_MAP,
  ORDER_STATUS_MAP,
  PRODUCT_STATUS_MAP,
  REFUND_STATUS_MAP,
  type BusinessModuleKey,
  type TableColumnConfig,
} from '../config';

interface RecordDetailDrawerProps {
  open: boolean;
  title: string;
  subtitle?: string;
  row: Record<string, unknown> | null;
  columns: TableColumnConfig[];
  moduleKey?: BusinessModuleKey;
  allDatasets?: AttachmentRef[];
  apiOpts: ApiClientOptions;
  onClose: () => void;
}

interface RelatedContextState {
  loading: boolean;
  customer?: Record<string, unknown> | null;
  order?: Record<string, unknown> | null;
  product?: Record<string, unknown> | null;
  items: Array<Record<string, unknown>>;
  productMap: Record<string, Record<string, unknown>>;
  refunds: Array<Record<string, unknown>>;
  recentOrders: Array<Record<string, unknown>>;
}

const EMPTY_RELATED: RelatedContextState = {
  loading: false,
  customer: null,
  order: null,
  product: null,
  items: [],
  productMap: {},
  refunds: [],
  recentOrders: [],
};

export const RecordDetailDrawer: React.FC<RecordDetailDrawerProps> = ({
  open,
  title,
  subtitle,
  row,
  columns,
  moduleKey,
  allDatasets = [],
  apiOpts,
  onClose,
}) => {
  const [related, setRelated] = useState<RelatedContextState>(EMPTY_RELATED);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [onClose, open]);

  useEffect(() => {
    if (!open || !row || !moduleKey || !apiOpts.token.trim()) {
      setRelated(EMPTY_RELATED);
      return;
    }

    let cancelled = false;

    async function loadRelated() {
      setRelated({ ...EMPTY_RELATED, loading: true });
      const usersDs = findDatasetForAlias(allDatasets, 'users');
      const ordersDs = findDatasetForAlias(allDatasets, 'orders');
      const itemsDs = findDatasetForAlias(allDatasets, 'order_items');
      const productsDs = findDatasetForAlias(allDatasets, 'products');
      const refundsDs = findDatasetForAlias(allDatasets, 'refunds');

      const next: RelatedContextState = { ...EMPTY_RELATED, loading: false };

      try {
        if (moduleKey === 'orders') {
          const orderId = String(row?.order_id ?? '').trim();
          const userId = String(row?.user_id ?? '').trim();
          const [userRes, itemsRes, refundsRes] = await Promise.all([
            usersDs && userId
              ? queryDatasetBrowser(apiOpts, usersDs.attachment_id, {
                  page: 1,
                  page_size: 1,
                  filters: [{ column: 'user_id', op: 'eq', value: userId }],
                }).catch(() => null)
              : Promise.resolve(null),
            itemsDs && orderId
              ? queryDatasetBrowser(apiOpts, itemsDs.attachment_id, {
                  page: 1,
                  page_size: 50,
                  filters: [{ column: 'order_id', op: 'eq', value: orderId }],
                }).catch(() => null)
              : Promise.resolve(null),
            refundsDs && orderId
              ? queryDatasetBrowser(apiOpts, refundsDs.attachment_id, {
                  page: 1,
                  page_size: 20,
                  filters: [{ column: 'order_id', op: 'eq', value: orderId }],
                }).catch(() => null)
              : Promise.resolve(null),
          ]);

          next.customer = userRes?.rows?.[0] ?? null;
          next.items = itemsRes?.rows ?? [];
          next.refunds = refundsRes?.rows ?? [];

          if (productsDs && next.items.length > 0) {
            const skuIds = Array.from(
              new Set(
                next.items.map((it) => String(it.sku_id ?? '').trim()).filter(Boolean),
              ),
            );
            if (skuIds.length > 0) {
              const prodRes = await queryDatasetBrowser(apiOpts, productsDs.attachment_id, {
                page: 1,
                page_size: Math.min(50, skuIds.length),
                filters: [{ column: 'sku_id', op: 'in', value: skuIds.join(',') }],
              }).catch(() => null);
              for (const p of prodRes?.rows ?? []) {
                const sid = String(p.sku_id ?? '').trim();
                if (sid) next.productMap[sid] = p;
              }
            }
          }
        } else if (moduleKey === 'order_items') {
          const orderId = String(row?.order_id ?? '').trim();
          const skuId = String(row?.sku_id ?? '').trim();
          const [orderRes, prodRes] = await Promise.all([
            ordersDs && orderId
              ? queryDatasetBrowser(apiOpts, ordersDs.attachment_id, {
                  page: 1,
                  page_size: 1,
                  filters: [{ column: 'order_id', op: 'eq', value: orderId }],
                }).catch(() => null)
              : Promise.resolve(null),
            productsDs && skuId
              ? queryDatasetBrowser(apiOpts, productsDs.attachment_id, {
                  page: 1,
                  page_size: 1,
                  filters: [{ column: 'sku_id', op: 'eq', value: skuId }],
                }).catch(() => null)
              : Promise.resolve(null),
          ]);
          next.order = orderRes?.rows?.[0] ?? null;
          next.product = prodRes?.rows?.[0] ?? null;
        } else if (moduleKey === 'refunds') {
          const orderId = String(row?.order_id ?? '').trim();
          if (ordersDs && orderId) {
            const orderRes = await queryDatasetBrowser(apiOpts, ordersDs.attachment_id, {
              page: 1,
              page_size: 1,
              filters: [{ column: 'order_id', op: 'eq', value: orderId }],
            }).catch(() => null);
            next.order = orderRes?.rows?.[0] ?? null;
          }
        } else if (moduleKey === 'users') {
          const userId = String(row?.user_id ?? '').trim();
          if (ordersDs && userId) {
            const ordersRes = await queryDatasetBrowser(apiOpts, ordersDs.attachment_id, {
              page: 1,
              page_size: 10,
              sort_by: 'order_date',
              sort_dir: 'desc',
              filters: [{ column: 'user_id', op: 'eq', value: userId }],
            }).catch(() => null);
            next.recentOrders = ordersRes?.rows ?? [];
          }
        } else if (moduleKey === 'products') {
          const skuId = String(row?.sku_id ?? '').trim();
          if (itemsDs && skuId) {
            const itemsRes = await queryDatasetBrowser(apiOpts, itemsDs.attachment_id, {
              page: 1,
              page_size: 10,
              filters: [{ column: 'sku_id', op: 'eq', value: skuId }],
            }).catch(() => null);
            next.items = itemsRes?.rows ?? [];
          }
        }
      } finally {
        if (!cancelled) {
          setRelated(next);
        }
      }
    }

    void loadRelated();
    return () => {
      cancelled = true;
    };
  }, [allDatasets, apiOpts, moduleKey, open, row]);

  if (!open || !row) return null;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={title}
      className="fixed inset-0 z-50 flex justify-end bg-black/25 backdrop-blur-[1px]"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="w-full max-w-[660px] h-full bg-surface border-l border-border-subtle shadow-xl flex flex-col">
        <header className="px-xl py-md border-b border-border-subtle flex items-center justify-between gap-md shrink-0">
          <div className="min-w-0">
            <h2 className="m-0 font-headline text-headline-md text-on-surface truncate">{title}</h2>
            {subtitle ? (
              <p className="m-0 mt-xs font-body text-body-sm text-on-surface-muted truncate">
                {subtitle}
              </p>
            ) : null}
          </div>
          <button
            type="button"
            aria-label="关闭详情抽屉"
            onClick={onClose}
            className="p-xs rounded text-on-surface-muted hover:bg-surface-subtle"
          >
            <X className="w-5 h-5" aria-hidden="true" />
          </button>
        </header>

        <div className="flex-1 min-h-0 overflow-y-auto p-xl flex flex-col gap-xl">
          {/* 基本信息 */}
          <section>
            <h3 className="m-0 mb-md font-headline text-headline-sm text-on-surface">基本信息</h3>
            <dl className="m-0 grid grid-cols-1 sm:grid-cols-2 gap-md rounded-md border border-border-subtle bg-canvas-bg/60 p-lg">
              {columns.map((col) => {
                const rawVal = col.compute ? col.compute(row) : col.column ? row[col.column] : null;
                const formatted = formatBusinessCellValue(rawVal, col.format, col.valueMap);
                const link = col.linkTo ? col.linkTo(row) : null;
                return (
                  <div key={col.key} className="min-w-0">
                    <dt className="font-label text-label-sm text-on-surface-muted">{col.label}</dt>
                    <dd className="m-0 mt-xs font-body text-body-sm text-on-surface break-words">
                      {formatted.badge ? (
                        <span
                          className={`inline-flex items-center px-sm py-[2px] rounded-full border font-label text-label-sm ${getBadgeToneClass(
                            formatted.badge.tone,
                          )}`}
                        >
                          {formatted.badge.label}
                        </span>
                      ) : link ? (
                        <Link
                          to={link.to}
                          onClick={onClose}
                          className="inline-flex items-center gap-1 text-primary hover:underline font-mono text-mono-sm"
                        >
                          <span>{formatted.text}</span>
                          <ArrowUpRight className="w-3.5 h-3.5" aria-hidden="true" />
                        </Link>
                      ) : (
                        <span className={formatted.isMono ? 'font-mono text-mono-sm tabular-nums' : ''}>
                          {formatted.text}
                        </span>
                      )}
                    </dd>
                  </div>
                );
              })}
            </dl>
          </section>

          {/* 业务关联记录区 */}
          {moduleKey ? (
            related.loading ? (
              <div className="py-lg flex items-center justify-center gap-sm text-body-sm text-on-surface-muted">
                <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                <span>正在加载关联业务信息…</span>
              </div>
            ) : (
              <>
                {/* 订单 -> 下单用户信息 */}
                {moduleKey === 'orders' && related.customer ? (
                  <section>
                    <div className="mb-sm flex items-center justify-between gap-sm">
                      <h3 className="m-0 font-headline text-headline-sm text-on-surface">
                        下单用户信息
                      </h3>
                      <Link
                        to={`/business/users?user_id=${encodeURIComponent(
                          String(related.customer.user_id ?? ''),
                        )}`}
                        onClick={onClose}
                        className="inline-flex items-center gap-1 font-label text-label-sm text-primary hover:underline no-underline"
                      >
                        <span>前往用户管理</span>
                        <ArrowUpRight className="w-3.5 h-3.5" aria-hidden="true" />
                      </Link>
                    </div>
                    <div className="rounded-md border border-border-subtle bg-surface p-md grid grid-cols-2 sm:grid-cols-3 gap-md text-body-sm">
                      <div>
                        <div className="text-label-sm text-on-surface-muted">用户姓名</div>
                        <div className="mt-xs font-medium text-on-surface">
                          {String(related.customer.username ?? '—')}
                        </div>
                      </div>
                      <div>
                        <div className="text-label-sm text-on-surface-muted">会员等级</div>
                        <div className="mt-xs">
                          {(() => {
                            const f = formatBusinessCellValue(
                              related.customer?.member_level,
                              'badge',
                              MEMBER_LEVEL_MAP,
                            );
                            return f.badge ? (
                              <span
                                className={`inline-flex px-sm py-[1px] rounded-full border text-label-sm ${getBadgeToneClass(
                                  f.badge.tone,
                                )}`}
                              >
                                {f.badge.label}
                              </span>
                            ) : (
                              f.text
                            );
                          })()}
                        </div>
                      </div>
                      <div>
                        <div className="text-label-sm text-on-surface-muted">所属地区</div>
                        <div className="mt-xs text-on-surface">
                          {String(related.customer.region ?? '—')} ·{' '}
                          {String(related.customer.city ?? '—')}
                        </div>
                      </div>
                      <div>
                        <div className="text-label-sm text-on-surface-muted">获客渠道</div>
                        <div className="mt-xs text-on-surface">
                          {String(related.customer.acquisition_channel ?? '—')}
                        </div>
                      </div>
                      <div>
                        <div className="text-label-sm text-on-surface-muted">注册日期</div>
                        <div className="mt-xs font-mono text-mono-sm text-on-surface">
                          {String(related.customer.signup_date ?? '—')}
                        </div>
                      </div>
                    </div>
                  </section>
                ) : null}

                {/* 订单 -> 购买商品明细 */}
                {moduleKey === 'orders' ? (
                  <section>
                    <div className="mb-sm flex items-center justify-between gap-sm">
                      <h3 className="m-0 font-headline text-headline-sm text-on-surface">
                        购买商品明细（{related.items.length} 条）
                      </h3>
                      <Link
                        to={`/business/order-items?order_id=${encodeURIComponent(
                          String(row.order_id ?? ''),
                        )}`}
                        onClick={onClose}
                        className="inline-flex items-center gap-1 font-label text-label-sm text-primary hover:underline no-underline"
                      >
                        <span>在订单明细中查看</span>
                        <ArrowUpRight className="w-3.5 h-3.5" aria-hidden="true" />
                      </Link>
                    </div>
                    {related.items.length === 0 ? (
                      <div className="rounded border border-border-subtle bg-canvas-bg/40 p-md text-body-sm text-on-surface-muted">
                        暂无关联商品明细记录。
                      </div>
                    ) : (
                      <div className="rounded-md border border-border-subtle overflow-x-auto">
                        <table className="w-full border-collapse text-left">
                          <thead className="bg-surface-subtle border-b border-border-subtle">
                            <tr>
                              <th className="px-md py-xs font-label text-label-sm text-on-surface-muted">
                                商品名称 / 编码
                              </th>
                              <th className="px-md py-xs font-label text-label-sm text-on-surface-muted text-right">
                                数量
                              </th>
                              <th className="px-md py-xs font-label text-label-sm text-on-surface-muted text-right">
                                单价
                              </th>
                              <th className="px-md py-xs font-label text-label-sm text-on-surface-muted text-right">
                                优惠
                              </th>
                              <th className="px-md py-xs font-label text-label-sm text-on-surface-muted text-right">
                                小计
                              </th>
                            </tr>
                          </thead>
                          <tbody>
                            {related.items.map((item, idx) => {
                              const sku = String(item.sku_id ?? '');
                              const prod = related.productMap[sku];
                              return (
                                <tr
                                  key={String(item.item_id ?? idx)}
                                  className="border-b border-border-subtle/60 last:border-b-0 text-body-sm"
                                >
                                  <td className="px-md py-sm">
                                    <div className="font-medium text-on-surface">
                                      {prod ? String(prod.product_name ?? sku) : sku}
                                    </div>
                                    <div className="font-mono text-[11px] text-on-surface-muted">
                                      {sku}
                                      {prod?.category ? ` · ${String(prod.category)}` : ''}
                                    </div>
                                  </td>
                                  <td className="px-md py-sm text-right font-mono text-mono-sm tabular-nums">
                                    {formatBusinessCellValue(item.quantity, 'number').text}
                                  </td>
                                  <td className="px-md py-sm text-right font-mono text-mono-sm tabular-nums">
                                    {formatBusinessCellValue(item.unit_price, 'money').text}
                                  </td>
                                  <td className="px-md py-sm text-right font-mono text-mono-sm tabular-nums text-on-surface-muted">
                                    {formatBusinessCellValue(item.discount_amount, 'money').text}
                                  </td>
                                  <td className="px-md py-sm text-right font-mono text-mono-sm font-semibold tabular-nums text-on-surface">
                                    {formatBusinessCellValue(item.line_amount, 'money').text}
                                  </td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </section>
                ) : null}

                {/* 订单 -> 售后退款记录 */}
                {moduleKey === 'orders' ? (
                  <section>
                    <div className="mb-sm flex items-center justify-between gap-sm">
                      <h3 className="m-0 font-headline text-headline-sm text-on-surface">
                        售后退款记录（{related.refunds.length} 条）
                      </h3>
                      {related.refunds.length > 0 ? (
                        <Link
                          to={`/business/refunds?order_id=${encodeURIComponent(
                            String(row.order_id ?? ''),
                          )}`}
                          onClick={onClose}
                          className="inline-flex items-center gap-1 font-label text-label-sm text-primary hover:underline no-underline"
                        >
                          <span>前往退款管理</span>
                          <ArrowUpRight className="w-3.5 h-3.5" aria-hidden="true" />
                        </Link>
                      ) : null}
                    </div>
                    {related.refunds.length === 0 ? (
                      <div className="rounded border border-border-subtle bg-canvas-bg/40 p-md text-body-sm text-on-surface-muted">
                        该订单无退款记录。
                      </div>
                    ) : (
                      <div className="flex flex-col gap-sm">
                        {related.refunds.map((refItem, idx) => {
                          const badge = formatBusinessCellValue(
                            refItem.refund_status,
                            'badge',
                            REFUND_STATUS_MAP,
                          ).badge;
                          return (
                            <div
                              key={String(refItem.refund_id ?? idx)}
                              className="rounded-md border border-border-subtle bg-surface p-md flex flex-wrap items-center justify-between gap-sm text-body-sm"
                            >
                              <div>
                                <div className="flex items-center gap-sm">
                                  <span className="font-mono text-mono-sm text-on-surface">
                                    {String(refItem.refund_id ?? '—')}
                                  </span>
                                  {badge ? (
                                    <span
                                      className={`px-sm py-[1px] rounded-full border text-label-sm ${getBadgeToneClass(
                                        badge.tone,
                                      )}`}
                                    >
                                      {badge.label}
                                    </span>
                                  ) : null}
                                </div>
                                <div className="mt-xs text-label-sm text-on-surface-muted">
                                  原因：{String(refItem.refund_reason ?? '—')} · 日期：
                                  {String(refItem.refund_date ?? '—')}
                                </div>
                              </div>
                              <div className="font-mono text-mono-md font-semibold text-error tabular-nums">
                                {formatBusinessCellValue(refItem.refund_amount, 'money').text}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </section>
                ) : null}

                {/* 订单明细 / 退款 -> 所属订单信息 */}
                {(moduleKey === 'order_items' || moduleKey === 'refunds') && related.order ? (
                  <section>
                    <div className="mb-sm flex items-center justify-between gap-sm">
                      <h3 className="m-0 font-headline text-headline-sm text-on-surface">
                        关联订单信息
                      </h3>
                      <Link
                        to={`/business/orders?order_id=${encodeURIComponent(
                          String(related.order.order_id ?? ''),
                        )}`}
                        onClick={onClose}
                        className="inline-flex items-center gap-1 font-label text-label-sm text-primary hover:underline no-underline"
                      >
                        <span>前往订单管理</span>
                        <ArrowUpRight className="w-3.5 h-3.5" aria-hidden="true" />
                      </Link>
                    </div>
                    <div className="rounded-md border border-border-subtle bg-surface p-md grid grid-cols-2 sm:grid-cols-3 gap-md text-body-sm">
                      <div>
                        <div className="text-label-sm text-on-surface-muted">订单编号</div>
                        <div className="mt-xs font-mono text-mono-sm">
                          {String(related.order.order_id ?? '—')}
                        </div>
                      </div>
                      <div>
                        <div className="text-label-sm text-on-surface-muted">订单状态</div>
                        <div className="mt-xs">
                          {(() => {
                            const badge = formatBusinessCellValue(
                              related.order?.order_status,
                              'badge',
                              ORDER_STATUS_MAP,
                            ).badge;
                            return badge ? (
                              <span
                                className={`px-sm py-[1px] rounded-full border text-label-sm ${getBadgeToneClass(
                                  badge.tone,
                                )}`}
                              >
                                {badge.label}
                              </span>
                            ) : (
                              '—'
                            );
                          })()}
                        </div>
                      </div>
                      <div>
                        <div className="text-label-sm text-on-surface-muted">实付金额</div>
                        <div className="mt-xs font-mono text-mono-sm font-semibold">
                          {formatBusinessCellValue(related.order.paid_amount, 'money').text}
                        </div>
                      </div>
                      <div>
                        <div className="text-label-sm text-on-surface-muted">下单日期</div>
                        <div className="mt-xs font-mono text-mono-sm">
                          {String(related.order.order_date ?? '—')}
                        </div>
                      </div>
                      <div>
                        <div className="text-label-sm text-on-surface-muted">销售渠道</div>
                        <div className="mt-xs">{String(related.order.channel ?? '—')}</div>
                      </div>
                      <div>
                        <div className="text-label-sm text-on-surface-muted">收货城市</div>
                        <div className="mt-xs">{String(related.order.shipping_city ?? '—')}</div>
                      </div>
                    </div>
                  </section>
                ) : null}

                {/* 订单明细 -> 关联商品信息 */}
                {moduleKey === 'order_items' && related.product ? (
                  <section>
                    <div className="mb-sm flex items-center justify-between gap-sm">
                      <h3 className="m-0 font-headline text-headline-sm text-on-surface">
                        关联商品信息
                      </h3>
                      <Link
                        to={`/business/products?sku_id=${encodeURIComponent(
                          String(related.product.sku_id ?? ''),
                        )}`}
                        onClick={onClose}
                        className="inline-flex items-center gap-1 font-label text-label-sm text-primary hover:underline no-underline"
                      >
                        <span>前往商品管理</span>
                        <ArrowUpRight className="w-3.5 h-3.5" aria-hidden="true" />
                      </Link>
                    </div>
                    <div className="rounded-md border border-border-subtle bg-surface p-md grid grid-cols-2 gap-md text-body-sm">
                      <div>
                        <div className="text-label-sm text-on-surface-muted">商品名称</div>
                        <div className="mt-xs font-medium">
                          {String(related.product.product_name ?? '—')}
                        </div>
                      </div>
                      <div>
                        <div className="text-label-sm text-on-surface-muted">上架状态</div>
                        <div className="mt-xs">
                          {(() => {
                            const badge = formatBusinessCellValue(
                              related.product?.status,
                              'badge',
                              PRODUCT_STATUS_MAP,
                            ).badge;
                            return badge ? (
                              <span
                                className={`px-sm py-[1px] rounded-full border text-label-sm ${getBadgeToneClass(
                                  badge.tone,
                                )}`}
                              >
                                {badge.label}
                              </span>
                            ) : (
                              '—'
                            );
                          })()}
                        </div>
                      </div>
                      <div>
                        <div className="text-label-sm text-on-surface-muted">类目与品牌</div>
                        <div className="mt-xs">
                          {String(related.product.category ?? '—')} /{' '}
                          {String(related.product.sub_category ?? '—')} ·{' '}
                          {String(related.product.brand ?? '—')}
                        </div>
                      </div>
                      <div>
                        <div className="text-label-sm text-on-surface-muted">吊牌价 / 成本</div>
                        <div className="mt-xs font-mono text-mono-sm">
                          {formatBusinessCellValue(related.product.list_price, 'money').text} /{' '}
                          {formatBusinessCellValue(related.product.unit_cost, 'money').text}
                        </div>
                      </div>
                    </div>
                  </section>
                ) : null}

                {/* 用户 -> 近期订单 */}
                {moduleKey === 'users' ? (
                  <section>
                    <div className="mb-sm flex items-center justify-between gap-sm">
                      <h3 className="m-0 font-headline text-headline-sm text-on-surface">
                        近期订单记录（最近 {related.recentOrders.length} 笔）
                      </h3>
                      <Link
                        to={`/business/orders?user_id=${encodeURIComponent(
                          String(row.user_id ?? ''),
                        )}`}
                        onClick={onClose}
                        className="inline-flex items-center gap-1 font-label text-label-sm text-primary hover:underline no-underline"
                      >
                        <span>查看全部订单</span>
                        <ArrowUpRight className="w-3.5 h-3.5" aria-hidden="true" />
                      </Link>
                    </div>
                    {related.recentOrders.length === 0 ? (
                      <div className="rounded border border-border-subtle bg-canvas-bg/40 p-md text-body-sm text-on-surface-muted">
                        该用户暂无下单记录。
                      </div>
                    ) : (
                      <div className="rounded-md border border-border-subtle overflow-x-auto">
                        <table className="w-full border-collapse text-left">
                          <thead className="bg-surface-subtle border-b border-border-subtle">
                            <tr>
                              <th className="px-md py-xs font-label text-label-sm text-on-surface-muted">
                                订单编号
                              </th>
                              <th className="px-md py-xs font-label text-label-sm text-on-surface-muted">
                                下单日期
                              </th>
                              <th className="px-md py-xs font-label text-label-sm text-on-surface-muted">
                                渠道
                              </th>
                              <th className="px-md py-xs font-label text-label-sm text-on-surface-muted">
                                状态
                              </th>
                              <th className="px-md py-xs font-label text-label-sm text-on-surface-muted text-right">
                                实付金额
                              </th>
                            </tr>
                          </thead>
                          <tbody>
                            {related.recentOrders.map((ord, idx) => {
                              const badge = formatBusinessCellValue(
                                ord.order_status,
                                'badge',
                                ORDER_STATUS_MAP,
                              ).badge;
                              const oid = String(ord.order_id ?? '');
                              return (
                                <tr
                                  key={oid || idx}
                                  className="border-b border-border-subtle/60 last:border-b-0 text-body-sm"
                                >
                                  <td className="px-md py-xs font-mono text-mono-sm">
                                    <Link
                                      to={`/business/orders?order_id=${encodeURIComponent(oid)}`}
                                      onClick={onClose}
                                      className="text-primary hover:underline"
                                    >
                                      {oid}
                                    </Link>
                                  </td>
                                  <td className="px-md py-xs font-mono text-mono-sm">
                                    {String(ord.order_date ?? '—')}
                                  </td>
                                  <td className="px-md py-xs">{String(ord.channel ?? '—')}</td>
                                  <td className="px-md py-xs">
                                    {badge ? (
                                      <span
                                        className={`px-sm py-[1px] rounded-full border text-label-sm ${getBadgeToneClass(
                                          badge.tone,
                                        )}`}
                                      >
                                        {badge.label}
                                      </span>
                                    ) : (
                                      '—'
                                    )}
                                  </td>
                                  <td className="px-md py-xs text-right font-mono text-mono-sm tabular-nums">
                                    {formatBusinessCellValue(ord.paid_amount, 'money').text}
                                  </td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </section>
                ) : null}

                {/* 商品 -> 近期销售明细 */}
                {moduleKey === 'products' ? (
                  <section>
                    <div className="mb-sm flex items-center justify-between gap-sm">
                      <h3 className="m-0 font-headline text-headline-sm text-on-surface">
                        近期销售明细（示例 {related.items.length} 条）
                      </h3>
                      <Link
                        to={`/business/order-items?sku_id=${encodeURIComponent(
                          String(row.sku_id ?? ''),
                        )}`}
                        onClick={onClose}
                        className="inline-flex items-center gap-1 font-label text-label-sm text-primary hover:underline no-underline"
                      >
                        <span>查看全部销售明细</span>
                        <ArrowUpRight className="w-3.5 h-3.5" aria-hidden="true" />
                      </Link>
                    </div>
                    {related.items.length === 0 ? (
                      <div className="rounded border border-border-subtle bg-canvas-bg/40 p-md text-body-sm text-on-surface-muted">
                        该商品暂无销售明细记录。
                      </div>
                    ) : (
                      <div className="rounded-md border border-border-subtle overflow-x-auto">
                        <table className="w-full border-collapse text-left">
                          <thead className="bg-surface-subtle border-b border-border-subtle">
                            <tr>
                              <th className="px-md py-xs font-label text-label-sm text-on-surface-muted">
                                关联订单号
                              </th>
                              <th className="px-md py-xs font-label text-label-sm text-on-surface-muted text-right">
                                数量
                              </th>
                              <th className="px-md py-xs font-label text-label-sm text-on-surface-muted text-right">
                                单价
                              </th>
                              <th className="px-md py-xs font-label text-label-sm text-on-surface-muted text-right">
                                实付小计
                              </th>
                            </tr>
                          </thead>
                          <tbody>
                            {related.items.map((item, idx) => {
                              const oid = String(item.order_id ?? '');
                              return (
                                <tr
                                  key={String(item.item_id ?? idx)}
                                  className="border-b border-border-subtle/60 last:border-b-0 text-body-sm"
                                >
                                  <td className="px-md py-xs font-mono text-mono-sm">
                                    <Link
                                      to={`/business/orders?order_id=${encodeURIComponent(oid)}`}
                                      onClick={onClose}
                                      className="text-primary hover:underline"
                                    >
                                      {oid}
                                    </Link>
                                  </td>
                                  <td className="px-md py-xs text-right font-mono text-mono-sm tabular-nums">
                                    {formatBusinessCellValue(item.quantity, 'number').text}
                                  </td>
                                  <td className="px-md py-xs text-right font-mono text-mono-sm tabular-nums">
                                    {formatBusinessCellValue(item.unit_price, 'money').text}
                                  </td>
                                  <td className="px-md py-xs text-right font-mono text-mono-sm font-semibold tabular-nums">
                                    {formatBusinessCellValue(item.line_amount, 'money').text}
                                  </td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </section>
                ) : null}
              </>
            )
          ) : null}
        </div>
      </div>
    </div>
  );
};
