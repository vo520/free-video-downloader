import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone

import stripe
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from auth import get_current_user
from database import (
    create_order,
    update_order_stripe_session,
    delete_order_by_no,
    complete_order,
    get_user_orders,
    get_order_by_session_id,
    get_order_by_no,
    reject_order,
    mark_order_failed,
    mark_order_expired,
)
from executors import run_blocking, run_net

router = APIRouter(prefix="/api/payment", tags=["payment"])

logger = logging.getLogger("payment")


def _get_config(key: str, default: str = "") -> str:
    """每次调用时实时读取环境变量，确保 load_dotenv 后的值能被读到"""
    return os.getenv(key, default)


PLANS = {
    "monthly": {
        "name": "SaveAny VIP 月度会员",
        "amount": 990,
        "currency": "cny",
    },
}

_CHECKOUT_LIMIT = 5
_CHECKOUT_WINDOW = 60
_checkout_attempts: dict[int, list[float]] = {}
_checkout_lock = threading.Lock()


def _check_checkout_rate(user_id: int) -> None:
    """限制单用户下单频率，避免刷出大量 Stripe 会话与 pending 订单"""
    now = time.monotonic()
    with _checkout_lock:
        hits = [t for t in _checkout_attempts.get(user_id, []) if now - t < _CHECKOUT_WINDOW]
        if len(hits) >= _CHECKOUT_LIMIT:
            raise HTTPException(status_code=429, detail="操作过于频繁，请稍后再试")
        hits.append(now)
        _checkout_attempts[user_id] = hits
        # 键为 user_id，长期运行会随用户数缓慢增长：超阈值时清掉窗口外的历史
        if len(_checkout_attempts) > 2000:
            stale = [
                key for key, values in _checkout_attempts.items()
                if not values or now - values[-1] >= _CHECKOUT_WINDOW
            ]
            for key in stale:
                _checkout_attempts.pop(key, None)


@router.get("/plans")
async def list_plans():
    """公开套餐列表，供前端展示价格，避免前端硬编码与后端配置漂移"""
    return {
        "success": True,
        "data": [
            {
                "plan_type": plan_type,
                "name": plan["name"],
                "amount": plan["amount"],
                "currency": plan["currency"],
            }
            for plan_type, plan in PLANS.items()
        ],
    }


class CreateCheckoutRequest(BaseModel):
    plan_type: str = "monthly"


def _generate_order_no(user_id: int) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    short_uuid = uuid.uuid4().hex[:8]
    return f"SA{ts}{user_id:04d}{short_uuid}"


_PRICE_CACHE_TTL = 600
_PRICE_CACHE: dict[str, tuple[dict, float]] = {}


def _validate_price(price_id: str, plan: dict) -> None:
    """
    校验 Stripe Price 的金额/币种与本地套餐一致。
    不一致时拒绝下单，避免用户付了钱但 webhook 金额校验不过、VIP 无法开通。
    """
    now = time.monotonic()
    cached = _PRICE_CACHE.get(price_id)
    if cached is None or now - cached[1] > _PRICE_CACHE_TTL:
        try:
            price = stripe.Price.retrieve(price_id)
        except stripe.StripeError as e:
            raise HTTPException(status_code=500, detail=f"读取套餐价格失败: {str(e)}")
        # 新版 stripe-python 返回 StripeObject，不是 dict，直接 .get() 会抛异常
        price = price.to_dict() if hasattr(price, "to_dict") else price
        price_info = {
            "amount": price.get("unit_amount"),
            "currency": (price.get("currency") or "").lower(),
        }
        cached = (price_info, now)
        _PRICE_CACHE[price_id] = cached

    price_info = cached[0]
    if price_info["amount"] != plan["amount"] or price_info["currency"] != plan["currency"]:
        raise HTTPException(
            status_code=500,
            detail=(
                f"套餐价格配置不一致：Stripe={price_info['amount']} {price_info['currency']}，"
                f"本地={plan['amount']} {plan['currency']}"
            ),
        )


@router.post("/create-checkout")
async def create_checkout_session(req: CreateCheckoutRequest, user: dict = Depends(get_current_user)):
    _check_checkout_rate(user["id"])
    secret_key = _get_config("STRIPE_SECRET_KEY")
    price_id = _get_config("STRIPE_PRICE_ID_MONTHLY")
    frontend_url = _get_config("FRONTEND_URL", "http://localhost:5173")

    if not secret_key:
        raise HTTPException(status_code=500, detail="支付服务未配置，请设置 STRIPE_SECRET_KEY")
    if not price_id:
        raise HTTPException(status_code=500, detail="套餐价格未配置，请设置 STRIPE_PRICE_ID_MONTHLY")

    plan = PLANS.get(req.plan_type)
    if not plan:
        raise HTTPException(status_code=400, detail="无效的套餐类型")

    stripe.api_key = secret_key
    # Stripe SDK 是同步 HTTP 调用，放网络线程池执行，避免阻塞事件循环
    await run_net(_validate_price, price_id, plan)

    order_no = _generate_order_no(user["id"])
    # SQLite 同步写放线程池，避免写锁等待时阻塞事件循环
    await run_blocking(
        create_order,
        user["id"],
        order_no,
        plan["amount"],
        plan["currency"],
        req.plan_type,
    )

    session_params = {
        "payment_method_types": ["card"],
        "line_items": [
            {
                "price": price_id,
                "quantity": 1,
            }
        ],
        "mode": "payment",
        "success_url": f"{frontend_url}?payment=success&order_no={order_no}",
        "cancel_url": f"{frontend_url}?payment=cancel&order_no={order_no}",
        "client_reference_id": str(user["id"]),
        "customer_email": user["email"],
        "metadata": {
            "order_no": order_no,
            "user_id": str(user["id"]),
            "plan_type": req.plan_type,
        },
    }

    try:
        session = await run_net(lambda: stripe.checkout.Session.create(**session_params))

        try:
            await run_blocking(update_order_stripe_session, order_no, session.id)
        except Exception as exc:
            # 会话已创建但本地订单未能关联：保留 pending 订单用于对账，
            # 不再删除，否则 Stripe 侧会留下无法核对的孤儿 session
            logger.error("[Payment] 订单 %s 关联 session %s 失败: %s", order_no, session.id, exc)
            raise

        return {
            "success": True,
            "data": {
                "checkout_url": session.url,
                "order_no": order_no,
                "session_id": session.id,
            },
        }

    except stripe.StripeError as e:
        # 会话创建失败时清理刚写入的 pending 订单，避免脏数据
        await run_blocking(delete_order_by_no, order_no)
        raise HTTPException(status_code=400, detail=f"创建支付会话失败: {str(e)}")


def _process_paid_session(session) -> None:
    """校验 Stripe 实际金额/币种后完成订单，避免低价或币种异常时开通 VIP。"""
    session_id = session.get("id", "")
    order = get_order_by_session_id(session_id)
    if not order:
        # 本地订单可能尚未关联 session_id，用 metadata 中的订单号兜底
        order_no = (session.get("metadata") or {}).get("order_no", "")
        if order_no:
            order = get_order_by_no(order_no)
    if not order:
        logger.error("[Payment] Session %s 找不到对应订单，需人工对账", session_id)
        return

    # metadata 兜底命中的订单可能尚未关联 session_id（例如下单时写库失败），
    # 先补关联；否则 complete_order 按 session_id 更新会命中 0 行，已付款订单永远不开通
    if not order["stripe_session_id"]:
        update_order_stripe_session(order["order_no"], session_id)

    plan = PLANS.get(order["plan_type"])
    if not plan:
        logger.error(
            "[Payment] REJECT Order %s: 未知套餐 %s", order["order_no"], order["plan_type"]
        )
        reject_order(order["order_no"])
        return

    currency = (session.get("currency") or "").lower()
    amount_total = session.get("amount_total")
    if currency != plan["currency"] or amount_total is None or amount_total < plan["amount"]:
        logger.error(
            "[Payment] REJECT Order %s: stripe=%s %s, expected>=%s %s",
            order["order_no"],
            amount_total,
            currency,
            plan["amount"],
            plan["currency"],
        )
        reject_order(order["order_no"])
        return

    result = complete_order(
        session_id,
        session.get("payment_intent", ""),
        amount=amount_total,
        currency=currency,
    )
    if result:
        logger.info("[Payment] Order %s completed: %s %s", result["order_no"], amount_total, currency)
    else:
        logger.warning("[Payment] Session %s 已处理或订单非 pending", session_id)


@router.post("/webhook")
async def stripe_webhook(request: Request):
    """
    Stripe Webhook 回调处理。
    幂等性由 complete_order 保证：只有 pending 状态的订单才会被处理。
    """
    payload = await request.body()
    sig_header = request.headers.get("stripe-signature")

    webhook_secret = _get_config("STRIPE_WEBHOOK_SECRET")
    if not webhook_secret:
        return JSONResponse(status_code=400, content={"error": "Webhook secret not configured"})

    stripe.api_key = _get_config("STRIPE_SECRET_KEY")

    try:
        event = stripe.Webhook.construct_event(payload, sig_header, webhook_secret)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "Invalid payload"})
    except stripe.SignatureVerificationError:
        return JSONResponse(status_code=400, content={"error": "Invalid signature"})

    # 新版 stripe-python 的 Event/Session 是 StripeObject（非 dict），
    # 后续代码按 dict 取值，这里统一递归转成 dict（to_dict 会处理嵌套对象）
    event = event.to_dict() if hasattr(event, "to_dict") else event

    if event["type"] == "checkout.session.completed":
        session = event["data"]["object"]
        if session.get("payment_status") == "paid":
            # 内部包含多次 DB 读写，放线程池避免阻塞事件循环
            await run_blocking(_process_paid_session, session)

    elif event["type"] == "checkout.session.async_payment_succeeded":
        await run_blocking(_process_paid_session, event["data"]["object"])

    elif event["type"] in ("checkout.session.async_payment_failed", "checkout.session.expired"):
        session = event["data"]["object"]
        order_no = (session.get("metadata") or {}).get("order_no", "")
        if not order_no:
            order = await run_blocking(get_order_by_session_id, session.get("id", ""))
            order_no = order["order_no"] if order else ""
        if not order_no:
            logger.warning(
                "[Payment] Session %s 无对应订单，忽略 %s", session.get("id", ""), event["type"]
            )
            return JSONResponse(status_code=200, content={"received": True})
        if event["type"] == "checkout.session.expired":
            await run_blocking(mark_order_expired, order_no)
            logger.info("[Payment] Order %s 会话过期", order_no)
        else:
            await run_blocking(mark_order_failed, order_no)
            logger.warning("[Payment] Order %s 支付失败", order_no)

    return JSONResponse(status_code=200, content={"received": True})


@router.get("/orders")
async def list_orders(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: dict = Depends(get_current_user),
):
    orders = await run_blocking(get_user_orders, user["id"], limit, offset)
    return {
        "success": True,
        "data": [
            {
                "order_no": o["order_no"],
                "amount": o["amount"],
                "currency": o["currency"],
                "status": o["status"],
                "plan_type": o["plan_type"],
                "created_at": o["created_at"],
                "paid_at": o["paid_at"],
            }
            for o in orders
        ],
    }
