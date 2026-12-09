"""Stripe 订单对账：核对 pending 订单在 Stripe 侧的真实状态，幂等可重复执行。

用法（部署目录下执行）：
    docker exec -it free-video-backend python reconcile_orders.py --days 30
    docker exec -it free-video-backend python reconcile_orders.py --days 30 --dry-run
    docker exec -it free-video-backend python reconcile_orders.py --order-no SA20261208000000

处理规则：
    paid                      → 复用 webhook 同款金额/币种校验，置 paid 并开通 VIP
    expired / 已过 expires_at → 置 expired
    本地没有 session_id        → 在最近 100 个 Stripe 会话中按 metadata.order_no 匹配，补关联后继续处理
    仍 open / 异步支付未完成    → 保持 pending，仅列入报告
    查不到会话或查询失败        → 不改状态，输出待人工核对清单
"""

import argparse
import logging
import os
import sys
import time

import stripe
from dotenv import load_dotenv

load_dotenv()

from api_payment import _process_paid_session  # noqa: E402  依赖 load_dotenv 后的配置
from database import (  # noqa: E402
    get_order_by_no,
    get_pending_orders,
    mark_order_expired,
    update_order_stripe_session,
)

logger = logging.getLogger("reconcile")


def _as_dict(obj) -> dict:
    return obj.to_dict() if hasattr(obj, "to_dict") else obj


# 单次对账内缓存最近会话列表：SDK 不支持按 metadata 检索，只能取出后在本地匹配
_recent_sessions: list[dict] | None = None


def _find_session_by_order_no(order_no: str) -> dict | None:
    global _recent_sessions
    if _recent_sessions is None:
        result = stripe.checkout.Session.list(limit=100)
        _recent_sessions = [_as_dict(s) for s in getattr(result, "data", [])]
    for session in _recent_sessions:
        if (session.get("metadata") or {}).get("order_no") == order_no:
            return session
    return None


def _fetch_session(order: dict, dry_run: bool = False) -> dict | None:
    """优先按 session_id 取会话；本地未关联时在最近会话里按订单号兜底匹配"""
    session_id = (order.get("stripe_session_id") or "").strip()
    if session_id:
        return _as_dict(stripe.checkout.Session.retrieve(session_id))

    order_no = order["order_no"]
    session = _find_session_by_order_no(order_no)
    if not session:
        return None

    new_id = session.get("id") or ""
    if new_id:
        # dry-run 不写库，仅在内存中补上 session_id 供后续状态判断
        if not dry_run:
            update_order_stripe_session(order_no, new_id)
            logger.info("补关联订单 %s -> session %s", order_no, new_id)
        order["stripe_session_id"] = new_id
    return session


def _reconcile_order(order: dict, dry_run: bool) -> str:
    """核对单笔订单，返回结果标记（同时作为汇总统计的 key）"""
    try:
        session = _fetch_session(order, dry_run)
    except stripe.InvalidRequestError as exc:
        logger.warning("订单 %s 的 Stripe 会话不存在: %s", order["order_no"], exc)
        return "session_missing"
    except Exception as exc:
        # 单笔查询失败（网络/权限）不影响其它订单
        logger.error("订单 %s 查询 Stripe 失败: %s", order["order_no"], exc)
        return "query_failed"

    if not session:
        return "no_session"

    status = session.get("status") or ""
    payment_status = session.get("payment_status") or ""

    if payment_status == "paid":
        if dry_run:
            return "would_complete"
        try:
            _process_paid_session(session)
        except Exception as exc:
            logger.exception("订单 %s 入账失败: %s", order["order_no"], exc)
            return "process_failed"
        # 金额/币种校验不通过时 _process_paid_session 会把订单置 rejected
        latest = get_order_by_no(order["order_no"]) or {}
        return "completed" if latest.get("status") == "paid" else "rejected"

    expired = status == "expired" or (
        status == "open" and 0 < (session.get("expires_at") or 0) < time.time()
    )
    if expired:
        if not dry_run:
            mark_order_expired(order["order_no"])
        return "expired"

    if status == "complete" and payment_status == "unpaid":
        # 异步支付方式仍在处理中（银行转账等），不能直接置失败
        return "payment_pending"
    return "still_pending"


def main(argv=None) -> int:
    global _recent_sessions
    _recent_sessions = None

    parser = argparse.ArgumentParser(description="核对 pending 订单在 Stripe 侧的真实状态")
    parser.add_argument("--days", type=int, default=30, help="只核对最近 N 天下单的订单（默认 30）")
    parser.add_argument("--older-than", type=int, default=5, help="跳过最近 N 分钟内的订单，等 webhook 到达（默认 5）")
    parser.add_argument("--limit", type=int, default=200, help="单次最多核对订单数（默认 200）")
    parser.add_argument("--order-no", help="只核对指定订单号")
    parser.add_argument("--dry-run", action="store_true", help="只输出结果，不修改数据库")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    stripe.api_key = os.getenv("STRIPE_SECRET_KEY", "").strip()
    if not stripe.api_key:
        logger.error("未配置 STRIPE_SECRET_KEY，无法对账")
        return 2

    if args.order_no:
        order = get_order_by_no(args.order_no)
        if not order:
            logger.error("订单 %s 不存在", args.order_no)
            return 2
        if order["status"] != "pending":
            logger.info("订单 %s 当前状态 %s，无需对账", order["order_no"], order["status"])
            return 0
        orders = [order]
    else:
        orders = get_pending_orders(
            older_than_minutes=args.older_than, since_days=args.days, limit=args.limit
        )

    if not orders:
        logger.info("没有需要核对的 pending 订单")
        return 0

    summary: dict[str, int] = {}
    for order in orders:
        result = _reconcile_order(order, args.dry_run)
        summary[result] = summary.get(result, 0) + 1
        logger.info(
            "订单 %s（%s，%s %s）%s",
            order["order_no"], order.get("created_at"), order.get("amount"),
            order.get("currency"), result,
        )

    logger.info("对账完成共 %d 笔：%s", len(orders), summary)
    return 1 if (summary.get("query_failed") or summary.get("process_failed")) else 0


if __name__ == "__main__":
    sys.exit(main())
