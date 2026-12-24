from __future__ import annotations

from typing import Annotated, Any

from pydantic import Field

from core.context import RuntimeContext
from core.registry import ToolRegistry
from domain.business.service import BusinessDataService

_BUSINESS_DB_TOOL_DESC = (
    "对系统核心业务数据库执行单条只读 SELECT / WITH 查询（自动按当前租户隔离，严禁写操作）。"
    "用于查询具体客户/用户购买记录、订单明细、商品销量排行、品类/品牌毛利、售后退款等明细业务问题。"
    "可用 5 张逻辑表及字段如下：\n"
    "1) users(user_id, username, city, region, member_level, signup_date, acquisition_channel)\n"
    "2) products(sku_id, product_name, category, sub_category, brand, list_price, unit_cost, status[active/discontinued])\n"
    "3) orders(order_id, user_id, order_date, order_status[paid/refunded/cancelled/test], channel, payment_method, shipping_city, paid_amount)\n"
    "4) order_items(item_id, order_id, sku_id, quantity, unit_price, discount_amount, line_amount)\n"
    "5) refunds(refund_id, order_id, refund_date, refund_amount, refund_reason, refund_status[approved/pending/rejected])\n"
    "注意：关联 orders 与 order_items 或 refunds 做金额汇总时，先按 order_id 预聚合防止 1:N 扇出重复计算；"
    "除数必须使用 NULLIF(denominator, 0)。"
)


def register_business_tools(
    target_registry: ToolRegistry,
    business_service: BusinessDataService,
) -> tuple[str, ...]:
    """将业务数据库只读 SQL 查询工具注册到 ToolRegistry（隐藏 ctx、强制 user/admin RBAC）。"""

    @target_registry.register_tool(
        name="query_business_db",
        description=_BUSINESS_DB_TOOL_DESC,
        roles=["user", "admin"],
        tags=["business", "sql", "read"],
    )
    async def query_business_db(
        ctx: RuntimeContext,
        sql: Annotated[
            str,
            Field(
                min_length=1,
                max_length=4000,
                description=(
                    "单条只读 SELECT/WITH 查询语句，直接使用逻辑表名 "
                    "users / products / orders / order_items / refunds（无需写 tenant_id 条件，系统自动注入）"
                ),
            ),
        ],
        max_rows: Annotated[
            int,
            Field(ge=1, le=200, description="最多返回行数（默认 50，硬上限 200）"),
        ] = 50,
    ) -> dict[str, Any]:
        return await business_service.execute_readonly_sql(ctx, sql, max_rows=max_rows)

    return ("query_business_db",)
