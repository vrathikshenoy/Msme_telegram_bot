"""
Async database layer using aiosqlite.
Handles users, bids, PDF documents, notifications, and sync progress.
"""

import aiosqlite
import hashlib
import json
import logging
from datetime import datetime
from contextlib import asynccontextmanager
from typing import Any

from config import DB_NAME, VALID_USER_FIELDS

logger = logging.getLogger(__name__)


@asynccontextmanager
async def get_db():
    """Async context manager for database connections."""
    conn = await aiosqlite.connect(DB_NAME, timeout=20)
    conn.row_factory = aiosqlite.Row
    try:
        yield conn
    finally:
        await conn.close()


async def init_db() -> None:
    """Initialize all tables and indexes."""
    async with get_db() as conn:
        # Users table
        await conn.execute('''
        CREATE TABLE IF NOT EXISTS users (
            chat_id INTEGER PRIMARY KEY,
            name TEXT,
            gstn TEXT,
            business_type TEXT,
            sector TEXT,
            keywords TEXT,
            last_notified TEXT,
            created_at TEXT
        )
        ''')

        # Bids table — metadata from GeM listing
        await conn.execute('''
        CREATE TABLE IF NOT EXISTS bids (
            bid_number TEXT PRIMARY KEY,
            bid_id TEXT,
            items TEXT,
            quantity TEXT,
            department TEXT,
            start_date TEXT,
            end_date TEXT,
            bid_type TEXT,
            portal TEXT DEFAULT 'gem',
            created_at TEXT,
            updated_at TEXT
        )
        ''')

        # PDF documents table
        await conn.execute('''
        CREATE TABLE IF NOT EXISTS pdf_documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bid_number TEXT NOT NULL,
            pdf_type TEXT NOT NULL,
            file_path TEXT NOT NULL,
            file_hash TEXT NOT NULL,
            extracted_text TEXT,
            structured_data TEXT,
            download_date TEXT,
            FOREIGN KEY (bid_number) REFERENCES bids(bid_number)
        )
        ''')

        # Notifications table — dedup alerts per user
        await conn.execute('''
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            bid_number TEXT NOT NULL,
            notification_type TEXT DEFAULT 'new_bid',
            notified_at TEXT NOT NULL,
            UNIQUE(chat_id, bid_number, notification_type)
        )
        ''')

        # Sync progress table
        await conn.execute('''
        CREATE TABLE IF NOT EXISTS sync_progress (
            id INTEGER PRIMARY KEY,
            last_page INTEGER,
            updated_at TEXT
        )
        ''')

        # Indexes
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_bids_created ON bids(created_at)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_bids_end_date ON bids(end_date)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_pdf_bid ON pdf_documents(bid_number)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_pdf_hash ON pdf_documents(file_hash)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_user_keywords ON users(keywords)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_notif_user ON notifications(chat_id, bid_number)")

        # Migrations
        cursor = await conn.execute("PRAGMA table_info(users)")
        rows = await cursor.fetchall()
        existing_columns = {row[1] for row in rows}
        migrations = {"name": "TEXT", "gstn": "TEXT", "business_type": "TEXT", "sector": "TEXT", "created_at": "TEXT"}
        for col, col_type in migrations.items():
            if col not in existing_columns:
                await conn.execute(f"ALTER TABLE users ADD COLUMN {col} {col_type}")
                logger.info(f"Migrated: added '{col}' to users table")

        await conn.commit()
        logger.info("Database initialized successfully")


# ─── Bid Helpers ─────────────────────────────────────────────────

async def upsert_bid(bid_data: dict[str, Any]) -> bool:
    """Insert or update a bid. Returns True if new, False if updated."""
    async with get_db() as conn:
        cursor = await conn.execute(
            'SELECT 1 FROM bids WHERE bid_number = ?', (bid_data['bid_number'],)
        )
        exists = await cursor.fetchone()

        if exists:
            await conn.execute('''
            UPDATE bids SET bid_id=?, items=?, quantity=?, department=?,
                start_date=?, end_date=?, bid_type=?, updated_at=?
            WHERE bid_number=?
            ''', (
                bid_data.get('bid_id', ''), bid_data.get('items', ''),
                bid_data.get('quantity', ''), bid_data.get('department', ''),
                bid_data.get('start_date', ''), bid_data.get('end_date', ''),
                bid_data.get('bid_type', ''), datetime.now().isoformat(),
                bid_data['bid_number'],
            ))
            await conn.commit()
            return False
        else:
            await conn.execute('''
            INSERT INTO bids (bid_number, bid_id, items, quantity, department,
                start_date, end_date, bid_type, portal, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'gem', ?, ?)
            ''', (
                bid_data['bid_number'], bid_data.get('bid_id', ''),
                bid_data.get('items', ''), bid_data.get('quantity', ''),
                bid_data.get('department', ''), bid_data.get('start_date', ''),
                bid_data.get('end_date', ''), bid_data.get('bid_type', ''),
                datetime.now().isoformat(), datetime.now().isoformat(),
            ))
            await conn.commit()
            return True


async def get_bid(bid_number: str) -> dict[str, Any] | None:
    """Get a bid by number."""
    async with get_db() as conn:
        cursor = await conn.execute('SELECT * FROM bids WHERE bid_number = ?', (bid_number,))
        row = await cursor.fetchone()
        return dict(row) if row else None


async def get_recent_bids(limit: int = 50) -> list[dict[str, Any]]:
    """Get most recent bids."""
    async with get_db() as conn:
        cursor = await conn.execute(
            'SELECT * FROM bids ORDER BY created_at DESC LIMIT ?', (limit,)
        )
        return [dict(row) for row in await cursor.fetchall()]


async def search_bids(query: str, limit: int = 20) -> list[dict[str, Any]]:
    """Search bids by keyword in items or department."""
    async with get_db() as conn:
        cursor = await conn.execute(
            '''SELECT * FROM bids 
            WHERE items LIKE ? OR department LIKE ? OR bid_number LIKE ?
            ORDER BY created_at DESC LIMIT ?''',
            (f'%{query}%', f'%{query}%', f'%{query}%', limit)
        )
        return [dict(row) for row in await cursor.fetchall()]


# ─── PDF Document Helpers ───────────────────────────────────────

async def save_pdf_record(
    bid_number: str, pdf_type: str, file_path: str, file_hash: str
) -> int:
    """Save a PDF document record. Returns the record ID."""
    async with get_db() as conn:
        cursor = await conn.execute('''
        INSERT INTO pdf_documents (bid_number, pdf_type, file_path, file_hash, download_date)
        VALUES (?, ?, ?, ?, ?)
        ''', (bid_number, pdf_type, file_path, file_hash, datetime.now().isoformat()))
        await conn.commit()
        return cursor.lastrowid


async def get_pdf_hash(bid_number: str, pdf_type: str) -> str | None:
    """Get the latest hash for a bid's PDF type."""
    async with get_db() as conn:
        cursor = await conn.execute(
            '''SELECT file_hash FROM pdf_documents 
            WHERE bid_number = ? AND pdf_type = ? 
            ORDER BY download_date DESC LIMIT 1''',
            (bid_number, pdf_type)
        )
        row = await cursor.fetchone()
        return row[0] if row else None


async def update_pdf_text(pdf_id: int, extracted_text: str, structured_data: dict) -> None:
    """Update extracted text and structured data for a PDF record."""
    async with get_db() as conn:
        await conn.execute(
            '''UPDATE pdf_documents SET extracted_text = ?, structured_data = ? WHERE id = ?''',
            (extracted_text, json.dumps(structured_data), pdf_id)
        )
        await conn.commit()


async def get_bid_documents(bid_number: str) -> list[dict[str, Any]]:
    """Get all PDF documents for a bid."""
    async with get_db() as conn:
        cursor = await conn.execute(
            'SELECT * FROM pdf_documents WHERE bid_number = ? ORDER BY download_date DESC',
            (bid_number,)
        )
        return [dict(row) for row in await cursor.fetchall()]


# ─── User Helpers ────────────────────────────────────────────────

async def register_user_step1(chat_id: int, name: str) -> None:
    """Register a new user or update their name."""
    async with get_db() as conn:
        await conn.execute(
            'INSERT OR IGNORE INTO users (chat_id, name, created_at) VALUES (?, ?, ?)',
            (chat_id, name, datetime.now().isoformat())
        )
        await conn.execute('UPDATE users SET name = ? WHERE chat_id = ?', (name, chat_id))
        await conn.commit()


async def update_user_field(chat_id: int, field: str, value: str) -> bool:
    """Update a single user field. Protected via whitelist."""
    if field not in VALID_USER_FIELDS:
        logger.warning(f"Rejected update_user_field: invalid field '{field}'")
        return False
    async with get_db() as conn:
        await conn.execute(f'UPDATE users SET {field} = ? WHERE chat_id = ?', (value, chat_id))
        await conn.commit()
    return True


async def get_user(chat_id: int) -> dict[str, Any] | None:
    async with get_db() as conn:
        cursor = await conn.execute('SELECT * FROM users WHERE chat_id = ?', (chat_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None


async def get_all_users() -> list[dict[str, Any]]:
    async with get_db() as conn:
        cursor = await conn.execute('SELECT * FROM users WHERE keywords IS NOT NULL')
        return [dict(row) for row in await cursor.fetchall()]


async def delete_user(chat_id: int) -> bool:
    async with get_db() as conn:
        cursor = await conn.execute('SELECT 1 FROM users WHERE chat_id = ?', (chat_id,))
        if not await cursor.fetchone():
            return False
        await conn.execute('DELETE FROM notifications WHERE chat_id = ?', (chat_id,))
        await conn.execute('DELETE FROM users WHERE chat_id = ?', (chat_id,))
        await conn.commit()
    return True


# ─── Notification Dedup ─────────────────────────────────────────

async def has_been_notified(chat_id: int, bid_number: str, notif_type: str = "new_bid") -> bool:
    async with get_db() as conn:
        cursor = await conn.execute(
            'SELECT 1 FROM notifications WHERE chat_id = ? AND bid_number = ? AND notification_type = ?',
            (chat_id, bid_number, notif_type)
        )
        return await cursor.fetchone() is not None


async def record_notification(chat_id: int, bid_number: str, notif_type: str = "new_bid") -> None:
    async with get_db() as conn:
        await conn.execute(
            'INSERT OR IGNORE INTO notifications (chat_id, bid_number, notification_type, notified_at) VALUES (?, ?, ?, ?)',
            (chat_id, bid_number, notif_type, datetime.now().isoformat())
        )
        await conn.commit()


# ─── Stats ──────────────────────────────────────────────────────

async def get_stats() -> dict[str, int]:
    async with get_db() as conn:
        u = (await (await conn.execute('SELECT COUNT(*) FROM users')).fetchone())[0]
        b = (await (await conn.execute('SELECT COUNT(*) FROM bids')).fetchone())[0]
        p = (await (await conn.execute('SELECT COUNT(*) FROM pdf_documents')).fetchone())[0]
        n = (await (await conn.execute('SELECT COUNT(*) FROM notifications')).fetchone())[0]
        return {"users": u, "bids": b, "pdfs": p, "notifications": n}


async def get_last_scraped_page() -> int:
    async with get_db() as conn:
        cursor = await conn.execute('SELECT last_page FROM sync_progress WHERE id = 1')
        row = await cursor.fetchone()
        return row[0] if row else 0


async def update_last_scraped_page(page: int) -> None:
    async with get_db() as conn:
        await conn.execute(
            'INSERT OR REPLACE INTO sync_progress (id, last_page, updated_at) VALUES (1, ?, ?)',
            (page, datetime.now().isoformat())
        )
        await conn.commit()
