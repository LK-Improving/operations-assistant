from __future__ import annotations

import csv
import io
import logging
import re
from collections import defaultdict
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import make_url

from core.context import RuntimeContext
from domain.analysis.conversion import analyze_channel_conversion, format_effect_pp
from domain.db import DomainDBResources
from domain.metrics.models import (
    ChannelBreakdownDTO,
    ChannelDailyMetricORM,
    ChannelMetricRowDTO,
    DailyMetricORM,
    DataSourceStatusDTO,
    MetricsImportResultDTO,
    MetricsOverviewDTO,
    MetricsTrendDTO,
    MetricsTrendPointDTO,
    MetricsTrendSummaryDTO,
    utc_now,
)

logger = logging.getLogger("domain.metrics")

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
    except ZoneInfoNotFoundError:
        SHANGHAI_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")  # type: ignore[assignment]
except ImportError:
    SHANGHAI_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")  # type: ignore[assignment]

ZERO = Decimal("0.00")
HUNDRED = Decimal("100")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CSV_REQUIRED_COLUMNS = (
    "channel",
    "visitors",
    "paying_buyers",
    "paid_orders",
    "gmv_amount",
    "cancelled_amount",
    "test_order_amount",
    "refund_amount",
    "net_gmv_amount",
)
MAX_IMPORT_BYTES = 5 * 1024 * 1024  # 5 MB


class MetricsError(RuntimeError):
    """面向 HTTP 层的结构化运营指标异常。"""

    def __init__(self, code: str, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def shanghai_today() -> date:
    """统一按 Asia/Shanghai（UTC+8）获取自然日，避免容器 UTC 跨日偏移。"""
    return datetime.now(SHANGHAI_TZ).date()


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q6(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def _to_number(val: Decimal | None) -> float | int | None:
    if val is None:
        return None
    quantized = _q2(val)
    if quantized == quantized.to_integral_value():
        return int(quantized)
    return float(quantized)


def _to_float_pct(val: Decimal | None) -> float | None:
    if val is None:
        return None
    return float(_q2(val))


def _dec_pct_change(current: Decimal, baseline: Decimal) -> Decimal | None:
    if baseline == 0:
        return None
    return _q2((current - baseline) / baseline * HUNDRED)


def _dec_ratio(numerator: int, denominator: int) -> Decimal:
    if denominator <= 0:
        return Decimal("0.000000")
    return _q6(Decimal(numerator) / Decimal(denominator))


def _dec_pp_change(curr_rate: Decimal, base_rate: Decimal) -> Decimal:
    return _q2((curr_rate - base_rate) * HUNDRED)


def _parse_int_field(raw: str, name: str, row_num: int) -> int:
    try:
        val = int(str(raw).strip())
    except (ValueError, TypeError) as exc:
        raise MetricsError(
            "METRICS_VALIDATION_ERROR",
            f"第 {row_num} 行字段 '{name}' 不是合法整数：{raw!r}",
        ) from exc
    if val < 0:
        raise MetricsError(
            "METRICS_VALIDATION_ERROR",
            f"第 {row_num} 行字段 '{name}' 不能为负数：{val}",
        )
    return val


def _parse_dec_field(raw: str, name: str, row_num: int) -> Decimal:
    try:
        val = _q2(Decimal(str(raw).strip()))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise MetricsError(
            "METRICS_VALIDATION_ERROR",
            f"第 {row_num} 行字段 '{name}' 不是合法金额：{raw!r}",
        ) from exc
    if val < 0:
        raise MetricsError(
            "METRICS_VALIDATION_ERROR",
            f"第 {row_num} 行字段 '{name}' 不能为负数：{val}",
        )
    return val


def _dialect_name(database_url: str) -> str:
    driver = make_url(database_url).drivername.lower()
    if driver.startswith("postgres"):
        return "postgresql"
    if driver.startswith("sqlite"):
        return "sqlite"
    return driver.split("+", 1)[0]


def _source_label(dialect: str) -> str:
    if dialect == "postgresql":
        return "PostgreSQL"
    if dialect == "sqlite":
        return "SQLite"
    return dialect.upper()


def _parse_csv_rows(
    csv_bytes: bytes,
    *,
    anchor_date: date | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """解析并严格对账 CSV（支持 `metric_date` 绝对日期或 `day_offset` 相对偏移）。

    业务假设：分渠道数据按**互斥归因（无跨渠道去重）**构建，因此每日各渠道之和必须严格等于整体指标。
    """
    if not csv_bytes:
        raise MetricsError("EMPTY_FILE", "CSV 文件不能为空。", status_code=400)
    if len(csv_bytes) > MAX_IMPORT_BYTES:
        raise MetricsError("FILE_TOO_LARGE", "CSV 文件超过 5 MB 上限。", status_code=413)
    try:
        decoded = csv_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise MetricsError("INVALID_ENCODING", "CSV 文件必须使用 UTF-8 编码。", status_code=400) from exc

    reader = csv.DictReader(io.StringIO(decoded))
    headers = [h.strip() for h in (reader.fieldnames or []) if h]
    missing = [col for col in CSV_REQUIRED_COLUMNS if col not in headers]
    if missing:
        raise MetricsError(
            "METRICS_VALIDATION_ERROR",
            f"CSV 缺少必填列：{missing}",
        )
    has_date = "metric_date" in headers
    has_offset = "day_offset" in headers
    if not has_date and not has_offset:
        raise MetricsError(
            "METRICS_VALIDATION_ERROR",
            "CSV 必须包含 'metric_date'（YYYY-MM-DD）或 'day_offset'（相对基准日偏移整数）。",
        )

    base_date = anchor_date or shanghai_today()
    by_date_channels: dict[date, list[dict[str, Any]]] = defaultdict(list)
    seen_keys: set[tuple[date, str]] = set()

    for row_num, raw_row in enumerate(reader, start=2):
        if not raw_row or not any(str(v or "").strip() for v in raw_row.values()):
            continue
        if has_date and str(raw_row.get("metric_date") or "").strip():
            raw_d = str(raw_row["metric_date"]).strip()
            try:
                metric_date = date.fromisoformat(raw_d)
            except ValueError as exc:
                raise MetricsError(
                    "METRICS_VALIDATION_ERROR",
                    f"第 {row_num} 行 metric_date 非法：{raw_d!r}",
                ) from exc
        elif has_offset:
            try:
                offset = int(str(raw_row.get("day_offset") or "").strip())
            except ValueError as exc:
                raise MetricsError(
                    "METRICS_VALIDATION_ERROR",
                    f"第 {row_num} 行 day_offset 非法：{raw_row.get('day_offset')!r}",
                ) from exc
            metric_date = base_date + timedelta(days=offset)
        else:
            raise MetricsError(
                "METRICS_VALIDATION_ERROR",
                f"第 {row_num} 行缺少日期值。",
            )

        channel = str(raw_row.get("channel") or "").strip()
        if not channel:
            raise MetricsError("METRICS_VALIDATION_ERROR", f"第 {row_num} 行 channel 不能为空。")
        key = (metric_date, channel)
        if key in seen_keys:
            raise MetricsError(
                "METRICS_CONSISTENCY_ERROR",
                f"第 {row_num} 行存在重复日期+渠道记录：{metric_date} / {channel}",
            )
        seen_keys.add(key)

        visitors = _parse_int_field(raw_row["visitors"], "visitors", row_num)
        buyers = _parse_int_field(raw_row["paying_buyers"], "paying_buyers", row_num)
        orders = _parse_int_field(raw_row["paid_orders"], "paid_orders", row_num)
        if buyers > visitors:
            raise MetricsError(
                "METRICS_CONSISTENCY_ERROR",
                f"第 {row_num} 行 paying_buyers ({buyers}) 大于 visitors ({visitors})。",
            )
        gmv = _parse_dec_field(raw_row["gmv_amount"], "gmv_amount", row_num)
        cancelled = _parse_dec_field(raw_row["cancelled_amount"], "cancelled_amount", row_num)
        test_amt = _parse_dec_field(raw_row["test_order_amount"], "test_order_amount", row_num)
        refund = _parse_dec_field(raw_row["refund_amount"], "refund_amount", row_num)
        net_gmv = _parse_dec_field(raw_row["net_gmv_amount"], "net_gmv_amount", row_num)
        expected_net = _q2(gmv - cancelled - test_amt - refund)
        if net_gmv != expected_net:
            raise MetricsError(
                "METRICS_CONSISTENCY_ERROR",
                (
                    f"第 {row_num} 行（{metric_date} / {channel}）净成交口径不一致："
                    f"CSV 为 {net_gmv}，按公式 gmv - cancelled - test_order - refund 应为 {expected_net}。"
                ),
            )

        by_date_channels[metric_date].append(
            {
                "metric_date": metric_date,
                "channel": channel,
                "visitors": visitors,
                "paying_buyers": buyers,
                "paid_orders": orders,
                "gmv_amount": gmv,
                "cancelled_amount": cancelled,
                "test_order_amount": test_amt,
                "refund_amount": refund,
                "net_gmv_amount": net_gmv,
            }
        )

    if not by_date_channels:
        raise MetricsError("EMPTY_FILE", "CSV 未包含任何有效数据行。", status_code=400)

    daily_records: list[dict[str, Any]] = []
    channel_records: list[dict[str, Any]] = []
    for mdate in sorted(by_date_channels):
        rows = by_date_channels[mdate]
        tot_uv = sum(r["visitors"] for r in rows)
        tot_buyers = sum(r["paying_buyers"] for r in rows)
        tot_orders = sum(r["paid_orders"] for r in rows)
        tot_gmv = _q2(sum((r["gmv_amount"] for r in rows), ZERO))
        tot_cancelled = _q2(sum((r["cancelled_amount"] for r in rows), ZERO))
        tot_test = _q2(sum((r["test_order_amount"] for r in rows), ZERO))
        tot_refund = _q2(sum((r["refund_amount"] for r in rows), ZERO))
        tot_net = _q2(sum((r["net_gmv_amount"] for r in rows), ZERO))
        expected_tot_net = _q2(tot_gmv - tot_cancelled - tot_test - tot_refund)
        if tot_net != expected_tot_net:
            raise MetricsError(
                "METRICS_CONSISTENCY_ERROR",
                f"{mdate} 整体净成交额对账失败：{tot_net} != {expected_tot_net}",
            )

        daily_records.append(
            {
                "metric_date": mdate,
                "visitors": tot_uv,
                "paying_buyers": tot_buyers,
                "paid_orders": tot_orders,
                "gmv_amount": tot_gmv,
                "cancelled_amount": tot_cancelled,
                "test_order_amount": tot_test,
                "refund_amount": tot_refund,
                "net_gmv_amount": tot_net,
                "conversion_rate": _dec_ratio(tot_buyers, tot_uv),
            }
        )
        for r in rows:
            channel_records.append(
                {
                    **r,
                    "visitor_share": _dec_ratio(r["visitors"], tot_uv),
                    "conversion_rate": _dec_ratio(r["paying_buyers"], r["visitors"]),
                }
            )
    return daily_records, channel_records


class MetricsService:
    """真实数据库驱动的运营指标服务（严格租户隔离 + Decimal 精确核算 + 无数据时零 Mock 回退）。"""

    def __init__(
        self,
        db: DomainDBResources,
        *,
        app_env: str = "prod",
        llm_mock_mode: bool = False,
        rag_enabled: bool = False,
        today_fn: Callable[[], date] | None = None,
    ) -> None:
        self._db = db
        self._dialect = _dialect_name(db.database_url)
        self._source = _source_label(self._dialect)
        self._app_env = app_env
        self._llm_mock_mode = llm_mock_mode
        self._rag_enabled = rag_enabled
        self._today_fn = today_fn or shanghai_today

    @property
    def source_name(self) -> str:
        return self._source

    @property
    def dialect_name(self) -> str:
        return self._dialect

    def resolve_single_date(self, raw: str | None, *, default_label: str = "昨天") -> tuple[str, date]:
        today = self._today_fn()
        token = (raw or "").strip() or default_label
        if token in {"今天", "今日"}:
            return "今天", today
        if token in {"昨天", "昨日"}:
            return "昨天", today - timedelta(days=1)
        if token in {"前天", "前日"}:
            return "前天", today - timedelta(days=2)
        if ISO_DATE_RE.match(token):
            try:
                parsed = date.fromisoformat(token)
            except ValueError as exc:
                raise MetricsError("INVALID_DATE", f"非法日期格式：{token!r}") from exc
            return parsed.isoformat(), parsed
        raise MetricsError(
            "INVALID_DATE",
            f"不支持的日期参数 {token!r}，支持：今天、昨天、前天、近7天、近30天 或 YYYY-MM-DD。",
        )

    def resolve_range(
        self,
        *,
        day: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        days: int | None = None,
    ) -> tuple[str, date, date]:
        today = self._today_fn()
        if start_date and end_date:
            try:
                s = date.fromisoformat(start_date.strip())
                e = date.fromisoformat(end_date.strip())
            except ValueError as exc:
                raise MetricsError("INVALID_DATE", "start_date / end_date 必须为 YYYY-MM-DD。") from exc
            if s > e:
                raise MetricsError("INVALID_DATE", "start_date 不能晚于 end_date。")
            if (e - s).days > 366:
                raise MetricsError("INVALID_DATE", "单次查询区间最大支持 366 天。")
            return f"{s.isoformat()}至{e.isoformat()}", s, e

        token = (day or "").strip()
        if token in {"近7天", "最近7天", "过去7天"}:
            return "近7天", today - timedelta(days=6), today
        if token in {"近30天", "最近30天", "过去30天"}:
            return "近30天", today - timedelta(days=29), today
        if days is not None:
            safe_days = max(1, min(90, int(days)))
            return f"近{safe_days}天", today - timedelta(days=safe_days - 1), today
        label, target = self.resolve_single_date(token or None)
        return label, target, target

    def _previous_label(self, target: date) -> str:
        today = self._today_fn()
        prev = target - timedelta(days=1)
        if prev == today:
            return "今天"
        if prev == today - timedelta(days=1):
            return "昨天"
        if prev == today - timedelta(days=2):
            return "前天"
        return prev.isoformat()

    def _label_for_date(self, target: date) -> str:
        today = self._today_fn()
        if target == today:
            return "今天"
        if target == today - timedelta(days=1):
            return "昨天"
        if target == today - timedelta(days=2):
            return "前天"
        return target.isoformat()

    # ========================================================================
    # 数据源健康与脱敏状态
    # ========================================================================
    async def get_data_source_status(
        self,
        ctx: RuntimeContext,
        *,
        embedding_model: str | None = None,
        embedding_dims: int | None = None,
    ) -> DataSourceStatusDTO:
        connected = False
        latest_str: str | None = None
        total_days = 0
        try:
            async with self._db.session_factory() as session:
                await session.execute(text("SELECT 1"))
                row = (
                    await session.execute(
                        select(
                            func.count(DailyMetricORM.metric_date),
                            func.max(DailyMetricORM.metric_date),
                        ).where(DailyMetricORM.tenant_id == ctx.tenant_id)
                    )
                ).one()
                total_days = int(row[0] or 0)
                max_date = row[1]
                latest_str = max_date.isoformat() if max_date is not None else None
                connected = True
        except Exception as exc:
            logger.warning("数据库连接探活失败: %s", type(exc).__name__)
            connected = False

        label = f"{self._source} · 已连接" if connected else f"{self._source} · 未连接"
        return DataSourceStatusDTO(
            dialect=self._dialect,
            connected=connected,
            label=label,
            latest_metric_date=latest_str,
            total_days=total_days,
            app_env=self._app_env,
            llm_mock_mode=self._llm_mock_mode,
            rag_enabled=self._rag_enabled,
            embedding_model=embedding_model,
            embedding_dims=embedding_dims,
        )

    # ========================================================================
    # 幂等导入（CSV 上传 & seed 脚本复用）
    # ========================================================================
    async def import_csv_bytes(
        self,
        *,
        tenant_id: str,
        ingested_by: str,
        csv_bytes: bytes,
        anchor_date: date | None = None,
        data_source_label: str | None = None,
    ) -> MetricsImportResultDTO:
        cleaned_tenant = tenant_id.strip()
        if not cleaned_tenant:
            raise MetricsError("INVALID_TENANT", "tenant_id 不能为空。")

        daily_rows, channel_rows = _parse_csv_rows(csv_bytes, anchor_date=anchor_date)
        now = utc_now()
        source_val = (data_source_label or self._source).strip()[:64]
        insert_fn = pg_insert if self._dialect == "postgresql" else sqlite_insert

        async with self._db.session_factory() as session:
            for item in daily_rows:
                values = {
                    "tenant_id": cleaned_tenant,
                    **item,
                    "data_source": source_val,
                    "ingested_by": ingested_by[:128],
                    "updated_at": now,
                }
                stmt = insert_fn(DailyMetricORM).values(**values)
                stmt = stmt.on_conflict_do_update(
                    index_elements=["tenant_id", "metric_date"],
                    set_={k: stmt.excluded[k] for k in values if k not in {"tenant_id", "metric_date"}},
                )
                await session.execute(stmt)

            # 日报按文件中的完整日期汇总，渠道明细也必须在同一事务内按日替换。
            await session.execute(
                delete(ChannelDailyMetricORM).where(
                    ChannelDailyMetricORM.tenant_id == cleaned_tenant,
                    ChannelDailyMetricORM.metric_date.in_([r["metric_date"] for r in daily_rows]),
                )
            )
            await session.execute(
                insert_fn(ChannelDailyMetricORM),
                [{"tenant_id": cleaned_tenant, **r, "updated_at": now} for r in channel_rows],
            )
            await session.commit()

        return MetricsImportResultDTO(
            imported_days=len(daily_rows),
            imported_channel_rows=len(channel_rows),
            range_start=daily_rows[0]["metric_date"].isoformat(),
            range_end=daily_rows[-1]["metric_date"].isoformat(),
            source=source_val,
            tenant_id=cleaned_tenant,
        )

    async def import_csv_file(
        self,
        *,
        tenant_id: str,
        ingested_by: str,
        csv_path: Path,
        anchor_date: date | None = None,
        data_source_label: str | None = None,
    ) -> MetricsImportResultDTO:
        return await self.import_csv_bytes(
            tenant_id=tenant_id,
            ingested_by=ingested_by,
            csv_bytes=csv_path.read_bytes(),
            anchor_date=anchor_date,
            data_source_label=data_source_label,
        )

    # ========================================================================
    # 概览 / 单日 / 区间查询（Decimal 精确核算，加权转化率）
    # ========================================================================
    async def get_overview(
        self,
        ctx: RuntimeContext,
        *,
        date_param: str | None = None,
    ) -> MetricsOverviewDTO:
        if date_param and date_param.strip():
            label, target = self.resolve_single_date(date_param)
        else:
            # 未指定日期时优先定位当前租户最新录入日期（若为空则退回昨天并诚实返回 found=False）
            async with self._db.session_factory() as session:
                max_date = (
                    await session.execute(
                        select(func.max(DailyMetricORM.metric_date)).where(
                            DailyMetricORM.tenant_id == ctx.tenant_id
                        )
                    )
                ).scalar_one_or_none()
            if max_date is None:
                return MetricsOverviewDTO(
                    found=False,
                    source=self._source,
                    day="昨天",
                    message="数据库暂无运营指标记录，请先执行导入脚本或上传 CSV。",
                )
            target = max_date
            label = self._label_for_date(target)

        prev_date = target - timedelta(days=1)
        try:
            yoy_date = target.replace(year=target.year - 1)
        except ValueError:
            yoy_date = target - timedelta(days=365)

        async with self._db.session_factory() as session:
            rows = (
                await session.execute(
                    select(DailyMetricORM).where(
                        DailyMetricORM.tenant_id == ctx.tenant_id,
                        DailyMetricORM.metric_date.in_([target, prev_date, yoy_date]),
                    )
                )
            ).scalars().all()

        by_date = {r.metric_date: r for r in rows}
        curr = by_date.get(target)
        if curr is None:
            return MetricsOverviewDTO(
                found=False,
                source=self._source,
                day=label,
                metric_date=target.isoformat(),
                message=f"数据库暂无 {target.isoformat()} 的运营指标记录。",
            )

        prev = by_date.get(prev_date)
        yoy = by_date.get(yoy_date)

        curr_gmv = _q2(Decimal(str(curr.gmv_amount)))
        curr_cancelled = _q2(Decimal(str(curr.cancelled_amount)))
        curr_test = _q2(Decimal(str(curr.test_order_amount)))
        curr_refund = _q2(Decimal(str(curr.refund_amount)))
        curr_net = _q2(Decimal(str(curr.net_gmv_amount)))
        curr_rate = _dec_ratio(curr.paying_buyers, curr.visitors)

        visitors_chg = gmv_chg = net_chg = buyers_chg = conv_chg = None
        if prev is not None:
            prev_rate = _dec_ratio(prev.paying_buyers, prev.visitors)
            visitors_chg = _to_float_pct(_dec_pct_change(Decimal(curr.visitors), Decimal(prev.visitors)))
            buyers_chg = _to_float_pct(
                _dec_pct_change(Decimal(curr.paying_buyers), Decimal(prev.paying_buyers))
            )
            gmv_chg = _to_float_pct(_dec_pct_change(curr_gmv, _q2(Decimal(str(prev.gmv_amount)))))
            net_chg = _to_float_pct(_dec_pct_change(curr_net, _q2(Decimal(str(prev.net_gmv_amount)))))
            conv_chg = _to_float_pct(_dec_pp_change(curr_rate, prev_rate))

        yoy_gmv_chg = yoy_net_chg = None
        if yoy is not None:
            yoy_gmv_chg = _to_float_pct(_dec_pct_change(curr_gmv, _q2(Decimal(str(yoy.gmv_amount)))))
            yoy_net_chg = _to_float_pct(
                _dec_pct_change(curr_net, _q2(Decimal(str(yoy.net_gmv_amount))))
            )

        return MetricsOverviewDTO(
            found=True,
            source=curr.data_source or self._source,
            day=label,
            metric_date=target.isoformat(),
            previous_date=prev_date.isoformat() if prev is not None else None,
            visitors=curr.visitors,
            paying_buyers=curr.paying_buyers,
            paid_orders=curr.paid_orders,
            gmv_yuan=float(_to_number(curr_gmv) or 0),
            cancelled_yuan=float(_to_number(curr_cancelled) or 0),
            test_order_yuan=float(_to_number(curr_test) or 0),
            refund_yuan=float(_to_number(curr_refund) or 0),
            net_gmv_yuan=float(_to_number(curr_net) or 0),
            conversion_pct=float(_q2(curr_rate * HUNDRED)),
            visitors_change_pct=visitors_chg,
            buyers_change_pct=buyers_chg,
            gmv_change_pct=gmv_chg,
            net_gmv_change_pct=net_chg,
            conversion_change_pp=conv_chg,
            yoy_gmv_change_pct=yoy_gmv_chg,
            yoy_net_gmv_change_pct=yoy_net_chg,
        )

    async def get_trend(
        self,
        ctx: RuntimeContext,
        *,
        days: int = 30,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> MetricsTrendDTO:
        _label, s_date, e_date = self.resolve_range(
            start_date=start_date,
            end_date=end_date,
            days=days,
        )
        span = (e_date - s_date).days + 1
        prev_end = s_date - timedelta(days=1)
        prev_start = prev_end - timedelta(days=span - 1)

        async with self._db.session_factory() as session:
            curr_rows = (
                await session.execute(
                    select(DailyMetricORM)
                    .where(
                        DailyMetricORM.tenant_id == ctx.tenant_id,
                        DailyMetricORM.metric_date >= s_date,
                        DailyMetricORM.metric_date <= e_date,
                    )
                    .order_by(DailyMetricORM.metric_date.asc())
                )
            ).scalars().all()
            prev_rows = (
                await session.execute(
                    select(DailyMetricORM).where(
                        DailyMetricORM.tenant_id == ctx.tenant_id,
                        DailyMetricORM.metric_date >= prev_start,
                        DailyMetricORM.metric_date <= prev_end,
                    )
                )
            ).scalars().all()

        points: list[MetricsTrendPointDTO] = []
        tot_uv = tot_buyers = tot_orders = 0
        tot_gmv = tot_refund = tot_net = ZERO
        src = self._source
        for row in curr_rows:
            src = row.data_source or src
            gmv = _q2(Decimal(str(row.gmv_amount)))
            cancelled = _q2(Decimal(str(row.cancelled_amount)))
            test_amt = _q2(Decimal(str(row.test_order_amount)))
            refund = _q2(Decimal(str(row.refund_amount)))
            net = _q2(Decimal(str(row.net_gmv_amount)))
            rate = _dec_ratio(row.paying_buyers, row.visitors)
            tot_uv += row.visitors
            tot_buyers += row.paying_buyers
            tot_orders += row.paid_orders
            tot_gmv += gmv
            tot_refund += refund
            tot_net += net
            points.append(
                MetricsTrendPointDTO(
                    metric_date=row.metric_date.isoformat(),
                    visitors=row.visitors,
                    paying_buyers=row.paying_buyers,
                    paid_orders=row.paid_orders,
                    gmv_yuan=float(_to_number(gmv) or 0),
                    cancelled_yuan=float(_to_number(cancelled) or 0),
                    test_order_yuan=float(_to_number(test_amt) or 0),
                    refund_yuan=float(_to_number(refund) or 0),
                    net_gmv_yuan=float(_to_number(net) or 0),
                    conversion_pct=float(_q2(rate * HUNDRED)),
                )
            )

        # 严格按加权总支付买家 / 总访客计算区间转化率（严禁日转化率算术平均）
        weighted_rate = _dec_ratio(tot_buyers, tot_uv) if tot_uv > 0 else None
        prev_net_chg = prev_conv_chg = None
        if prev_rows and curr_rows:
            prev_uv = sum(r.visitors for r in prev_rows)
            prev_buyers = sum(r.paying_buyers for r in prev_rows)
            prev_net = _q2(sum((Decimal(str(r.net_gmv_amount)) for r in prev_rows), ZERO))
            prev_net_chg = _to_float_pct(_dec_pct_change(tot_net, prev_net))
            if weighted_rate is not None and prev_uv > 0:
                prev_rate = _dec_ratio(prev_buyers, prev_uv)
                prev_conv_chg = _to_float_pct(_dec_pp_change(weighted_rate, prev_rate))

        return MetricsTrendDTO(
            source=src,
            range_start=s_date.isoformat(),
            range_end=e_date.isoformat(),
            days=span,
            points=points,
            summary=MetricsTrendSummaryDTO(
                total_visitors=tot_uv,
                total_paying_buyers=tot_buyers,
                total_paid_orders=tot_orders,
                total_gmv_yuan=float(_to_number(_q2(tot_gmv)) or 0),
                total_refund_yuan=float(_to_number(_q2(tot_refund)) or 0),
                total_net_gmv_yuan=float(_to_number(_q2(tot_net)) or 0),
                weighted_conversion_pct=(
                    float(_q2(weighted_rate * HUNDRED)) if weighted_rate is not None else None
                ),
                prev_period_net_gmv_change_pct=prev_net_chg,
                prev_period_conversion_change_pp=prev_conv_chg,
            ),
        )

    async def get_channels(
        self,
        ctx: RuntimeContext,
        *,
        date_param: str | None = None,
        compare_date_param: str | None = None,
    ) -> ChannelBreakdownDTO:
        if date_param and date_param.strip():
            label, target = self.resolve_single_date(date_param)
        else:
            async with self._db.session_factory() as session:
                max_date = (
                    await session.execute(
                        select(func.max(DailyMetricORM.metric_date)).where(
                            DailyMetricORM.tenant_id == ctx.tenant_id
                        )
                    )
                ).scalar_one_or_none()
            if max_date is None:
                return ChannelBreakdownDTO(
                    found=False,
                    source=self._source,
                    day="昨天",
                    message="数据库暂无分渠道运营指标记录。",
                )
            target = max_date
            label = self._label_for_date(target)

        if compare_date_param and compare_date_param.strip():
            _, compare_date = self.resolve_single_date(compare_date_param)
        else:
            compare_date = target - timedelta(days=1)

        async with self._db.session_factory() as session:
            daily_curr = (
                await session.execute(
                    select(DailyMetricORM).where(
                        DailyMetricORM.tenant_id == ctx.tenant_id,
                        DailyMetricORM.metric_date == target,
                    )
                )
            ).scalar_one_or_none()
            curr_rows = (
                await session.execute(
                    select(ChannelDailyMetricORM)
                    .where(
                        ChannelDailyMetricORM.tenant_id == ctx.tenant_id,
                        ChannelDailyMetricORM.metric_date == target,
                    )
                    .order_by(ChannelDailyMetricORM.visitors.desc())
                )
            ).scalars().all()
            prev_rows = (
                await session.execute(
                    select(ChannelDailyMetricORM).where(
                        ChannelDailyMetricORM.tenant_id == ctx.tenant_id,
                        ChannelDailyMetricORM.metric_date == compare_date,
                    )
                )
            ).scalars().all()

        if daily_curr is None or not curr_rows:
            return ChannelBreakdownDTO(
                found=False,
                source=self._source,
                day=label,
                metric_date=target.isoformat(),
                message=f"数据库暂无 {target.isoformat()} 的分渠道指标记录。",
            )

        src = daily_curr.data_source or self._source
        tot_uv = sum(r.visitors for r in curr_rows)
        tot_buyers = sum(r.paying_buyers for r in curr_rows)
        tot_gmv = _q2(sum((Decimal(str(r.gmv_amount)) for r in curr_rows), ZERO))
        tot_net = _q2(sum((Decimal(str(r.net_gmv_amount)) for r in curr_rows), ZERO))

        channel_dtos: list[ChannelMetricRowDTO] = []
        for r in curr_rows:
            share = _dec_ratio(r.visitors, tot_uv)
            rate = _dec_ratio(r.paying_buyers, r.visitors)
            channel_dtos.append(
                ChannelMetricRowDTO(
                    channel=r.channel,
                    visitors=r.visitors,
                    paying_buyers=r.paying_buyers,
                    paid_orders=r.paid_orders,
                    gmv_yuan=float(_to_number(_q2(Decimal(str(r.gmv_amount)))) or 0),
                    cancelled_yuan=float(_to_number(_q2(Decimal(str(r.cancelled_amount)))) or 0),
                    test_order_yuan=float(_to_number(_q2(Decimal(str(r.test_order_amount)))) or 0),
                    refund_yuan=float(_to_number(_q2(Decimal(str(r.refund_amount)))) or 0),
                    net_gmv_yuan=float(_to_number(_q2(Decimal(str(r.net_gmv_amount)))) or 0),
                    visitor_share_pct=float(_q2(share * HUNDRED)),
                    conversion_pct=float(_q2(rate * HUNDRED)),
                )
            )

        conv_dict: dict[str, Any] | None = None
        if prev_rows:
            today_payload = {
                "channels": [
                    {"channel": r.channel, "visitors": r.visitors, "paying_buyers": r.paying_buyers}
                    for r in curr_rows
                ]
            }
            prev_payload = {
                "channels": [
                    {"channel": r.channel, "visitors": r.visitors, "paying_buyers": r.paying_buyers}
                    for r in prev_rows
                ]
            }
            analysis = analyze_channel_conversion(today_payload, prev_payload)
            if analysis.status == "ok" and analysis.overall_change is not None:
                conv_dict = {
                    "status": "ok",
                    "current_day": label,
                    "baseline_day": self._label_for_date(compare_date),
                    "overall_change": analysis.overall_change,
                    "mix_effect": analysis.mix_effect,
                    "rate_effect": analysis.rate_effect,
                    "interaction": analysis.interaction,
                    "overall_change_label": format_effect_pp(analysis.overall_change),
                    "mix_effect_label": format_effect_pp(analysis.mix_effect or 0.0),
                    "rate_effect_label": format_effect_pp(analysis.rate_effect or 0.0),
                    "interaction_label": format_effect_pp(analysis.interaction or 0.0),
                    "source": src,
                    "message": "",
                }

        return ChannelBreakdownDTO(
            found=True,
            source=src,
            day=label,
            metric_date=target.isoformat(),
            compare_date=compare_date.isoformat() if prev_rows else None,
            visitors=tot_uv,
            paying_buyers=tot_buyers,
            gmv_yuan=float(_to_number(tot_gmv) or 0),
            net_gmv_yuan=float(_to_number(tot_net) or 0),
            channels=channel_dtos,
            conversion_analysis=conv_dict,
        )

    # ========================================================================
    # 供 Agent 工具直接调用（返回统一 JSON 可序列化结构，零 Mock 回退）
    # ========================================================================
    async def query_metrics_for_tool(
        self,
        ctx: RuntimeContext,
        *,
        day: str = "昨天",
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> dict[str, Any]:
        is_range = bool(
            (start_date and end_date)
            or (day or "").strip() in {"近7天", "最近7天", "过去7天", "近30天", "最近30天", "过去30天"}
        )
        if is_range:
            label, s_date, e_date = self.resolve_range(
                day=day,
                start_date=start_date,
                end_date=end_date,
            )
            trend = await self.get_trend(
                ctx,
                start_date=s_date.isoformat(),
                end_date=e_date.isoformat(),
            )
            if not trend.points:
                return {
                    "found": False,
                    "source": self._source,
                    "day": label,
                    "range_start": trend.range_start,
                    "range_end": trend.range_end,
                    "message": f"数据库暂无 {trend.range_start} 至 {trend.range_end} 的运营指标记录。",
                }
            return {
                "found": True,
                "source": trend.source,
                "day": label,
                "range_start": trend.range_start,
                "range_end": trend.range_end,
                "days_with_data": len(trend.points),
                "visitors": trend.summary.total_visitors,
                "paying_buyers": trend.summary.total_paying_buyers,
                "paid_orders": trend.summary.total_paid_orders,
                "gmv_yuan": trend.summary.total_gmv_yuan,
                "refund_yuan": trend.summary.total_refund_yuan,
                "net_gmv_yuan": trend.summary.total_net_gmv_yuan,
                "conversion_pct": trend.summary.weighted_conversion_pct,
                "conversion_method": "加权转化率（sum(paying_buyers)/sum(visitors)）",
                "net_gmv_change_pct": trend.summary.prev_period_net_gmv_change_pct,
                "conversion_change_pp": trend.summary.prev_period_conversion_change_pp,
            }

        overview = await self.get_overview(ctx, date_param=day)
        if not overview.found:
            return {
                "found": False,
                "source": overview.source,
                "day": overview.day,
                "metric_date": overview.metric_date,
                "message": overview.message,
            }
        prev_label = (
            self._label_for_date(date.fromisoformat(overview.previous_date))
            if overview.previous_date
            else None
        )
        return {
            "found": True,
            "source": overview.source,
            "day": overview.day,
            "metric_date": overview.metric_date,
            "visitors": overview.visitors,
            "paying_buyers": overview.paying_buyers,
            "paid_orders": overview.paid_orders,
            "gmv_yuan": overview.gmv_yuan,
            "cancelled_yuan": overview.cancelled_yuan,
            "test_order_yuan": overview.test_order_yuan,
            "refund_yuan": overview.refund_yuan,
            "net_gmv_yuan": overview.net_gmv_yuan,
            "conversion_pct": overview.conversion_pct,
            "previous_day": prev_label,
            "previous_date": overview.previous_date,
            "visitors_change_pct": overview.visitors_change_pct,
            "buyers_change_pct": overview.buyers_change_pct,
            "gmv_change_pct": overview.gmv_change_pct,
            "net_gmv_change_pct": overview.net_gmv_change_pct,
            "conversion_change_pp": overview.conversion_change_pp,
            "yoy_gmv_change_pct": overview.yoy_gmv_change_pct,
            "yoy_net_gmv_change_pct": overview.yoy_net_gmv_change_pct,
        }

    async def query_channels_for_tool(
        self,
        ctx: RuntimeContext,
        *,
        day: str = "昨天",
    ) -> dict[str, Any]:
        breakdown = await self.get_channels(ctx, date_param=day)
        if not breakdown.found:
            return {
                "found": False,
                "source": breakdown.source,
                "day": breakdown.day,
                "metric_date": breakdown.metric_date,
                "message": breakdown.message,
            }
        return {
            "found": True,
            "source": breakdown.source,
            "day": breakdown.day,
            "metric_date": breakdown.metric_date,
            "attribution_note": breakdown.attribution_note,
            "visitors": breakdown.visitors,
            "paying_buyers": breakdown.paying_buyers,
            "gmv_yuan": breakdown.gmv_yuan,
            "net_gmv_yuan": breakdown.net_gmv_yuan,
            "channels": [ch.model_dump() for ch in breakdown.channels],
        }
