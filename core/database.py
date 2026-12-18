"""ชั้นเก็บข้อมูล (SQLite) สำหรับบิล, ตั๋วสอบถาม, รีวิว และ VIP"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id          INTEGER NOT NULL,
    job_type          TEXT    NOT NULL DEFAULT 'NORMAL',   -- NORMAL | EXTEND
    parent_job_id     INTEGER,
    customer_id       INTEGER NOT NULL,
    staff_id          INTEGER NOT NULL,                    -- พนักงานหลัก (คนกดรับงาน)
    co_staff          TEXT    NOT NULL DEFAULT '[]',       -- JSON list พนักงานร่วม (บิลหลายพนักงาน)
    co_customers      TEXT    NOT NULL DEFAULT '[]',       -- JSON list ลูกค้าที่มาด้วย (customer_id = คนจ่าย)
    accepted_by       TEXT    NOT NULL DEFAULT '[]',       -- JSON list พนักงานที่กดรับงานแล้ว (ทุกคนต้องรับ)
    staff_shares      TEXT    NOT NULL DEFAULT '{}',       -- JSON {staff_id: ส่วนแบ่ง} ตอนเปิดบิล
    voucher_id        INTEGER,                             -- คูปองเหรียญ Pandora ที่ใช้กับบิลนี้
    coin_cost         REAL    NOT NULL DEFAULT 0,          -- ส่วนลดจากคูปอง (ร้านออกเงินส่วนนี้ พนักงานได้เต็ม)
    services          TEXT    NOT NULL,                    -- JSON list ของ service key
    room              TEXT,
    note              TEXT,
    start_time        TEXT    NOT NULL,                    -- ISO UTC
    end_time          TEXT    NOT NULL,                    -- ISO UTC
    duration_minutes  INTEGER NOT NULL DEFAULT 0,
    vip_tier          TEXT,                                  -- NULL | lace | desire | obsession (ระดับตอนเปิดบิล)
    quota_services    TEXT    NOT NULL DEFAULT '[]',          -- JSON list ของ service key ที่ใช้สิทธิ์ฟรีในบิลนี้
    quota_cycle       TEXT,                                   -- รอบเดือนที่ใช้สิทธิ์ฟรี (เช่น '2026-08') ไว้คืนสิทธิ์ตอนยกเลิก
    total_price       REAL    NOT NULL DEFAULT 0,
    staff_share       REAL    NOT NULL DEFAULT 0,
    shop_share        REAL    NOT NULL DEFAULT 0,
    status            TEXT    NOT NULL DEFAULT 'PENDING_STAFF',
    opened_by         INTEGER,
    created_at        TEXT    NOT NULL,
    accepted_at       TEXT,
    paid_at           TEXT,
    cancelled_at      TEXT,
    notified_start    INTEGER NOT NULL DEFAULT 0,
    notified_end      INTEGER NOT NULL DEFAULT 0,
    review_sent       INTEGER NOT NULL DEFAULT 0,
    reviewed          INTEGER NOT NULL DEFAULT 0,
    sheet_logged      INTEGER NOT NULL DEFAULT 0,
    slip_url          TEXT
);

CREATE TABLE IF NOT EXISTS tickets (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id      INTEGER NOT NULL,
    customer_id   INTEGER NOT NULL,
    admin_id      INTEGER,
    status        TEXT    NOT NULL DEFAULT 'OPEN',   -- OPEN | ACTIVE | CLOSED
    created_at    TEXT    NOT NULL,
    accepted_at   TEXT,
    closed_at     TEXT,
    last_activity TEXT    NOT NULL,
    admin_msg_id  INTEGER
);

CREATE TABLE IF NOT EXISTS reviews (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id        INTEGER NOT NULL,
    guild_id      INTEGER NOT NULL,
    customer_id   INTEGER NOT NULL,
    staff_id      INTEGER NOT NULL,
    staff_name    TEXT,
    services      TEXT,
    stars         INTEGER NOT NULL,
    spice         INTEGER NOT NULL,
    content       TEXT,
    status        TEXT    NOT NULL DEFAULT 'PENDING', -- PENDING | APPROVED | REJECTED
    created_at    TEXT    NOT NULL,
    handled_at    TEXT,
    handled_by    INTEGER,
    admin_msg_id  INTEGER,
    public_msg_id INTEGER
);

CREATE TABLE IF NOT EXISTS vip_orders (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id        INTEGER NOT NULL,
    customer_id     INTEGER NOT NULL,
    package_key     TEXT    NOT NULL,
    base_price      REAL    NOT NULL,
    discount_code   TEXT,
    discount_amount REAL    NOT NULL DEFAULT 0,
    total_price     REAL    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'AWAITING_PAYMENT',
    created_at      TEXT    NOT NULL,
    paid_at         TEXT,
    expires_at      TEXT,
    slip_url        TEXT
);

CREATE TABLE IF NOT EXISTS vip_members (
    user_id       INTEGER PRIMARY KEY,
    tier          TEXT,             -- lace | desire | obsession
    package_key   TEXT,             -- แพ็กเกจที่ซื้อล่าสุด (NULL ถ้าได้จากการอัปเกรดฟรี)
    role_id       INTEGER,
    streak_months INTEGER NOT NULL DEFAULT 0,  -- เดือนสะสมต่อเนื่องของระดับปัจจุบัน (ใช้แจ้งอัปเกรดฟรีครบ 12 เดือน)
    expires_at    TEXT,
    updated_at    TEXT
);

CREATE TABLE IF NOT EXISTS vip_quota_usage (
    user_id     INTEGER NOT NULL,
    service_key TEXT    NOT NULL,
    cycle_month TEXT    NOT NULL,   -- 'YYYY-MM' เวลาไทย
    used        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, service_key, cycle_month)
);

CREATE TABLE IF NOT EXISTS vip_upgrade_requests (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id      INTEGER NOT NULL,
    user_id       INTEGER NOT NULL,
    from_tier     TEXT    NOT NULL,
    to_tier       TEXT    NOT NULL,
    streak_months INTEGER NOT NULL,
    status        TEXT    NOT NULL DEFAULT 'PENDING',  -- PENDING | APPROVED | REJECTED
    created_at    TEXT    NOT NULL,
    handled_at    TEXT,
    handled_by    INTEGER,
    admin_msg_id  INTEGER
);

CREATE TABLE IF NOT EXISTS pending_slips (
    user_id    INTEGER PRIMARY KEY,
    kind       TEXT    NOT NULL,   -- JOB | VIP
    ref_id     INTEGER NOT NULL,
    created_at TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS attendance (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    clock_in    TEXT    NOT NULL,
    clock_out   TEXT,
    auto_closed INTEGER NOT NULL DEFAULT 0,   -- 1 = บอทปิดให้เพราะลืมกดออกงาน
    warned      INTEGER NOT NULL DEFAULT 0,   -- 1 = ส่ง DM เตือนลืมออกงานแล้ว
    edited_by   INTEGER,                      -- แอดมินที่แก้เวลาล่าสุด
    note        TEXT,
    prefs       TEXT                          -- JSON: งานที่รับวันนี้ {accepts, avoid_ids, avoid_text}
);

CREATE TABLE IF NOT EXISTS coin_ledger (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    delta       INTEGER NOT NULL,            -- + ได้เหรียญ / - ใช้หรือถูกดึงคืน
    kind        TEXT    NOT NULL,            -- EARN | REVOKE | ADMIN | REDEEM | REFUND | EXPIRE
    reason      TEXT    NOT NULL,
    ref         TEXT,                        -- เช่น job:12 / review:3 / voucher:5 (ใช้ดึงคืน/กันได้ซ้ำ)
    by_user     INTEGER,
    created_at  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS coin_vouchers (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    reward_key  TEXT    NOT NULL,
    cost        INTEGER NOT NULL,
    status      TEXT    NOT NULL DEFAULT 'ACTIVE',   -- ACTIVE | USED | EXPIRED
    created_at  TEXT    NOT NULL,
    expires_at  TEXT    NOT NULL,
    used_job_id INTEGER,
    used_at     TEXT
);

CREATE INDEX IF NOT EXISTS idx_coin_ledger_user ON coin_ledger(user_id);
CREATE INDEX IF NOT EXISTS idx_coin_vouchers_user ON coin_vouchers(user_id, status);

CREATE TABLE IF NOT EXISTS staff_payout (
    user_id      INTEGER PRIMARY KEY,
    bank         TEXT    NOT NULL,   -- ธนาคาร หรือ "พร้อมเพย์"
    account_no   TEXT    NOT NULL,   -- เลขบัญชี / เบอร์หรือเลขบัตรพร้อมเพย์ (เก็บเป็นข้อความ กันเลข 0 นำหน้าหาย)
    account_name TEXT    NOT NULL,
    updated_at   TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_checkin (
    day        TEXT    NOT NULL,   -- YYYY-MM-DD (เวลาไทย)
    user_id    INTEGER NOT NULL,
    status     TEXT    NOT NULL,   -- IN | OFF
    checked_at TEXT    NOT NULL,
    PRIMARY KEY (day, user_id)
);

CREATE TABLE IF NOT EXISTS rollcall_boards (
    message_id  INTEGER PRIMARY KEY,   -- ข้อความกระดานใน Discord
    channel_id  INTEGER NOT NULL,
    topic       TEXT    NOT NULL,      -- หัวข้อ เช่น ประชุมทีม / อีเวนต์คืนวันเสาร์
    when_text   TEXT,                  -- วันเวลา (ข้อความอิสระ)
    staff_only  INTEGER NOT NULL DEFAULT 0,
    closed      INTEGER NOT NULL DEFAULT 0,
    created_by  INTEGER NOT NULL,
    created_at  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS rollcall_answers (
    message_id INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    status     TEXT    NOT NULL,   -- YES | MAYBE | NO
    answered_at TEXT   NOT NULL,
    PRIMARY KEY (message_id, user_id)
);

-- เบิกเงินร้านไปใช้ (แอดมินบันทึก) — หักจากรายได้ร้านในสรุปรอบ
CREATE TABLE IF NOT EXISTS withdrawals (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    amount       REAL    NOT NULL,
    purpose      TEXT    NOT NULL,
    note         TEXT,
    admin_id     INTEGER NOT NULL,
    created_at   TEXT    NOT NULL,
    status       TEXT    NOT NULL DEFAULT 'ACTIVE',   -- ACTIVE | CANCELLED
    cancelled_at TEXT,
    cancelled_by INTEGER
);
CREATE INDEX IF NOT EXISTS idx_withdrawals_time ON withdrawals(created_at);

-- เวลาว่างรับเล่นเกมนอกเวลาร้าน (พนักงานลงเองในเมนูพนักงาน) — ลูกค้าดูได้ใน /panel_request
CREATE TABLE IF NOT EXISTS game_availability (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    kind       TEXT    NOT NULL,   -- WEEKLY (ประจำทุกสัปดาห์) | DATE (เพิ่มเฉพาะวัน) | OFF (วันนั้นไม่ว่างทั้งวัน)
    weekday    INTEGER,            -- WEEKLY: 0=จันทร์ … 6=อาทิตย์
    day        TEXT,               -- DATE / OFF: YYYY-MM-DD
    start_min  INTEGER,            -- นาทีนับจากเที่ยงคืน
    end_min    INTEGER,            -- มากกว่า start_min (ข้ามเที่ยงคืน = เกิน 1440)
    created_at TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_game_av_user ON game_availability(user_id);

CREATE INDEX IF NOT EXISTS idx_attendance_user ON attendance(user_id, clock_out);
CREATE INDEX IF NOT EXISTS idx_attendance_in ON attendance(clock_in);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_customer ON jobs(customer_id);
CREATE INDEX IF NOT EXISTS idx_tickets_customer ON tickets(customer_id, status);
"""


class Database:
    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self.conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.execute("PRAGMA journal_mode=WAL")
        await self.conn.execute("PRAGMA foreign_keys=ON")
        await self.conn.executescript(SCHEMA)
        await self._migrate()
        await self.conn.commit()

    async def _migrate(self) -> None:
        """เพิ่มคอลัมน์ใหม่ให้ฐานข้อมูลเก่า (เช่น ไฟล์ที่คัดลอกมาจาก OLP-Noir)"""
        assert self.conn is not None
        async with self.conn.execute("PRAGMA table_info(jobs)") as cur:
            columns = {row[1] for row in await cur.fetchall()}
        if "co_staff" not in columns:
            await self.conn.execute("ALTER TABLE jobs ADD COLUMN co_staff TEXT NOT NULL DEFAULT '[]'")
        if "co_customers" not in columns:
            await self.conn.execute("ALTER TABLE jobs ADD COLUMN co_customers TEXT NOT NULL DEFAULT '[]'")
        if "voucher_id" not in columns:
            await self.conn.execute("ALTER TABLE jobs ADD COLUMN voucher_id INTEGER")
        if "coin_cost" not in columns:
            await self.conn.execute("ALTER TABLE jobs ADD COLUMN coin_cost REAL NOT NULL DEFAULT 0")
        if "accepted_by" not in columns:
            await self.conn.execute("ALTER TABLE jobs ADD COLUMN accepted_by TEXT NOT NULL DEFAULT '[]'")
        if "staff_shares" not in columns:  # {staff_id: ส่วนแบ่ง} ตอนเปิดบิล
            await self.conn.execute("ALTER TABLE jobs ADD COLUMN staff_shares TEXT NOT NULL DEFAULT '{}'")
        async with self.conn.execute("PRAGMA table_info(attendance)") as cur:
            columns = {row[1] for row in await cur.fetchall()}
        if "prefs" not in columns:
            await self.conn.execute("ALTER TABLE attendance ADD COLUMN prefs TEXT")
        async with self.conn.execute("PRAGMA table_info(vip_members)") as cur:
            columns = {row[1] for row in await cur.fetchall()}
        if "expired_at" not in columns:  # วันหมดอายุล่าสุด (เก็บไว้แสดงในชีต หลังบอทเคลียร์ expires_at ตอนหมดอายุ)
            await self.conn.execute("ALTER TABLE vip_members ADD COLUMN expired_at TEXT")

    async def close(self) -> None:
        if self.conn is not None:
            await self.conn.close()
            self.conn = None

    # ----------------------------------------------------------- low level
    async def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        assert self.conn is not None
        cur = await self.conn.execute(sql, tuple(params))
        await self.conn.commit()
        return cur.lastrowid or 0

    async def execute_count(self, sql: str, params: Iterable[Any] = ()) -> int:
        """รัน UPDATE/DELETE แล้วคืนจำนวนแถวที่ถูกแก้ (ใช้ทำ 'ใครกดก่อนได้ก่อน' กันกดซ้ำ/กดพร้อมกัน)"""
        assert self.conn is not None
        cur = await self.conn.execute(sql, tuple(params))
        await self.conn.commit()
        return cur.rowcount

    async def fetchone(self, sql: str, params: Iterable[Any] = ()) -> dict | None:
        assert self.conn is not None
        async with self.conn.execute(sql, tuple(params)) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def fetchall(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        assert self.conn is not None
        async with self.conn.execute(sql, tuple(params)) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def _update(self, table: str, row_id: int, fields: dict[str, Any]) -> None:
        if not fields:
            return
        assign = ", ".join(f"{k} = ?" for k in fields)
        await self.execute(f"UPDATE {table} SET {assign} WHERE id = ?", (*fields.values(), row_id))

    # --------------------------------------------------------- เบิกเงิน
    async def create_withdrawal(self, **fields: Any) -> int:
        cols = ", ".join(fields)
        marks = ", ".join("?" for _ in fields)
        return await self.execute(f"INSERT INTO withdrawals ({cols}) VALUES ({marks})", tuple(fields.values()))

    async def get_withdrawal(self, wid: int) -> dict | None:
        return await self.fetchone("SELECT * FROM withdrawals WHERE id = ?", (wid,))

    async def withdrawals_between(self, start_iso: str, end_iso: str) -> list[dict]:
        return await self.fetchall(
            "SELECT * FROM withdrawals WHERE status = 'ACTIVE' AND created_at >= ? AND created_at < ? ORDER BY id",
            (start_iso, end_iso),
        )

    async def cancel_withdrawal(self, wid: int, admin_id: int, now_iso: str) -> bool:
        """ยกเลิกรายการเบิก (กดซ้ำ/กดพร้อมกันได้ผลครั้งเดียว)"""
        return bool(await self.execute_count(
            "UPDATE withdrawals SET status = 'CANCELLED', cancelled_at = ?, cancelled_by = ? "
            "WHERE id = ? AND status = 'ACTIVE'",
            (now_iso, admin_id, wid),
        ))

    # ---------------------------------------------------------------- jobs
    async def create_job(self, **fields: Any) -> int:
        fields = dict(fields)
        fields["services"] = json.dumps(fields.get("services", []), ensure_ascii=False)
        fields["quota_services"] = json.dumps(fields.get("quota_services", []), ensure_ascii=False)
        fields["co_staff"] = json.dumps(fields.get("co_staff", []))
        fields["co_customers"] = json.dumps(fields.get("co_customers", []))
        fields["accepted_by"] = json.dumps(fields.get("accepted_by", []))
        fields["staff_shares"] = json.dumps({str(k): v for k, v in (fields.get("staff_shares") or {}).items()})
        cols = ", ".join(fields)
        holders = ", ".join("?" for _ in fields)
        return await self.execute(f"INSERT INTO jobs ({cols}) VALUES ({holders})", tuple(fields.values()))

    @staticmethod
    def _decode_job(job: dict) -> dict:
        job["services"] = json.loads(job["services"])
        job["quota_services"] = json.loads(job["quota_services"] or "[]")
        job["co_staff"] = json.loads(job.get("co_staff") or "[]")
        job["co_customers"] = json.loads(job.get("co_customers") or "[]")
        job["accepted_by"] = json.loads(job.get("accepted_by") or "[]")
        job["staff_shares"] = {int(k): float(v) for k, v in json.loads(job.get("staff_shares") or "{}").items()}
        return job

    async def get_job(self, job_id: int) -> dict | None:
        job = await self.fetchone("SELECT * FROM jobs WHERE id = ?", (job_id,))
        return self._decode_job(job) if job else None

    async def update_job(self, job_id: int, **fields: Any) -> None:
        await self._update("jobs", job_id, fields)

    async def claim_job(self, job_id: int, from_statuses: Iterable[str], **fields: Any) -> bool:
        """อัปเดตบิลเฉพาะเมื่อสถานะยังอยู่ใน from_statuses — คืน True ถ้าเราเป็นคนเปลี่ยนสำเร็จ"""
        statuses = list(from_statuses)
        assign = ", ".join(f"{k} = ?" for k in fields)
        holders = ", ".join("?" for _ in statuses)
        changed = await self.execute_count(
            f"UPDATE jobs SET {assign} WHERE id = ? AND status IN ({holders})",
            (*fields.values(), job_id, *statuses),
        )
        return changed > 0

    async def jobs_by_status(self, statuses: Iterable[str]) -> list[dict]:
        statuses = list(statuses)
        holders = ", ".join("?" for _ in statuses)
        rows = await self.fetchall(
            f"SELECT * FROM jobs WHERE status IN ({holders}) ORDER BY start_time", statuses
        )
        return [self._decode_job(row) for row in rows]

    async def active_jobs(self) -> list[dict]:
        return await self.jobs_by_status(["PENDING_STAFF", "ACCEPTED", "SLIP_PENDING", "PAID"])

    async def jobs_for_period(self, start_iso: str, end_iso: str) -> list[dict]:
        """บิลที่นับเข้ารอบจ่ายพนักงานนี้ = ชำระในช่วงนี้ + บิลที่คีย์ย้อนหลังในช่วงนี้แต่วันที่จริงอยู่ก่อนรอบ
        (บิลย้อนหลังข้ามจุดตัดยอดไปแล้ว ไม่มีสรุปรอบไหนนับ — ให้มานับรอบที่คีย์แทน)"""
        rows = await self.fetchall(
            "SELECT * FROM jobs WHERE status IN ('PAID','COMPLETED') AND ("
            "(paid_at >= ? AND paid_at < ?) OR (paid_at < ? AND created_at >= ? AND created_at < ?)"
            ") ORDER BY paid_at",
            (start_iso, end_iso, start_iso, start_iso, end_iso),
        )
        return [self._decode_job(row) for row in rows]

    async def jobs_paid_between(self, start_iso: str, end_iso: str) -> list[dict]:
        rows = await self.fetchall(
            "SELECT * FROM jobs WHERE status IN ('PAID','COMPLETED') "
            "AND paid_at >= ? AND paid_at < ? ORDER BY paid_at",
            (start_iso, end_iso),
        )
        return [self._decode_job(row) for row in rows]

    async def vip_orders_paid_between(self, start_iso: str, end_iso: str) -> list[dict]:
        """คำสั่งซื้อ VIP ที่ยืนยันสลิปแล้ว (รายได้ VIP) ในช่วงเวลา"""
        return await self.fetchall(
            "SELECT * FROM vip_orders WHERE status = 'ACTIVE' AND paid_at >= ? AND paid_at < ? ORDER BY paid_at",
            (start_iso, end_iso),
        )

    async def donation_totals(self, start_iso: str, end_iso: str) -> list[dict]:
        """ยอดโดเนทรวมรายลูกค้า (บิลที่ชำระแล้วในช่วงเวลา) เรียงมากไปน้อย"""
        return await self.fetchall(
            "SELECT customer_id, SUM(total_price) AS total, COUNT(*) AS bills FROM jobs "
            "WHERE status IN ('PAID','COMPLETED') AND paid_at >= ? AND paid_at < ? "
            "GROUP BY customer_id ORDER BY total DESC",
            (start_iso, end_iso),
        )

    # ------------------------------------------------------------- tickets
    async def create_ticket(self, **fields: Any) -> int:
        cols = ", ".join(fields)
        holders = ", ".join("?" for _ in fields)
        return await self.execute(
            f"INSERT INTO tickets ({cols}) VALUES ({holders})", tuple(fields.values())
        )

    async def get_ticket(self, ticket_id: int) -> dict | None:
        return await self.fetchone("SELECT * FROM tickets WHERE id = ?", (ticket_id,))

    async def update_ticket(self, ticket_id: int, **fields: Any) -> None:
        await self._update("tickets", ticket_id, fields)

    async def open_ticket_for_customer(self, customer_id: int) -> dict | None:
        return await self.fetchone(
            "SELECT * FROM tickets WHERE customer_id = ? AND status IN ('OPEN','ACTIVE') "
            "ORDER BY id DESC LIMIT 1",
            (customer_id,),
        )

    async def active_ticket_for_admin(self, admin_id: int) -> dict | None:
        return await self.fetchone(
            "SELECT * FROM tickets WHERE admin_id = ? AND status = 'ACTIVE' ORDER BY id DESC LIMIT 1",
            (admin_id,),
        )

    async def tickets_by_status(self, statuses: Iterable[str]) -> list[dict]:
        statuses = list(statuses)
        holders = ", ".join("?" for _ in statuses)
        return await self.fetchall(f"SELECT * FROM tickets WHERE status IN ({holders})", statuses)

    # ------------------------------------------------------------- reviews
    async def create_review(self, **fields: Any) -> int:
        cols = ", ".join(fields)
        holders = ", ".join("?" for _ in fields)
        return await self.execute(
            f"INSERT INTO reviews ({cols}) VALUES ({holders})", tuple(fields.values())
        )

    async def get_review(self, review_id: int) -> dict | None:
        return await self.fetchone("SELECT * FROM reviews WHERE id = ?", (review_id,))

    async def update_review(self, review_id: int, **fields: Any) -> None:
        await self._update("reviews", review_id, fields)

    async def review_for_job(self, job_id: int) -> dict | None:
        return await self.fetchone(
            "SELECT * FROM reviews WHERE job_id = ? AND status != 'REJECTED' ORDER BY id DESC LIMIT 1",
            (job_id,),
        )

    # ----------------------------------------------------------- vip orders
    async def create_vip_order(self, **fields: Any) -> int:
        cols = ", ".join(fields)
        holders = ", ".join("?" for _ in fields)
        return await self.execute(
            f"INSERT INTO vip_orders ({cols}) VALUES ({holders})", tuple(fields.values())
        )

    async def get_vip_order(self, order_id: int) -> dict | None:
        return await self.fetchone("SELECT * FROM vip_orders WHERE id = ?", (order_id,))

    async def update_vip_order(self, order_id: int, **fields: Any) -> None:
        await self._update("vip_orders", order_id, fields)

    async def vip_sheet_rows(self) -> list[dict]:
        """ข้อมูลสมาชิก VIP ทุกคน + ยอดซื้อรวม (สำหรับแท็บสมาชิก VIP ใน Google Sheets)"""
        return await self.fetchall(
            "SELECT m.*, COUNT(o.id) AS orders, COALESCE(SUM(o.total_price), 0) AS spent, MAX(o.paid_at) AS last_paid "
            "FROM vip_members m LEFT JOIN vip_orders o ON o.customer_id = m.user_id AND o.status = 'ACTIVE' "
            "GROUP BY m.user_id"
        )

    async def upsert_vip_member(
        self,
        user_id: int,
        tier: str,
        package_key: str | None,
        role_id: int,
        streak_months: int,
        expires_at: str,
        updated_at: str,
    ) -> None:
        await self.execute(
            "INSERT INTO vip_members (user_id, tier, package_key, role_id, streak_months, expires_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET "
            "tier = excluded.tier, package_key = excluded.package_key, role_id = excluded.role_id, "
            "streak_months = excluded.streak_months, expires_at = excluded.expires_at, "
            "updated_at = excluded.updated_at",
            (user_id, tier, package_key, role_id, streak_months, expires_at, updated_at),
        )

    async def get_vip_member(self, user_id: int) -> dict | None:
        return await self.fetchone("SELECT * FROM vip_members WHERE user_id = ?", (user_id,))

    async def active_vip_member(self, user_id: int, now_iso: str) -> dict | None:
        """คืนสถานะ VIP เฉพาะที่ยังไม่หมดอายุ (None ถ้าหมดอายุ/ไม่เคยเป็น VIP)"""
        row = await self.get_vip_member(user_id)
        if row and row["expires_at"] and row["expires_at"] > now_iso:
            return row
        return None

    # ------------------------------------------------------------- quota VIP
    async def get_quota_used(self, user_id: int, service_key: str, cycle_month: str) -> int:
        row = await self.fetchone(
            "SELECT used FROM vip_quota_usage WHERE user_id = ? AND service_key = ? AND cycle_month = ?",
            (user_id, service_key, cycle_month),
        )
        return int(row["used"]) if row else 0

    async def reserve_quota(self, user_id: int, service_key: str, cycle_month: str) -> None:
        await self.execute(
            "INSERT INTO vip_quota_usage (user_id, service_key, cycle_month, used) VALUES (?, ?, ?, 1) "
            "ON CONFLICT(user_id, service_key, cycle_month) DO UPDATE SET used = used + 1",
            (user_id, service_key, cycle_month),
        )

    async def release_quota(self, user_id: int, service_key: str, cycle_month: str) -> None:
        await self.execute(
            "UPDATE vip_quota_usage SET used = MAX(used - 1, 0) "
            "WHERE user_id = ? AND service_key = ? AND cycle_month = ?",
            (user_id, service_key, cycle_month),
        )

    # ------------------------------------------------------ upgrade requests
    async def create_upgrade_request(self, **fields: Any) -> int:
        cols = ", ".join(fields)
        holders = ", ".join("?" for _ in fields)
        return await self.execute(
            f"INSERT INTO vip_upgrade_requests ({cols}) VALUES ({holders})", tuple(fields.values())
        )

    async def get_upgrade_request(self, request_id: int) -> dict | None:
        return await self.fetchone("SELECT * FROM vip_upgrade_requests WHERE id = ?", (request_id,))

    async def update_upgrade_request(self, request_id: int, **fields: Any) -> None:
        await self._update("vip_upgrade_requests", request_id, fields)

    async def pending_upgrade_request(self, user_id: int, to_tier: str) -> dict | None:
        return await self.fetchone(
            "SELECT * FROM vip_upgrade_requests WHERE user_id = ? AND to_tier = ? AND status = 'PENDING'",
            (user_id, to_tier),
        )

    # ------------------------------------------------------- pending slips
    async def set_pending_slip(self, user_id: int, kind: str, ref_id: int, created_at: str) -> None:
        await self.execute(
            "INSERT INTO pending_slips (user_id, kind, ref_id, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET kind = excluded.kind, ref_id = excluded.ref_id, "
            "created_at = excluded.created_at",
            (user_id, kind, ref_id, created_at),
        )

    async def get_pending_slip(self, user_id: int) -> dict | None:
        return await self.fetchone("SELECT * FROM pending_slips WHERE user_id = ?", (user_id,))

    async def clear_pending_slip(self, user_id: int, kind: str | None = None, ref_id: int | None = None) -> bool:
        """ลบช่องรอสลิป — ถ้าระบุ kind/ref_id จะลบเฉพาะเมื่อยังชี้ไปที่รายการนั้น (ไม่ลบของบิลอื่น)"""
        if kind is None:
            return await self.execute_count("DELETE FROM pending_slips WHERE user_id = ?", (user_id,)) > 0
        return (
            await self.execute_count(
                "DELETE FROM pending_slips WHERE user_id = ? AND kind = ? AND ref_id = ?", (user_id, kind, ref_id)
            )
            > 0
        )

    # ---------------------------------------------------------- attendance
    async def open_attendance(self, user_id: int) -> dict | None:
        return await self.fetchone(
            "SELECT * FROM attendance WHERE user_id = ? AND clock_out IS NULL ORDER BY id DESC LIMIT 1",
            (user_id,),
        )

    async def latest_attendance(self, user_id: int) -> dict | None:
        return await self.fetchone(
            "SELECT * FROM attendance WHERE user_id = ? ORDER BY clock_in DESC LIMIT 1", (user_id,)
        )

    async def all_open_attendance(self) -> list[dict]:
        return await self.fetchall("SELECT * FROM attendance WHERE clock_out IS NULL")

    async def create_attendance(self, guild_id: int, user_id: int, clock_in: str) -> int:
        return await self.execute(
            "INSERT INTO attendance (guild_id, user_id, clock_in) VALUES (?, ?, ?)",
            (guild_id, user_id, clock_in),
        )

    async def update_attendance(self, row_id: int, **fields: Any) -> None:
        await self._update("attendance", row_id, fields)

    async def get_attendance(self, row_id: int) -> dict | None:
        return await self.fetchone("SELECT * FROM attendance WHERE id = ?", (row_id,))

    async def attendance_overlapping(self, start_iso: str, end_iso: str, user_id: int | None = None) -> list[dict]:
        """กะงานที่คาบเกี่ยวช่วงเวลา [start, end) รวมกะที่ยังไม่ออกงาน"""
        sql = "SELECT * FROM attendance WHERE clock_in < ? AND (clock_out IS NULL OR clock_out > ?)"
        params: list[Any] = [end_iso, start_iso]
        if user_id is not None:
            sql += " AND user_id = ?"
            params.append(user_id)
        return await self.fetchall(sql + " ORDER BY clock_in", params)

    # -------------------------------------------------------- staff payout
    async def get_payout(self, user_id: int) -> dict | None:
        return await self.fetchone("SELECT * FROM staff_payout WHERE user_id = ?", (user_id,))

    async def all_payouts(self) -> dict[int, dict]:
        return {row["user_id"]: row for row in await self.fetchall("SELECT * FROM staff_payout")}

    async def set_payout(self, user_id: int, bank: str, account_no: str, account_name: str, updated_at: str) -> None:
        await self.execute(
            "INSERT INTO staff_payout (user_id, bank, account_no, account_name, updated_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET bank = excluded.bank, account_no = excluded.account_no, "
            "account_name = excluded.account_name, updated_at = excluded.updated_at",
            (user_id, bank, account_no, account_name, updated_at),
        )

    # ---------------------------------------------------------------- meta
    async def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = await self.fetchone("SELECT value FROM meta WHERE key = ?", (key,))
        return row["value"] if row else default

    async def set_meta(self, key: str, value: str) -> None:
        await self.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
