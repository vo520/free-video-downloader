import os
import logging
import sqlite3
import uuid
from datetime import datetime, timezone
from contextlib import contextmanager
from zoneinfo import ZoneInfo

DB_PATH = os.path.join(os.path.dirname(__file__), "data", "app.db")
logger = logging.getLogger("database")

# 额度按东八区自然日计算；运行环境缺少 tzdata 时回退 UTC
try:
    _BIZ_TZ = ZoneInfo("Asia/Shanghai")
except Exception:
    _BIZ_TZ = timezone.utc


def parse_iso_datetime(value):
    """解析 ISO 时间字符串；naive 时间按 UTC 处理，非法值返回 None。"""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _today_str() -> str:
    return datetime.now(_BIZ_TZ).strftime("%Y-%m-%d")


def get_db_path():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    return DB_PATH


@contextmanager
def get_db():
    # SQLite 默认 5s 忙等待，并发写（webhook/额度/订单）时容易直接抛 database is locked
    conn = sqlite3.connect(get_db_path(), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_columns(conn):
    """为已存在的老库补齐新增字段（CREATE TABLE IF NOT EXISTS 不会修改旧表结构）"""
    required = {
        "users": {
            "is_vip": "INTEGER DEFAULT 0",
            "vip_expire_at": "TEXT",
            "daily_summary_count": "INTEGER DEFAULT 0",
            "last_summary_date": "TEXT",
            "created_at": "TEXT",
            "updated_at": "TEXT",
        },
        "history": {
            # 持久化总结正文与导图：回放历史时直接展示，无需再次调用模型
            "summary": "TEXT",
            "mindmap": "TEXT",
            "language": "TEXT",
        },
        "shares": {
            # 分享快照同样存储导图；建表早于该字段的旧库需补列
            "mindmap": "TEXT",
        },
        "orders": {
            "currency": "TEXT DEFAULT 'cny'",
            "status": "TEXT DEFAULT 'pending'",
            "plan_type": "TEXT DEFAULT 'monthly'",
            "stripe_session_id": "TEXT",
            "stripe_payment_intent_id": "TEXT",
            "paid_at": "TEXT",
            "created_at": "TEXT",
            "updated_at": "TEXT",
        },
    }
    for table, columns in required.items():
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def init_db():
    """初始化数据库表结构"""
    with get_db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                is_vip INTEGER DEFAULT 0,
                vip_expire_at TEXT,
                daily_summary_count INTEGER DEFAULT 0,
                last_summary_date TEXT,
                created_at TEXT DEFAULT (datetime('now')),
                updated_at TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_no TEXT UNIQUE NOT NULL,
                user_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                currency TEXT DEFAULT 'cny',
                status TEXT DEFAULT 'pending',
                plan_type TEXT DEFAULT 'monthly',
                stripe_session_id TEXT UNIQUE,
                stripe_payment_intent_id TEXT,
                paid_at TEXT,
                created_at TEXT DEFAULT (datetime('now')),
                updated_at TEXT DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                url TEXT NOT NULL,
                title TEXT,
                summary TEXT,
                mindmap TEXT,
                language TEXT,
                created_at TEXT DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS shares (
                id TEXT PRIMARY KEY,
                user_id INTEGER,
                url TEXT NOT NULL,
                title TEXT,
                summary TEXT NOT NULL,
                mindmap TEXT,
                created_at TEXT DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id)
            );
        """)
        # 老库补列必须先于建索引，否则索引引用的新列在老表上不存在会直接报错
        _ensure_columns(conn)
        conn.executescript("""
            CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);
            CREATE INDEX IF NOT EXISTS idx_orders_user_id ON orders(user_id);
            CREATE INDEX IF NOT EXISTS idx_orders_order_no ON orders(order_no);
            CREATE INDEX IF NOT EXISTS idx_orders_stripe_session_id ON orders(stripe_session_id);
            CREATE INDEX IF NOT EXISTS idx_history_user_id ON history(user_id, id DESC);
        """)


FREE_DAILY_SUMMARY_LIMIT = 3


def get_user_by_email(email: str) -> dict | None:
    with get_db() as conn:
        # 邮箱不区分大小写，兼容历史数据
        row = conn.execute(
            "SELECT * FROM users WHERE email = ? COLLATE NOCASE", (email,)
        ).fetchone()
        return dict(row) if row else None


def get_user_by_id(user_id: int) -> dict | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None


def create_user(email: str, password_hash: str) -> dict:
    with get_db() as conn:
        cursor = conn.execute(
            "INSERT INTO users (email, password_hash) VALUES (?, ?)",
            (email, password_hash),
        )
        return {"id": cursor.lastrowid, "email": email}


def _is_vip_active(user: sqlite3.Row) -> bool:
    if not user["is_vip"] or not user["vip_expire_at"]:
        return False
    expire = parse_iso_datetime(user["vip_expire_at"])
    return expire is not None and expire > datetime.now(timezone.utc)


def is_vip_active(user) -> bool:
    """对外暴露的 VIP 判定：is_vip 为真且未过期，供接口层做权益校验"""
    return _is_vip_active(user)


def reserve_summary_usage(user_id: int) -> tuple[bool, int]:
    """
    原子预占一次 AI 使用额度，返回 (allowed, remaining_count)。
    VIP 不计数，返回 (True, -1)。
    预占成功后若生成失败，可调用 release_summary_usage 归还。
    """
    today = _today_str()
    with get_db() as conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not user:
            return False, 0

        if _is_vip_active(user):
            return True, -1  # -1 means unlimited

        cursor = conn.execute(
            """
            UPDATE users
            SET daily_summary_count = CASE
                    WHEN last_summary_date = ? THEN daily_summary_count + 1
                    ELSE 1
                END,
                last_summary_date = ?
            WHERE id = ?
              AND (
                    last_summary_date IS NULL
                    OR last_summary_date <> ?
                    OR daily_summary_count < ?
              )
            """,
            (today, today, user_id, today, FREE_DAILY_SUMMARY_LIMIT),
        )
        if cursor.rowcount == 0:
            return False, 0

        row = conn.execute(
            "SELECT daily_summary_count FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        used = row["daily_summary_count"] if row else FREE_DAILY_SUMMARY_LIMIT
        return True, max(0, FREE_DAILY_SUMMARY_LIMIT - used)


def release_summary_usage(user_id: int) -> None:
    """生成失败时归还一次已预占的额度（VIP 与跨天不处理）。"""
    today = _today_str()
    with get_db() as conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not user or _is_vip_active(user) or user["last_summary_date"] != today:
            return
        conn.execute(
            """UPDATE users
               SET daily_summary_count = CASE
                       WHEN daily_summary_count > 0 THEN daily_summary_count - 1
                       ELSE 0
                   END
               WHERE id = ?""",
            (user_id,),
        )


def get_summary_remaining(user_id: int) -> int:
    """只读查询剩余额度：VIP 返回 -1，免费用户返回当日剩余次数。"""
    with get_db() as conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not user:
            return 0
        if _is_vip_active(user):
            return -1
        used = user["daily_summary_count"] if user["last_summary_date"] == _today_str() else 0
        return max(0, FREE_DAILY_SUMMARY_LIMIT - (used or 0))


def create_order(user_id: int, order_no: str, amount: int, currency: str = "cny", plan_type: str = "monthly") -> dict:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO orders (order_no, user_id, amount, currency, plan_type) VALUES (?, ?, ?, ?, ?)",
            (order_no, user_id, amount, currency, plan_type),
        )
        return {"order_no": order_no, "user_id": user_id, "amount": amount}


def update_order_stripe_session(order_no: str, session_id: str):
    with get_db() as conn:
        conn.execute(
            "UPDATE orders SET stripe_session_id = ?, updated_at = datetime('now') WHERE order_no = ?",
            (session_id, order_no),
        )


def delete_order_by_no(order_no: str) -> None:
    """Stripe 会话创建失败时清理刚写入的 pending 订单"""
    with get_db() as conn:
        conn.execute(
            "DELETE FROM orders WHERE order_no = ? AND status = 'pending'",
            (order_no,),
        )


def reject_order(order_no: str) -> None:
    """已扣款但套餐/金额校验不通过时标记订单，便于人工对账"""
    with get_db() as conn:
        conn.execute(
            "UPDATE orders SET status = 'rejected', updated_at = datetime('now') "
            "WHERE order_no = ? AND status = 'pending'",
            (order_no,),
        )


def _mark_order_pending_as(order_no: str, status: str) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE orders SET status = ?, updated_at = datetime('now') "
            "WHERE order_no = ? AND status = 'pending'",
            (status, order_no),
        )


def mark_order_failed(order_no: str) -> None:
    """Stripe 异步支付失败：仅把仍是 pending 的订单标记为 failed"""
    _mark_order_pending_as(order_no, "failed")


def mark_order_expired(order_no: str) -> None:
    """Stripe 会话过期：仅把仍是 pending 的订单标记为 expired"""
    _mark_order_pending_as(order_no, "expired")


def complete_order(
    session_id: str,
    payment_intent_id: str,
    amount: int | None = None,
    currency: str | None = None,
) -> dict | None:
    """
    支付完成时更新订单状态、激活 VIP。
    幂等性由单条条件 UPDATE 保证：并发/重复 webhook 只有一个能把 pending 改成 paid，
    其余请求 rowcount=0 直接返回 None，不会重复续期。
    amount / currency 为 Stripe 实际收款金额（最小货币单位）与币种，用于对账回写。
    """
    with get_db() as conn:
        now = datetime.now(timezone.utc).isoformat()

        # 先做条件更新抢占订单，避免 SELECT 后再 UPDATE 的并发窗口
        set_clauses = [
            "status = 'paid'",
            "stripe_payment_intent_id = ?",
            "paid_at = ?",
            "updated_at = ?",
        ]
        params = [payment_intent_id, now, now]
        if amount is not None:
            set_clauses.append("amount = ?")
            params.append(amount)
        if currency:
            set_clauses.append("currency = ?")
            params.append(currency)
        params.append(session_id)

        cursor = conn.execute(
            f"UPDATE orders SET {', '.join(set_clauses)} "
            "WHERE stripe_session_id = ? AND status = 'pending'",
            params,
        )
        if cursor.rowcount == 0:
            return None

        order = conn.execute(
            "SELECT * FROM orders WHERE stripe_session_id = ?", (session_id,)
        ).fetchone()
        if not order:
            return None

        from dateutil.relativedelta import relativedelta

        user = conn.execute("SELECT * FROM users WHERE id = ?", (order["user_id"],)).fetchone()
        if not user:
            # 订单已置为 paid 但用户不存在：必须留痕，便于人工对账与退款
            logger.error(
                "订单 %s 已支付但用户 %s 不存在，需人工对账",
                order["order_no"], order["user_id"],
            )
            return None

        current_expire = parse_iso_datetime(user["vip_expire_at"])
        base_time = datetime.now(timezone.utc)
        if current_expire and current_expire > base_time:
            base_time = current_expire

        if order["plan_type"] == "yearly":
            new_expire = base_time + relativedelta(years=1)
        else:
            new_expire = base_time + relativedelta(months=1)

        conn.execute(
            "UPDATE users SET is_vip = 1, vip_expire_at = ?, updated_at = ? WHERE id = ?",
            (new_expire.isoformat(), now, order["user_id"]),
        )

        return dict(order)


def get_order_by_no(order_no: str) -> dict | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM orders WHERE order_no = ?", (order_no,)).fetchone()
        return dict(row) if row else None


def get_order_by_session_id(session_id: str) -> dict | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM orders WHERE stripe_session_id = ?", (session_id,)
        ).fetchone()
        return dict(row) if row else None


def get_user_orders(user_id: int, limit: int = 50, offset: int = 0) -> list[dict]:
    """分页查询用户订单：默认 50 条，单次最多 100 条，避免历史订单无限增长拖慢响应"""
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM orders WHERE user_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (user_id, limit, offset),
        ).fetchall()
        return [dict(r) for r in rows]


def get_pending_orders(
    older_than_minutes: int = 5, since_days: int = 30, limit: int = 200
) -> list[dict]:
    """对账用：取出仍是 pending 的订单，跳过刚下单、webhook 可能仍在途的订单"""
    limit = max(1, min(int(limit), 1000))
    older_than_minutes = max(0, int(older_than_minutes))
    since_days = max(1, int(since_days))
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM orders WHERE status = 'pending' "
            "AND created_at <= datetime('now', ?) "
            "AND created_at >= datetime('now', ?) "
            "ORDER BY id ASC LIMIT ?",
            (f"-{older_than_minutes} minutes", f"-{since_days} days", limit),
        ).fetchall()
        return [dict(r) for r in rows]


_HISTORY_KINDS = ("summary", "translate", "download")
_HISTORY_MAX_PER_USER = 200


def add_history(
    user_id: int,
    kind: str,
    url: str,
    title: str = "",
    summary: str = "",
    mindmap: str = "",
    language: str = "",
) -> None:
    """记录一次总结/下载；同一用户同一链接同类型只保留最新一条，并限制总条数"""
    if kind not in _HISTORY_KINDS:
        return
    with get_db() as conn:
        conn.execute(
            "DELETE FROM history WHERE user_id = ? AND kind = ? AND url = ?",
            (user_id, kind, url),
        )
        conn.execute(
            "INSERT INTO history (user_id, kind, url, title, summary, mindmap, language) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                user_id,
                kind,
                url,
                (title or "")[:200],
                summary or "",
                mindmap or "",
                language or "",
            ),
        )
        # 防止历史无限增长：只保留该用户最近的 N 条
        conn.execute(
            "DELETE FROM history WHERE user_id = ? AND id NOT IN ("
            "SELECT id FROM history WHERE user_id = ? ORDER BY id DESC LIMIT ?)",
            (user_id, user_id, _HISTORY_MAX_PER_USER),
        )


def list_history(user_id: int, kind: str = "", limit: int = 20, offset: int = 0) -> list[dict]:
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    query = "SELECT id, kind, url, title, created_at FROM history WHERE user_id = ?"
    params: list = [user_id]
    if kind in _HISTORY_KINDS:
        query += " AND kind = ?"
        params.append(kind)
    query += " ORDER BY id DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    with get_db() as conn:
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]


def get_history_summary(user_id: int, url: str, kind: str = "summary") -> dict | None:
    """取该用户某链接已持久化的总结正文，供回放时直接展示、跳过模型调用"""
    with get_db() as conn:
        row = conn.execute(
            "SELECT title, summary, mindmap, language, created_at FROM history "
            "WHERE user_id = ? AND kind = ? AND url = ? AND summary <> '' "
            "ORDER BY id DESC LIMIT 1",
            (user_id, kind, url),
        ).fetchone()
        return dict(row) if row else None


def create_share(user_id: int, url: str, title: str, summary: str, mindmap: str = "") -> str:
    """保存公开分享快照，返回不可猜测的分享 ID"""
    # 短 ID 用 uuid4 截取，碰撞概率极低，命中时重新生成
    with get_db() as conn:
        for _ in range(5):
            share_id = uuid.uuid4().hex[:12]
            exists = conn.execute(
                "SELECT 1 FROM shares WHERE id = ?", (share_id,)
            ).fetchone()
            if exists:
                continue
            conn.execute(
                "INSERT INTO shares (id, user_id, url, title, summary, mindmap) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (share_id, user_id, url, (title or "")[:200], summary, mindmap or ""),
            )
            return share_id
    raise RuntimeError("生成分享 ID 失败")


def get_share(share_id: str) -> dict | None:
    if not share_id:
        return None
    with get_db() as conn:
        row = conn.execute(
            "SELECT id, url, title, summary, mindmap, created_at FROM shares WHERE id = ?",
            (share_id,),
        ).fetchone()
        return dict(row) if row else None
