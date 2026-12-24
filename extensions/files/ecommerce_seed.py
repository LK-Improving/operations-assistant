from __future__ import annotations

import csv
import io
import random
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from core.context import RuntimeContext
from extensions.files.models import AttachmentRef
from extensions.files.storage import FileStore

ECOMMERCE_DATASET_GROUP = "ecommerce_demo"

_REGIONS_AND_CITIES: list[tuple[str, list[str]]] = [
    ("华东", ["上海", "杭州", "南京", "苏州", "宁波"]),
    ("华北", ["北京", "天津", "石家庄", "青岛"]),
    ("华南", ["广州", "深圳", "佛山", "厦门"]),
    ("华中", ["武汉", "长沙", "郑州"]),
    ("西南", ["成都", "重庆", "昆明"]),
    ("西北", ["西安", "兰州"]),
    ("东北", ["沈阳", "大连", "哈尔滨"]),
]
_MEMBER_LEVELS = ["普通", "银卡", "金卡", "铂金", "钻石"]
_MEMBER_WEIGHTS = [0.42, 0.25, 0.18, 0.10, 0.05]
_ACQ_CHANNELS = ["自然搜索", "信息流广告", "社交种草", "老客推荐", "达人直播"]
_ORDER_CHANNELS = ["自然搜索", "信息流广告", "社交种草", "达人直播", "会员专享"]
_PAY_METHODS = ["支付宝", "微信支付", "银行卡", "会员储值"]
_REFUND_REASONS = ["尺码不合", "质量瑕疵", "物流破损", "拍错/多拍", "不想要了", "价格保护"]
_SURNAMES = list("王李张刘陈杨黄赵周吴徐孙马朱胡郭何高林罗郑梁谢宋唐")
_GIVEN_CHARS = list("明伟芳娜敏静秀丽强磊洋勇艳杰娟涛超宇欣然子涵晨曦嘉豪思远佳怡")

_CATEGORY_TREE: list[tuple[str, str, list[str], tuple[int, int]]] = [
    ("数码电子", "笔记本", ["轻薄本", "游戏本", "商务本", "创意本"], (3500, 7999)),
    ("数码电子", "手机配件", ["快充头", "氮化镓", "耳机", "平板保护壳"], (89, 899)),
    ("家用电器", "厨电", ["空气炸锅", "咖啡机", "电饭煲", "破壁机"], (249, 1999)),
    ("家用电器", "个护电器", ["高速吹风机", "电动牙刷", "剃须刀", "筋膜枪"], (159, 1299)),
    ("服饰鞋帽", "通勤服饰", ["羽绒服", "风衣", "羊绒衫", "休闲裤"], (199, 1499)),
    ("服饰鞋帽", "运动鞋服", ["跑鞋", "卫衣", "速干衣", "冲锋衣"], (169, 999)),
    ("家居生活", "床上用品", ["四件套", "记忆枕", "蚕丝被", "凉感席"], (129, 899)),
    ("美妆个护", "护肤", ["精华液", "面霜", "防晒霜", "洁面乳"], (79, 699)),
]
_BRANDS = ["森屿", "云启", "极光", "青岚", "星驰", "栖木", "素光", "睿派"]


def _rows_to_csv_bytes(headers: list[str], rows: list[list[Any]]) -> bytes:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, quoting=csv.QUOTE_MINIMAL)
    writer.writerow(headers)
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


def generate_ecommerce_tables(
    *,
    seed: int = 20261224,
    user_count: int = 5000,
    order_count: int = 25000,
) -> list[tuple[str, str, bytes]]:
    """确定性生成 5 张带完整主外键关系的中文电商测试表，返回 [(alias, filename, csv_bytes)]。"""
    rng = random.Random(seed)
    base_signup = date(2024, 1, 1)
    base_order = date(2026, 1, 1)
    order_span_days = 360  # 2026-01-01 ~ 2026-12-26

    # 1. users (5,000 行)
    user_headers = [
        "user_id",
        "username",
        "city",
        "region",
        "member_level",
        "signup_date",
        "acquisition_channel",
    ]
    user_rows: list[list[Any]] = []
    user_cities: list[str] = []
    for i in range(1, user_count + 1):
        region, cities = rng.choice(_REGIONS_AND_CITIES)
        city = rng.choice(cities)
        member = rng.choices(_MEMBER_LEVELS, weights=_MEMBER_WEIGHTS, k=1)[0]
        signup = base_signup + timedelta(days=rng.randint(0, 730))
        uname = (
            rng.choice(_SURNAMES)
            + rng.choice(_GIVEN_CHARS)
            + (rng.choice(_GIVEN_CHARS) if rng.random() < 0.6 else "")
        )
        user_rows.append(
            [
                f"U{i:05d}",
                uname,
                city,
                region,
                member,
                signup.isoformat(),
                rng.choice(_ACQ_CHANNELS),
            ]
        )
        user_cities.append(city)

    # 2. products (120 SKU)
    product_headers = [
        "sku_id",
        "product_name",
        "category",
        "sub_category",
        "brand",
        "list_price",
        "unit_cost",
        "status",
    ]
    product_rows: list[list[Any]] = []
    sku_prices: list[float] = []
    sku_weights: list[float] = []
    sku_idx = 0
    for cat, sub_cat, names, (lo, hi) in _CATEGORY_TREE:
        for _ in range(15):
            sku_idx += 1
            brand = rng.choice(_BRANDS)
            base_name = rng.choice(names)
            list_price = round(rng.uniform(lo, hi), 2)
            cost_ratio = rng.uniform(0.38, 0.72) if cat != "美妆个护" else rng.uniform(0.22, 0.48)
            unit_cost = round(list_price * cost_ratio, 2)
            status = "active" if rng.random() < 0.9 else "discontinued"
            product_rows.append(
                [
                    f"SKU{sku_idx:04d}",
                    f"{brand}{base_name} {sku_idx % 9 + 1}代",
                    cat,
                    sub_cat,
                    brand,
                    list_price,
                    unit_cost,
                    status,
                ]
            )
            sku_prices.append(list_price)
            # 制造头部畅销商品与长尾商品差异
            sku_weights.append(rng.uniform(0.3, 4.5))

    # 3. orders + 4. order_items + 5. refunds（保证 orders.paid_amount == SUM(items.line_amount)）
    order_headers = [
        "order_id",
        "user_id",
        "order_date",
        "order_status",
        "channel",
        "payment_method",
        "shipping_city",
        "paid_amount",
    ]
    item_headers = [
        "item_id",
        "order_id",
        "sku_id",
        "quantity",
        "unit_price",
        "discount_amount",
        "line_amount",
    ]
    refund_headers = [
        "refund_id",
        "order_id",
        "refund_date",
        "refund_amount",
        "refund_reason",
        "refund_status",
    ]

    order_rows: list[list[Any]] = []
    item_rows: list[list[Any]] = []
    refund_rows: list[list[Any]] = []
    sku_indices = list(range(len(product_rows)))
    # 部分高频复购用户形成帕累托分布
    hot_users = list(range(1, min(600, user_count + 1)))
    item_seq = 0
    refund_seq = 0

    for oid in range(1, order_count + 1):
        order_id = f"ORD{oid:06d}"
        uid_num = rng.choice(hot_users) if rng.random() < 0.35 else rng.randint(1, user_count)
        user_id = f"U{uid_num:05d}"
        o_date = base_order + timedelta(days=rng.randint(0, order_span_days))
        channel = rng.choices(_ORDER_CHANNELS, weights=[0.28, 0.26, 0.18, 0.18, 0.10], k=1)[0]
        pay_method = rng.choice(_PAY_METHODS)
        city = user_cities[uid_num - 1]
        status_roll = rng.random()
        if status_roll < 0.05:
            order_status = "cancelled"
        elif status_roll < 0.06:
            order_status = "test"
        elif status_roll < 0.15:
            order_status = "refunded"
        else:
            order_status = "paid"

        n_items = rng.choices([1, 2, 3, 4], weights=[0.35, 0.35, 0.20, 0.10], k=1)[0]
        picked_skus = rng.choices(sku_indices, weights=sku_weights, k=n_items)
        paid_total = 0.0
        for s_pos in picked_skus:
            item_seq += 1
            qty = rng.choices([1, 2, 3, 5], weights=[0.62, 0.24, 0.10, 0.04], k=1)[0]
            unit_price = sku_prices[s_pos]
            gross = round(unit_price * qty, 2)
            discount = round(gross * rng.choice([0.0, 0.0, 0.05, 0.1, 0.15]), 2)
            line_amount = round(gross - discount, 2)
            paid_total += line_amount
            item_rows.append(
                [
                    f"ITM{item_seq:07d}",
                    order_id,
                    f"SKU{s_pos + 1:04d}",
                    qty,
                    unit_price,
                    discount,
                    line_amount,
                ]
            )
        paid_total = round(paid_total, 2)
        order_rows.append(
            [
                order_id,
                user_id,
                o_date.isoformat(),
                order_status,
                channel,
                pay_method,
                city,
                paid_total,
            ]
        )

        # 对 refunded 订单及少量 paid 订单生成退款单（刻意制造部分订单多笔部分退款，压测防扇出聚合）
        if order_status == "refunded" or (order_status == "paid" and rng.random() < 0.03):
            if rng.random() < 0.22 and paid_total > 40:
                first_amt = round(paid_total * rng.uniform(0.3, 0.5), 2)
                second_amt = round(paid_total - first_amt, 2) if order_status == "refunded" else round(paid_total * 0.2, 2)
                parts = [first_amt, second_amt]
            else:
                parts = [paid_total if order_status == "refunded" else round(paid_total * rng.uniform(0.15, 0.5), 2)]
            for part_idx, r_amt in enumerate(parts):
                refund_seq += 1
                r_date = o_date + timedelta(days=rng.randint(1, 20))
                r_status = (
                    "approved"
                    if order_status == "refunded" and part_idx == 0
                    else rng.choices(["approved", "pending", "rejected"], weights=[0.7, 0.2, 0.1], k=1)[0]
                )
                refund_rows.append(
                    [
                        f"REF{refund_seq:06d}",
                        order_id,
                        r_date.isoformat(),
                        r_amt,
                        rng.choice(_REFUND_REASONS),
                        r_status,
                    ]
                )

    return [
        ("users", "users.csv", _rows_to_csv_bytes(user_headers, user_rows)),
        ("products", "products.csv", _rows_to_csv_bytes(product_headers, product_rows)),
        ("orders", "orders.csv", _rows_to_csv_bytes(order_headers, order_rows)),
        ("order_items", "order_items.csv", _rows_to_csv_bytes(item_headers, item_rows)),
        ("refunds", "refunds.csv", _rows_to_csv_bytes(refund_headers, refund_rows)),
    ]


def write_ecommerce_csv_files(output_dir: Path, *, seed: int = 20261224) -> dict[str, Path]:
    """将 5 张电商关联测试 CSV 写入指定目录（供本地浏览与基准验证）。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    for alias, filename, data in generate_ecommerce_tables(seed=seed):
        target = output_dir / filename
        target.write_bytes(data)
        written[alias] = target
    return written


def seed_ecommerce_into_store(
    store: FileStore,
    ctx: RuntimeContext,
    *,
    dataset_group: str = ECOMMERCE_DATASET_GROUP,
    seed: int = 20261224,
) -> tuple[list[AttachmentRef], list[str]]:
    """幂等将 5 张电商关联测试表导入 FileStore（persistent=True，免 24h TTL 清理）。"""
    existing = store.list_refs(ctx)
    existing_aliases = {
        str(r.metadata.get("table_alias", "")).lower(): r
        for r in existing
        if r.kind == "table" and str(r.metadata.get("dataset_group", "")) == dataset_group
    }
    descriptions = {
        "users": "用户维度表（5,000 人，含城市/大区/会员等级/获客渠道）",
        "products": "商品 SKU 维度表（120 SKU，含类目/品牌/吊牌价/单位成本）",
        "orders": "订单主表（25,000 单，含 cancelled/test/refunded/paid 状态）",
        "order_items": "订单明细表（1:N 关联 orders 与 products，含折扣与行金额）",
        "refunds": "退款单表（含一单多笔部分退款与 approved/pending/rejected）",
    }

    created_or_kept: list[AttachmentRef] = []
    skipped_aliases: list[str] = []
    for alias, filename, data in generate_ecommerce_tables(seed=seed):
        if alias in existing_aliases:
            created_or_kept.append(existing_aliases[alias])
            skipped_aliases.append(alias)
            continue
        ref = store.save_bytes(
            data,
            filename=filename,
            content_type="text/csv",
            ctx=ctx,
            extra_metadata={
                "table_alias": alias,
                "dataset_group": dataset_group,
                "description": descriptions[alias],
                "persistent": True,
            },
        )
        created_or_kept.append(ref)
    return created_or_kept, skipped_aliases
