"""
データベース管理 — ローカル SQLite / Turso 自動切替

環境変数 TURSO_URL + TURSO_TOKEN が設定されていれば Turso（クラウド永続）、
なければローカル SQLite を使う。
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any, Optional

import config

# ── Turso クライアント（遅延インポート） ──

_turso_client: Any = None


def _get_turso_client() -> Any:
    """TURSO_URL が設定されていれば libsql_client を初期化して返す"""
    global _turso_client
    if _turso_client is None and config.TURSO_URL and config.TURSO_TOKEN:
        try:
            import libsql_client
            _turso_client = libsql_client.create_client_sync(
                url=config.TURSO_URL,
                auth_token=config.TURSO_TOKEN,
            )
        except ImportError:
            raise ImportError(
                "Turso を使うには 'pip install libsql-client' を実行してください"
            )
    return _turso_client


# ── 接続ラッパー ──

class _TursoCursor:
    """Turso の ResultSet を sqlite3.Cursor 風にラップ"""

    def __init__(self, result_set: Any) -> None:
        self._rows = result_set.rows if result_set else []
        self._pos = 0
        self.lastrowid: Optional[int] = (
            int(result_set.last_insert_rowid)
            if result_set and hasattr(result_set, "last_insert_rowid") and result_set.last_insert_rowid
            else None
        )

    def fetchone(self) -> Optional[dict[str, Any]]:
        if self._pos < len(self._rows):
            row = self._rows[self._pos]
            self._pos += 1
            return dict(row) if hasattr(row, "keys") else row
        return None

    def fetchall(self) -> list[dict[str, Any]]:
        return [dict(r) if hasattr(r, "keys") else r for r in self._rows]

    def __iter__(self):
        return iter(self._rows)


class _Connection:
    """sqlite3.Connection と Turso を透過的に扱うラッパー"""

    def __init__(self) -> None:
        self._turso = _get_turso_client()
        if self._turso:
            self._mode = "turso"
        else:
            import sqlite3
            self._mode = "sqlite"
            self._conn: Any = sqlite3.connect(config.DATABASE_PATH)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")

    def execute(self, sql: str, params: Sequence[Any] = ()) -> _TursoCursor:
        if self._mode == "turso":
            return _TursoCursor(self._turso.execute(sql, params))
        else:
            return self._conn.execute(sql, params)

    def executescript(self, sql: str) -> None:
        if self._mode == "turso":
            for stmt in sql.split(";"):
                stmt = stmt.strip()
                if stmt:
                    self._turso.execute(stmt)
        else:
            self._conn.executescript(sql)

    def commit(self) -> None:
        if self._mode == "sqlite":
            self._conn.commit()
        # Turso はオートコミット

    def close(self) -> None:
        if self._mode == "sqlite":
            self._conn.close()


# ── 公開インターフェース ──

def get_connection() -> _Connection:
    return _Connection()


# ── DB 初期化 ──

def init_db() -> None:
    """テーブルを作成（未存在時のみ）"""
    conn = get_connection()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS products (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            name        TEXT    NOT NULL,
            description TEXT,
            price       INTEGER NOT NULL,
            image_url   TEXT,
            created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
            is_active   INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS tickets (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id      INTEGER NOT NULL,
            buyer_id        INTEGER NOT NULL,
            channel_id      INTEGER,
            status          TEXT    NOT NULL DEFAULT 'pending',
            paypay_link     TEXT,
            expected_amount INTEGER NOT NULL,
            paid_amount     INTEGER,
            payment_ref     TEXT,
            created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
            updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (product_id) REFERENCES products(id)
        );

        CREATE TABLE IF NOT EXISTS payment_logs (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            ticket_id   INTEGER NOT NULL,
            amount      INTEGER NOT NULL,
            paypay_ref  TEXT,
            raw_data    TEXT,
            created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (ticket_id) REFERENCES tickets(id)
        );
    """)
    conn.commit()
    conn.close()


# ── Product CRUD ──

def add_product(name: str, description: str, price: int,
                image_url: str = None) -> int:
    conn = get_connection()
    cur = conn.execute(
        "INSERT INTO products (name, description, price, image_url) VALUES (?, ?, ?, ?)",
        (name, description, price, image_url)
    )
    conn.commit()
    pid = cur.lastrowid
    conn.close()
    return pid


def get_product(product_id: int) -> dict | None:
    conn = get_connection()
    row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_active_products() -> list[dict]:
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM products WHERE is_active = 1 ORDER BY created_at DESC"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def deactivate_product(product_id: int) -> bool:
    conn = get_connection()
    conn.execute("UPDATE products SET is_active = 0 WHERE id = ?", (product_id,))
    conn.commit()
    conn.close()
    return True


# ── Ticket CRUD ──

def create_ticket(product_id: int, buyer_id: int, expected_amount: int,
                  paypay_link: str = None, channel_id: int = None) -> int:
    conn = get_connection()
    cur = conn.execute(
        """INSERT INTO tickets (product_id, buyer_id, expected_amount, paypay_link, channel_id, status)
           VALUES (?, ?, ?, ?, ?, 'awaiting_payment')""",
        (product_id, buyer_id, expected_amount, paypay_link, channel_id)
    )
    conn.commit()
    tid = cur.lastrowid
    conn.close()
    return tid


def get_ticket(ticket_id: int) -> dict | None:
    conn = get_connection()
    row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_ticket_by_channel(channel_id: int) -> dict | None:
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM tickets WHERE channel_id = ?", (channel_id,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def update_ticket_status(ticket_id: int, status: str, **kwargs) -> None:
    conn = get_connection()
    fields = ["status = ?", "updated_at = ?"]
    values = [status, datetime.now(timezone.utc).isoformat()]

    for key, val in kwargs.items():
        if key in ("paid_amount", "payment_ref", "paypay_link"):
            fields.append(f"{key} = ?")
            values.append(val)

    sql = f"UPDATE tickets SET {', '.join(fields)} WHERE id = ?"
    values.append(ticket_id)
    conn.execute(sql, values)
    conn.commit()
    conn.close()


def get_open_tickets() -> list[dict]:
    conn = get_connection()
    rows = conn.execute(
        """SELECT * FROM tickets
           WHERE status IN ('pending', 'awaiting_payment', 'payment_submitted')
           ORDER BY created_at ASC"""
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Payment Logs ──

def log_payment(ticket_id: int, amount: int, paypay_ref: str = None,
                raw_data: str = None) -> None:
    conn = get_connection()
    conn.execute(
        "INSERT INTO payment_logs (ticket_id, amount, paypay_ref, raw_data) VALUES (?, ?, ?, ?)",
        (ticket_id, amount, paypay_ref, raw_data)
    )
    conn.commit()
    conn.close()
