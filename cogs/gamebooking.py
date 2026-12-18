"""จองพนักงานเล่นเกมนอกเวลาร้าน (ลูกค้าจองเองจากแผง /panel_request)

ขั้นตอน: ลูกค้าเลือกพนักงาน + จำนวนชั่วโมง + วันเวลา → พนักงานได้ DM กดรับ/ปฏิเสธ
→ รับแล้วลูกค้าได้ QR ใน DM → ส่งสลิป → แอดมิน/รีเซปชั่นยืนยัน (ใช้ระบบบิลเดิมทั้งหมด)

ราคาและส่วนแบ่งอยู่ที่บริการ `game_outside` (ค่าเริ่มต้น 99 บาท/ชม. หักเข้าร้าน 10 บาท/ชม.)
ตั้งค่าได้ที่ ⚙️ ตั้งค่าร้าน → 🎮 จองเล่นเกมนอกเวลา
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re

import discord
from discord.ext import commands

from core.embeds import COLOR_DANGER, COLOR_INFO, COLOR_MAIN, COLOR_OK, dm_embed, job_embed
from core.utils import (
    BUSY_TEXT,
    TimeParseError,
    busy,
    discord_ts,
    fmt_datetime,
    money,
    now_utc,
    parse_start_time,
    send_dm,
    to_iso,
)

log = logging.getLogger("olp.gamebooking")

GAME_KEY = "game_outside"
DEFAULT_GAME_SERVICE = {
    "key": GAME_KEY,
    "name": "เล่นเกมนอกเวลา",
    "emoji": "🎮",
    "duration_minutes": 60,
    "per_unit": True,
    "time_per_unit": True,
    "unit_label": "ชม.",
    "outside_hours": True,
    "require_room": False,
    "pricing": {"normal": 99},
    "shop_cut": 10,
    "category": "chill",
    "description": "จองพนักงานเล่นเกมด้วยนอกเวลาร้าน คิดเป็นชั่วโมง · จองเองได้ที่ปุ่ม 🎮 ในแผงบริการ",
}
DEFAULT_GAME_BOOKING = {
    "enabled": True,
    "max_hours": 4,         # จองได้สูงสุดกี่ชั่วโมงต่อครั้ง
    "max_days_ahead": 7,    # จองล่วงหน้าได้ไม่เกินกี่วัน
    "min_lead_minutes": 30,  # ต้องจองก่อนเวลาเริ่มอย่างน้อยกี่นาที (ให้พนักงานมีเวลากดรับ)
    "blocked": "",          # ช่วงเวลาที่ห้ามจอง เช่น "21:00-01:00" (ว่าง = จองได้ทุกเวลา)
}
ACTIVE = ("PENDING_STAFF", "ACCEPTED", "SLIP_PENDING", "PAID")


def opt(cfg, key: str):
    return (cfg.get("game_booking") or {}).get(key, DEFAULT_GAME_BOOKING[key])


def enabled(cfg) -> bool:
    return bool(opt(cfg, "enabled")) and cfg.service(GAME_KEY) is not None


def ensure_game_defaults(cfg) -> bool:
    """เติมบริการ game_outside + ค่าตั้งต้นการจอง ลง config ถ้ายังไม่มี — คืน True ถ้ามีการแก้"""
    changed = False
    if cfg.service(GAME_KEY) is None:
        cfg.data.setdefault("services", []).append(dict(DEFAULT_GAME_SERVICE))
        changed = True
    if not cfg.get("game_booking"):
        cfg.data["game_booking"] = dict(DEFAULT_GAME_BOOKING)
        changed = True
    if changed:
        cfg.save()
    return changed


def parse_window(text: str) -> tuple[dt.time, dt.time] | None:
    """"21:00-01:00" → (21:00, 01:00) · ว่าง = None · รูปแบบผิด = ValueError"""
    text = (text or "").strip().replace(".", ":").replace("–", "-").replace(" ", "")
    if not text:
        return None
    m = re.fullmatch(r"(\d{1,2}):?(\d{2})?-(\d{1,2}):?(\d{2})?", text)
    if not m:
        raise ValueError("ช่วงเวลาห้ามจองต้องเป็นแบบ 21:00-01:00 (เว้นว่าง = จองได้ทุกเวลา)")
    h1, m1, h2, m2 = int(m[1]), int(m[2] or 0), int(m[3]), int(m[4] or 0)
    if not (0 <= h1 <= 23 and 0 <= h2 <= 23 and 0 <= m1 <= 59 and 0 <= m2 <= 59):
        raise ValueError("ชั่วโมง 0-23 นาที 0-59")
    return dt.time(h1, m1), dt.time(h2, m2)


def overlaps_blocked(cfg, start_local: dt.datetime, end_local: dt.datetime) -> bool:
    """ช่วงที่จองไปทับช่วงห้ามจอง (รองรับข้ามเที่ยงคืน เช่น 21:00-01:00) หรือไม่"""
    try:
        window = parse_window(str(opt(cfg, "blocked")))
    except ValueError:
        return False
    if window is None or window[0] == window[1]:
        return False
    w_from, w_to = window
    day = start_local.date() - dt.timedelta(days=1)
    while day <= end_local.date():
        b_start = dt.datetime.combine(day, w_from, tzinfo=start_local.tzinfo)
        b_end = dt.datetime.combine(day, w_to, tzinfo=start_local.tzinfo)
        if b_end <= b_start:
            b_end += dt.timedelta(days=1)
        if start_local < b_end and end_local > b_start:
            return True
        day += dt.timedelta(days=1)
    return False


# ------------------------------------------------- เวลาว่างของพนักงาน
DAY_SHORT = ["จ.", "อ.", "พ.", "พฤ.", "ศ.", "ส.", "อา."]
_DAY_WORDS = {
    "จ": 0, "จันทร์": 0, "อ": 1, "อังคาร": 1, "พ": 2, "พุธ": 2, "พฤ": 3, "พฤหัส": 3, "พฤหัสบดี": 3,
    "ศ": 4, "ศุกร์": 4, "ส": 5, "เสาร์": 5, "อา": 6, "อาทิตย์": 6,
    "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
}


def _day_token(token: str) -> int:
    t = token.strip().lower().removeprefix("วัน").rstrip(".")
    if t.isdigit() and 1 <= int(t) <= 7:
        return int(t) - 1  # 1 = จันทร์ … 7 = อาทิตย์
    if t[:3] in _DAY_WORDS and t[:3].isascii():
        return _DAY_WORDS[t[:3]]
    if t in _DAY_WORDS:
        return _DAY_WORDS[t]
    raise ValueError(f"ไม่รู้จักวัน **{token.strip()}** (ใช้ จ อ พ พฤ ศ ส อา หรือ 1-7, ช่วง เช่น จ-ศ)")


def parse_days(text: str) -> list[int]:
    """"จ-ศ" / "ส,อา" / "1-5" / "ทุกวัน" → รายการวัน (0=จันทร์)"""
    text = (text or "").strip()
    if not text:
        raise ValueError("กรุณาใส่วัน เช่น จ-ศ หรือ ส,อา")
    if text in ("ทุกวัน", "all", "everyday"):
        return list(range(7))
    days: set[int] = set()
    for part in re.split(r"[,\s]+", text):
        if not part:
            continue
        if "-" in part:
            a, _, b = part.partition("-")
            start, end = _day_token(a), _day_token(b)
            d = start
            while True:
                days.add(d)
                if d == end:
                    break
                d = (d + 1) % 7
        else:
            days.add(_day_token(part))
    return sorted(days)


def parse_range(text: str) -> tuple[int, int]:
    """"13:00-18:00" / "13-18" / "22:00-02:00" → (นาทีเริ่ม, นาทีจบ) ข้ามเที่ยงคืนได้"""
    window = parse_window(text)
    if window is None:
        raise ValueError("กรุณาใส่ช่วงเวลา เช่น 13:00-18:00")
    start = window[0].hour * 60 + window[0].minute
    end = window[1].hour * 60 + window[1].minute
    if end <= start:
        end += 24 * 60
    return start, end


def parse_day(text: str, today: dt.date) -> dt.date:
    """"20/12" / "20/12/2026" / "วันนี้" / "พรุ่งนี้" → วันที่ (ไม่ใส่ปีแล้วผ่านไปแล้ว = ปีหน้า)"""
    t = (text or "").strip().replace("-", "/").replace(".", "/")
    if t in ("วันนี้", "today"):
        return today
    if t in ("พรุ่งนี้", "tomorrow"):
        return today + dt.timedelta(days=1)
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?", t)
    if not m:
        raise ValueError("วันที่ต้องเป็นแบบ 20/12 หรือ 20/12/2026 (หรือ วันนี้ / พรุ่งนี้)")
    year = int(m[3]) if m[3] else today.year
    if year < 100:
        year += 2000
    if year > 2400:  # ปี พ.ศ.
        year -= 543
    try:
        day = dt.date(year, int(m[2]), int(m[1]))
    except ValueError:
        raise ValueError("วันที่ไม่ถูกต้อง") from None
    if not m[3] and day < today:
        day = day.replace(year=year + 1)
    return day


def fmt_min(minute: int) -> str:
    minute %= 24 * 60
    return f"{minute // 60:02d}:{minute % 60:02d}"


def fmt_windows(windows: list[tuple[dt.datetime, dt.datetime]]) -> str:
    return ", ".join(f"{a:%H:%M}–{b:%H:%M}" for a, b in windows)


def _merge(intervals: list[tuple[dt.datetime, dt.datetime]]) -> list[tuple[dt.datetime, dt.datetime]]:
    out: list[tuple[dt.datetime, dt.datetime]] = []
    for a, b in sorted(intervals):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _subtract(
    windows: list[tuple[dt.datetime, dt.datetime]], cuts: list[tuple[dt.datetime, dt.datetime]]
) -> list[tuple[dt.datetime, dt.datetime]]:
    for c_start, c_end in cuts:
        next_windows = []
        for a, b in windows:
            if c_end <= a or c_start >= b:
                next_windows.append((a, b))
                continue
            if a < c_start:
                next_windows.append((a, c_start))
            if c_end < b:
                next_windows.append((c_end, b))
        windows = next_windows
    return windows


def slots_for_day(rows: list[dict], day: dt.date, tz) -> list[tuple[dt.datetime, dt.datetime]]:
    """ช่วงที่พนักงานลงว่างไว้ในวันนั้น (ประจำสัปดาห์ + เพิ่มเฉพาะวัน) — มี OFF วันนั้น = ไม่ว่างทั้งวัน"""
    iso = day.isoformat()
    if any(r["kind"] == "OFF" and r["day"] == iso for r in rows):
        return []
    midnight = dt.datetime.combine(day, dt.time(0, 0), tzinfo=tz)
    out = [
        (midnight + dt.timedelta(minutes=r["start_min"]), midnight + dt.timedelta(minutes=r["end_min"]))
        for r in rows
        if (r["kind"] == "WEEKLY" and r["weekday"] == day.weekday()) or (r["kind"] == "DATE" and r["day"] == iso)
    ]
    return _merge(out)


def blocked_intervals(cfg, start_local: dt.datetime, end_local: dt.datetime) -> list[tuple[dt.datetime, dt.datetime]]:
    """ช่วงห้ามจอง (เวลาร้านเปิด) ที่อยู่ในช่วงเวลาที่ถาม"""
    try:
        window = parse_window(str(opt(cfg, "blocked")))
    except ValueError:
        return []
    if window is None or window[0] == window[1]:
        return []
    out = []
    day = start_local.date() - dt.timedelta(days=1)
    while day <= end_local.date():
        b_start = dt.datetime.combine(day, window[0], tzinfo=start_local.tzinfo)
        b_end = dt.datetime.combine(day, window[1], tzinfo=start_local.tzinfo)
        if b_end <= b_start:
            b_end += dt.timedelta(days=1)
        out.append((b_start, b_end))
        day += dt.timedelta(days=1)
    return out


def from_iso_local(value: str, tz) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(tz)


def is_staff(cfg, member) -> bool:
    if getattr(member, "bot", False):
        return False
    allowed = set(cfg.staff_role_ids)
    return bool(allowed) and any(r.id in allowed for r in getattr(member, "roles", []))


# ----------------------------------------------------------------- views
class GameBookView(discord.ui.View):
    """หน้าจองของลูกค้า (เห็นคนเดียว): เลือกพนักงาน → จำนวนชั่วโมง → กรอกวันเวลา"""

    PAGE_SIZE = 25  # Discord ให้ตัวเลือกใน Select ได้สูงสุด 25

    def __init__(
        self, cog: "GameBookingCog", customer: discord.abc.User, staff: list[tuple[discord.Member, str]]
    ) -> None:
        super().__init__(timeout=600)
        self.cog = cog
        self.cfg = cog.cfg
        self.customer = customer
        self.staff: discord.Member | None = None
        self.staff_free = ""  # เวลาว่างที่พนักงานคนที่เลือกลงไว้ (ดูประกอบ ไม่บังคับ)
        self.hours = 1
        # เฉพาะคนที่มี Role พนักงาน: [(member, คำอธิบายเวลาว่าง)] — คนที่ลงเวลาว่างไว้อยู่บนสุด
        self.staff_list = staff
        self.page = 0
        self.pages = max(1, -(-len(staff) // self.PAGE_SIZE))

        self.staff_select = discord.ui.Select(placeholder="💃 เลือกพนักงาน", row=0, options=[discord.SelectOption(label="-")])
        self.staff_select.callback = self._on_staff
        self.add_item(self.staff_select)
        if self.pages > 1:
            self.prev_button = discord.ui.Button(label="หน้าก่อน", emoji="◀️", style=discord.ButtonStyle.secondary, row=3)
            self.next_button = discord.ui.Button(label="หน้าถัดไป", emoji="▶️", style=discord.ButtonStyle.secondary, row=3)
            self.prev_button.callback = self._prev_page
            self.next_button.callback = self._next_page
            self.add_item(self.prev_button)
            self.add_item(self.next_button)
        self._fill_staff_page()

        max_hours = max(1, min(int(opt(self.cfg, "max_hours")), 24))
        self.hours_select = discord.ui.Select(
            placeholder="⏱️ จำนวนชั่วโมง",
            row=1,
            options=[
                discord.SelectOption(label=f"{h} ชั่วโมง", value=str(h), default=h == 1,
                                     description=f"{money(self.price * h)}")
                for h in range(1, max_hours + 1)
            ],
        )
        self.hours_select.callback = self._on_hours
        self.add_item(self.hours_select)

    def _fill_staff_page(self) -> None:
        chunk = self.staff_list[self.page * self.PAGE_SIZE:(self.page + 1) * self.PAGE_SIZE]
        self.staff_select.options = [
            discord.SelectOption(
                label=m.display_name[:100],
                value=str(m.id),
                description=desc[:100],
                emoji="🟢" if desc.startswith("ว่าง") else "⚪",
                default=self.staff is not None and m.id == self.staff.id,
            )
            for m, desc in chunk
        ]
        page_note = f" (หน้า {self.page + 1}/{self.pages})" if self.pages > 1 else ""
        self.staff_select.placeholder = f"💃 เลือกพนักงานที่อยากเล่นด้วย{page_note}"
        if self.pages > 1:
            self.prev_button.disabled = self.page == 0
            self.next_button.disabled = self.page >= self.pages - 1

    async def _prev_page(self, interaction: discord.Interaction) -> None:
        self.page = max(0, self.page - 1)
        self._fill_staff_page()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def _next_page(self, interaction: discord.Interaction) -> None:
        self.page = min(self.pages - 1, self.page + 1)
        self._fill_staff_page()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @property
    def price(self) -> float:
        svc = self.cfg.service(GAME_KEY) or {}
        return float((svc.get("pricing") or {}).get("normal", 0))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.customer.id

    def embed(self) -> discord.Embed:
        lines = [
            f"👤 **พนักงาน:** {self.staff.mention if self.staff else '*ยังไม่เลือก*'}",
            f"⏱️ **เวลา:** {self.hours} ชั่วโมง",
            f"💰 **ยอด:** {money(self.price * self.hours)} ({money(self.price)}/ชม.)",
        ]
        embed = discord.Embed(
            title="🎮 จองพนักงานเล่นเกมนอกเวลา",
            description="\n".join(lines),
            color=COLOR_MAIN,
        )
        embed.add_field(
            name="ขั้นตอน",
            value=(
                "1️⃣ เลือกพนักงานและจำนวนชั่วโมง\n"
                "2️⃣ กด **📅 เลือกวันเวลา & จอง**\n"
                "3️⃣ รอพนักงานกดรับ → บอทส่ง QR ใน DM → โอนแล้วส่งสลิป"
            ),
            inline=False,
        )
        if self.staff:
            embed.add_field(
                name=f"🕒 เวลาว่างของ {self.staff.display_name}",
                value=self.staff_free or "*ยังไม่ได้ลงเวลาว่าง — จองได้ แล้วรอพนักงานกดรับ*",
                inline=False,
            )
        notes = [f"จองล่วงหน้าได้ไม่เกิน {opt(self.cfg, 'max_days_ahead')} วัน"]
        if str(opt(self.cfg, "blocked")).strip():
            notes.append(f"ไม่รับจองช่วง {opt(self.cfg, 'blocked')} (เวลาร้านเปิด)")
        embed.set_footer(text=" · ".join(notes) + " · พนักงานมีสิทธิ์ปฏิเสธได้")
        return embed

    async def _on_staff(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild or self.cog.bot.get_guild(self.cfg.guild_id)
        member = guild.get_member(int(self.staff_select.values[0])) if guild else None
        # เช็กซ้ำตอนกด: ระหว่างเปิดหน้าจองค้างไว้ อาจโดนถอด Role / ออกจากเซิร์ฟไปแล้ว
        if member is None or not is_staff(self.cfg, member):
            await interaction.response.send_message("⚠️ คนนี้ไม่ได้เป็นพนักงานของร้านแล้วค่ะ เลือกคนอื่นนะคะ", ephemeral=True)
            return
        self.staff = member
        self.staff_free = await self.cog.free_text(member.id)
        self._fill_staff_page()  # ให้ชื่อที่เลือกค้างอยู่ในช่อง
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def _on_hours(self, interaction: discord.Interaction) -> None:
        self.hours = int(self.hours_select.values[0])
        for o in self.hours_select.options:
            o.default = o.value == self.hours_select.values[0]
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="เลือกวันเวลา & จอง", emoji="📅", style=discord.ButtonStyle.success, row=2)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.staff is None:
            await interaction.response.send_message("⚠️ เลือกพนักงานก่อนค่ะ", ephemeral=True)
            return
        await interaction.response.send_modal(GameTimeModal(self))


class GameTimeModal(discord.ui.Modal, title="📅 วันเวลาที่จะเล่น"):
    when = discord.ui.TextInput(
        label="วันเวลาเริ่ม", placeholder="เช่น 14:00 หรือ 20/12 14:00", max_length=32,
    )
    game = discord.ui.TextInput(label="เกมที่อยากเล่น", placeholder="เช่น VRChat, Valorant, Minecraft", max_length=80)
    note = discord.ui.TextInput(
        label="ข้อความถึงพนักงาน (ไม่บังคับ)", style=discord.TextStyle.paragraph, required=False, max_length=300,
    )

    def __init__(self, book_view: GameBookView) -> None:
        super().__init__()
        self.book_view = book_view

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.book_view.cog.book(
            interaction, self.book_view, str(self.when.value), str(self.game.value).strip(), str(self.note.value).strip()
        )


class GameCancelButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"olp:game_cancel:(?P<job>\d+)",
):
    """ปุ่มใน DM ลูกค้า: ยกเลิกการจองที่ยังไม่ได้จ่าย (กดได้แม้บอทรีสตาร์ต)"""

    def __init__(self, job_id: int) -> None:
        self.job_id = job_id
        super().__init__(
            discord.ui.Button(
                label="ยกเลิกการจอง",
                emoji="❌",
                style=discord.ButtonStyle.danger,
                custom_id=f"olp:game_cancel:{job_id}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match[str]):
        return cls(int(match["job"]))

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        await interaction.client.get_cog("GameBookingCog").customer_cancel(interaction, self.job_id)


# ----------------------------------------------- เมนูลงเวลาว่าง (พนักงาน)
class StaffScheduleView(discord.ui.View):
    """พนักงานลงเวลาว่างรับเล่นเกม: ประจำทุกสัปดาห์ / เพิ่มเฉพาะวัน / วันไม่ว่าง / ลบ"""

    def __init__(self, cog: "GameBookingCog", staff_id: int, rows: list[dict]) -> None:
        super().__init__(timeout=600)
        self.cog = cog
        self.staff_id = staff_id
        if rows:
            self.delete_select = discord.ui.Select(
                placeholder="🗑️ เลือกรายการที่จะลบ",
                min_values=1,
                max_values=min(len(rows), 25),
                row=1,
                options=[discord.SelectOption(label=entry_label(r)[:100], value=str(r["id"])) for r in rows[:25]],
            )
            self.delete_select.callback = self._on_delete
            self.add_item(self.delete_select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.staff_id

    @discord.ui.button(label="เวลาประจำ", emoji="🔁", style=discord.ButtonStyle.primary, row=0)
    async def weekly(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(AvailabilityModal(self.cog, "WEEKLY"))

    @discord.ui.button(label="เพิ่มเฉพาะวัน", emoji="📅", style=discord.ButtonStyle.success, row=0)
    async def date(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(AvailabilityModal(self.cog, "DATE"))

    @discord.ui.button(label="วันไม่ว่าง", emoji="🚫", style=discord.ButtonStyle.danger, row=0)
    async def off(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(AvailabilityModal(self.cog, "OFF"))

    async def _on_delete(self, interaction: discord.Interaction) -> None:
        ids = [int(v) for v in self.delete_select.values]
        holders = ", ".join("?" for _ in ids)
        await self.cog.db.execute(
            f"DELETE FROM game_availability WHERE user_id = ? AND id IN ({holders})", (self.staff_id, *ids)
        )
        await self.cog.show_staff_schedule(interaction, edit=True)


def entry_label(r: dict) -> str:
    if r["kind"] == "WEEKLY":
        return f"🔁 ทุก{DAY_SHORT[r['weekday']]} {fmt_min(r['start_min'])}–{fmt_min(r['end_min'])}"
    day = dt.date.fromisoformat(r["day"])
    head = f"{DAY_SHORT[day.weekday()]} {day:%d/%m}"
    if r["kind"] == "OFF":
        return f"🚫 {head} ไม่ว่างทั้งวัน"
    return f"📅 {head} {fmt_min(r['start_min'])}–{fmt_min(r['end_min'])}"


class AvailabilityModal(discord.ui.Modal):
    def __init__(self, cog: "GameBookingCog", kind: str) -> None:
        titles = {"WEEKLY": "🔁 เวลาว่างประจำทุกสัปดาห์", "DATE": "📅 เพิ่มเวลาว่างเฉพาะวัน", "OFF": "🚫 วันที่ไม่ว่าง"}
        super().__init__(title=titles[kind])
        self.cog = cog
        self.kind = kind
        if kind == "WEEKLY":
            self.when = discord.ui.TextInput(label="วัน (เช่น จ-ศ · ส,อา · ทุกวัน)", max_length=40)
        else:
            self.when = discord.ui.TextInput(label="วันที่ (เช่น 20/12 · พรุ่งนี้)", max_length=12)
        self.add_item(self.when)
        if kind != "OFF":
            self.range = discord.ui.TextInput(label="ช่วงเวลา (เช่น 13:00-18:00 · 22:00-02:00)", max_length=11)
            self.add_item(self.range)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        cog = self.cog
        today = dt.datetime.now(cog.cfg.tz).date()
        now_iso = to_iso(now_utc())
        uid = interaction.user.id
        try:
            if self.kind == "WEEKLY":
                days = parse_days(self.when.value)
                start, end = parse_range(self.range.value)
                for wd in days:
                    await cog.db.execute(
                        "INSERT INTO game_availability (user_id, kind, weekday, start_min, end_min, created_at) "
                        "VALUES (?, 'WEEKLY', ?, ?, ?, ?)",
                        (uid, wd, start, end, now_iso),
                    )
            else:
                day = parse_day(self.when.value, today)
                if day > today + dt.timedelta(days=60):
                    raise ValueError("ลงล่วงหน้าได้ไม่เกิน 60 วัน")
                start, end = parse_range(self.range.value) if self.kind == "DATE" else (None, None)
                if self.kind == "OFF":
                    # วันนั้นไม่ว่างแล้ว — ล้างเวลาเฉพาะวันที่เคยลงไว้ของวันนั้นด้วย
                    await cog.db.execute(
                        "DELETE FROM game_availability WHERE user_id = ? AND kind IN ('DATE', 'OFF') AND day = ?",
                        (uid, day.isoformat()),
                    )
                await cog.db.execute(
                    "INSERT INTO game_availability (user_id, kind, day, start_min, end_min, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (uid, self.kind, day.isoformat(), start, end, now_iso),
                )
        except ValueError as exc:
            await interaction.response.send_message(f"⚠️ {exc}", ephemeral=True)
            return
        await cog.show_staff_schedule(interaction, edit=True)


def cancel_view(job_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(GameCancelButton(job_id))
    return view


# ------------------------------------------------------------------- cog
class GameBookingCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.cfg = bot.cfg
        self.db = bot.db

    async def cog_load(self) -> None:
        if ensure_game_defaults(self.cfg):
            log.info("เพิ่มบริการ 🎮 เล่นเกมนอกเวลา (99 บาท/ชม. หักเข้าร้าน 10) ลง config แล้ว")

    # ------------------------------------------------------------ เปิดหน้าจอง
    async def open_booking(self, interaction: discord.Interaction) -> None:
        if not enabled(self.cfg):
            await interaction.response.send_message("ตอนนี้ร้านปิดรับจองเล่นเกมนอกเวลาชั่วคราวค่ะ", ephemeral=True)
            return
        pending = await self._pending_booking(interaction.user.id)
        if pending is not None:
            await interaction.response.send_message(
                f"คุณมีการจองเล่นเกมที่ยังไม่เสร็จอยู่ (บิล `#{pending['id']}`) "
                "รอพนักงานกดรับ/ชำระเงินให้เรียบร้อยก่อน หรือกด ❌ ยกเลิกการจอง ใน DM ค่ะ",
                ephemeral=True,
            )
            return
        guild = interaction.guild or self.bot.get_guild(self.cfg.guild_id)
        staff = await self.bookable_staff(guild, exclude_id=interaction.user.id)
        if not staff:
            await interaction.response.send_message(
                "ตอนนี้ยังไม่มีพนักงานให้จองค่ะ สอบถามแอดมินผ่าน 💬 สอบถามเจ้าหน้าที่ได้เลย", ephemeral=True
            )
            return
        view = GameBookView(self, interaction.user, staff)
        await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True)

    async def bookable_staff(self, guild: discord.Guild | None, *, exclude_id: int = 0) -> list[tuple[discord.Member, str]]:
        """พนักงานที่มี Role พนักงาน (roles.staff) เท่านั้น — คนทั่วไป/บอทไม่ขึ้น
        เรียง: คนที่ลงเวลาว่างไว้ก่อน (ว่างเร็วสุดขึ้นบน) → ที่เหลือตามชื่อ"""
        if guild is None:
            return []
        members: dict[int, discord.Member] = {}
        for rid in self.cfg.staff_role_ids:
            role = guild.get_role(rid)
            for m in role.members if role else []:
                if m.id != exclude_id and is_staff(self.cfg, m):
                    members[m.id] = m
        if not members:
            return []
        days = max(1, min(int(opt(self.cfg, "max_days_ahead")) or 7, 7))
        free = await self.free_windows(list(members), days)
        today = dt.datetime.now(self.cfg.tz).date()
        with_free: list[tuple[dt.datetime, discord.Member, str]] = []
        others: list[tuple[discord.Member, str]] = []
        for sid, m in members.items():
            per_day = free.get(sid)
            if per_day:
                day = min(per_day)
                start, end = per_day[day][0]
                when = "วันนี้" if day == today else "พรุ่งนี้" if day == today + dt.timedelta(days=1) else f"{DAY_SHORT[day.weekday()]} {day:%d/%m}"
                with_free.append((start, m, f"ว่าง{when} {start:%H:%M}–{end:%H:%M}"))
            else:
                others.append((m, "ยังไม่ลงเวลาว่าง · จองได้ รอพนักงานกดรับ"))
        with_free.sort(key=lambda x: (x[0], x[1].display_name.casefold()))
        others.sort(key=lambda x: x[0].display_name.casefold())
        return [(m, desc) for _, m, desc in with_free] + others

    async def _pending_booking(self, customer_id: int) -> dict | None:
        """การจองเล่นเกมที่ยังไม่จ่าย (1 คนจองค้างได้ทีละ 1 รายการ กันกดจองรัวๆ)"""
        for job in await self.db.jobs_by_status(["PENDING_STAFF", "ACCEPTED", "SLIP_PENDING"]):
            if job["customer_id"] == customer_id and GAME_KEY in job["services"]:
                return job
        return None

    async def _staff_busy(self, staff_id: int, start: dt.datetime, end: dt.datetime) -> dict | None:
        """บิลอื่นของพนักงานคนนี้ที่เวลาทับกัน"""
        holders = ", ".join("?" for _ in ACTIVE)
        rows = await self.db.fetchall(
            f"SELECT id FROM jobs WHERE status IN ({holders}) AND start_time < ? AND end_time > ? "
            "AND (staff_id = ? OR EXISTS (SELECT 1 FROM json_each(COALESCE(co_staff, '[]')) WHERE value = ?))",
            (*ACTIVE, to_iso(end), to_iso(start), staff_id, staff_id),
        )
        return rows[0] if rows else None

    # ------------------------------------------------------- เวลาว่างพนักงาน
    async def _availability_rows(self, user_id: int | None = None) -> list[dict]:
        today = dt.datetime.now(self.cfg.tz).date().isoformat()
        # วันที่ผ่านไปแล้วไม่ต้องเก็บ (ตารางไม่โตเรื่อยๆ)
        await self.db.execute("DELETE FROM game_availability WHERE kind IN ('DATE', 'OFF') AND day < ?", (today,))
        if user_id is None:
            return await self.db.fetchall("SELECT * FROM game_availability ORDER BY kind, weekday, day, start_min")
        return await self.db.fetchall(
            "SELECT * FROM game_availability WHERE user_id = ? ORDER BY kind DESC, weekday, day, start_min", (user_id,)
        )

    async def free_windows(
        self, staff_ids: list[int] | None = None, days: int = 7
    ) -> dict[int, dict[dt.date, list[tuple[dt.datetime, dt.datetime]]]]:
        """{staff_id: {วัน: [ช่วงว่าง]}} = เวลาที่ลงว่าง − งานที่มีอยู่แล้ว − ช่วงห้ามจอง − เวลาที่ผ่านไปแล้ว"""
        tz = self.cfg.tz
        now_local = dt.datetime.now(tz)
        today = now_local.date()
        # ปัดเวลาปัจจุบันขึ้นเป็นทุก 15 นาที (แสดง 11:45 แทน 11:43)
        now_local = (now_local + dt.timedelta(minutes=14)).replace(second=0, microsecond=0)
        now_local -= dt.timedelta(minutes=now_local.minute % 15)
        rows = await self._availability_rows()
        if staff_ids is not None:
            rows = [r for r in rows if r["user_id"] in staff_ids]
        by_staff: dict[int, list[dict]] = {}
        for r in rows:
            by_staff.setdefault(r["user_id"], []).append(r)
        if not by_staff:
            return {}
        range_start = dt.datetime.combine(today, dt.time(0, 0), tzinfo=tz)
        range_end = range_start + dt.timedelta(days=days + 1)
        holders = ", ".join("?" for _ in ACTIVE)
        jobs = await self.db.fetchall(
            f"SELECT staff_id, co_staff, start_time, end_time FROM jobs WHERE status IN ({holders}) "
            "AND start_time < ? AND end_time > ?",
            (*ACTIVE, to_iso(range_end), to_iso(range_start)),
        )
        blocked = blocked_intervals(self.cfg, range_start, range_end)
        result: dict[int, dict[dt.date, list]] = {}
        for sid, staff_rows in by_staff.items():
            busy_list = [
                (from_iso_local(j["start_time"], tz), from_iso_local(j["end_time"], tz))
                for j in jobs
                if j["staff_id"] == sid or sid in json.loads(j["co_staff"] or "[]")
            ]
            per_day = {}
            for offset in range(days):
                day = today + dt.timedelta(days=offset)
                windows = _subtract(slots_for_day(staff_rows, day, tz), busy_list + blocked)
                windows = [(max(a, now_local), b) for a, b in windows if b > now_local]
                windows = [(a, b) for a, b in windows if b - a >= dt.timedelta(minutes=30)]
                if windows:
                    per_day[day] = windows
            if per_day:
                result[sid] = per_day
        return result

    async def free_text(self, staff_id: int, days: int = 7) -> str:
        per_day = (await self.free_windows([staff_id], days)).get(staff_id, {})
        lines = [f"**{DAY_SHORT[d.weekday()]} {d:%d/%m}** · {fmt_windows(w)}" for d, w in sorted(per_day.items())]
        return "\n".join(lines)[:1000]

    async def show_availability(self, interaction: discord.Interaction) -> None:
        """ลูกค้าดูว่าพนักงานคนไหนว่างรับเล่นเกมตอนไหน (7 วันข้างหน้า) — ดูประกอบ ไม่บังคับเวลาจอง"""
        if not enabled(self.cfg):
            await interaction.response.send_message("ตอนนี้ร้านปิดรับจองเล่นเกมนอกเวลาชั่วคราวค่ะ", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        days = max(1, min(int(opt(self.cfg, "max_days_ahead")) or 7, 7))
        free = await self.free_windows(None, days)
        guild = interaction.guild or self.bot.get_guild(self.cfg.guild_id)
        embed = discord.Embed(
            title="📅 ใครว่างรับเล่นเกมนอกเวลา",
            description="เวลาที่พนักงานลงว่างไว้ (หักเวลาที่ติดงานแล้ว) · กด 🎮 **จองเล่นเกมนอกเวลา** เพื่อจอง",
            color=COLOR_MAIN,
        )
        today = dt.datetime.now(self.cfg.tz).date()
        for offset in range(days):
            day = today + dt.timedelta(days=offset)
            lines = []
            for sid, per_day in free.items():
                if day in per_day:
                    member = guild.get_member(sid) if guild else None
                    if member is None or not is_staff(self.cfg, member):
                        continue  # ออกจากเซิร์ฟเวอร์ / ไม่ใช่พนักงานแล้ว ไม่ต้องแสดง
                    lines.append(f"💃 {member.mention} · {fmt_windows(per_day[day])}")
            if lines:
                name = ("วันนี้ · " if offset == 0 else "พรุ่งนี้ · " if offset == 1 else "") + f"{DAY_SHORT[day.weekday()]} {day:%d/%m}"
                value = "\n".join(lines)
                embed.add_field(name=f"📅 {name}", value=value if len(value) <= 1024 else value[:1000] + "\n…", inline=False)
        if not embed.fields:
            embed.add_field(
                name="ยังไม่มีพนักงานลงเวลาว่าง",
                value="ลองจองได้เลย พนักงานจะได้ DM ให้กดรับ หรือสอบถามแอดมินผ่าน 💬 สอบถามเจ้าหน้าที่ค่ะ",
                inline=False,
            )
        embed.set_footer(text="เวลาว่างเป็นข้อมูลประกอบ · พนักงานกดรับ/ปฏิเสธได้เสมอ")
        await interaction.followup.send(embed=embed, ephemeral=True)

    async def open_staff_schedule(self, interaction: discord.Interaction) -> None:
        member = interaction.user
        if not isinstance(member, discord.Member) and interaction.guild:
            member = interaction.guild.get_member(member.id) or member
        if not is_staff(self.cfg, member):
            await interaction.response.send_message("เฉพาะพนักงานเท่านั้นค่ะ", ephemeral=True)
            return
        await self.show_staff_schedule(interaction)

    async def show_staff_schedule(self, interaction: discord.Interaction, *, edit: bool = False) -> None:
        uid = interaction.user.id
        rows = await self._availability_rows(uid)
        weekly = [entry_label(r) for r in rows if r["kind"] == "WEEKLY"]
        dated = [entry_label(r) for r in rows if r["kind"] != "WEEKLY"]
        embed = discord.Embed(
            title="🎮 เวลาว่างรับเล่นเกมนอกเวลาของฉัน",
            description="ลูกค้าเห็นเวลานี้ในปุ่ม 📅 **ใครว่างเล่นเกม** · ลูกค้าจองนอกเวลานี้ได้ แต่คุณกดปฏิเสธได้เสมอ",
            color=COLOR_MAIN,
        )
        embed.add_field(name="🔁 ประจำทุกสัปดาห์", value="\n".join(weekly)[:1024] or "*ยังไม่มี*", inline=False)
        embed.add_field(name="📅 เฉพาะวัน / 🚫 วันไม่ว่าง", value="\n".join(dated)[:1024] or "*ยังไม่มี*", inline=False)
        preview = await self.free_text(uid)
        embed.add_field(name="👀 ลูกค้าจะเห็น (7 วันข้างหน้า)", value=preview or "*ยังไม่มีเวลาว่าง*", inline=False)
        embed.set_footer(text="🚫 วันไม่ว่าง = ปิดทั้งวัน (ทับเวลาประจำ) · ลบรายการได้ที่เมนูด้านล่าง")
        view = StaffScheduleView(self, uid, rows)
        if edit:
            await interaction.response.edit_message(embed=embed, view=view)
        else:
            await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    # ------------------------------------------------------------------ จอง
    async def book(
        self, interaction: discord.Interaction, view: GameBookView, raw_time: str, game: str, note: str
    ) -> None:
        with busy(f"game:{interaction.user.id}") as ok:
            if not ok:
                await interaction.response.send_message(BUSY_TEXT, ephemeral=True)
                return
            await self._book(interaction, view, raw_time, game, note)

    async def _book(
        self, interaction: discord.Interaction, view: GameBookView, raw_time: str, game: str, note: str
    ) -> None:
        cfg = self.cfg
        if not enabled(cfg):
            await interaction.response.send_message("ตอนนี้ร้านปิดรับจองเล่นเกมนอกเวลาชั่วคราวค่ะ", ephemeral=True)
            return
        try:
            start = parse_start_time(raw_time, cfg.tz)
        except TimeParseError as exc:
            await interaction.response.send_message(f"⚠️ {exc}", ephemeral=True)
            return
        now = now_utc()
        if start <= now and "/" not in raw_time and "-" not in raw_time:
            # ใส่แค่เวลา (เช่น 14:00) ที่เลยมาแล้ววันนี้ = พรุ่งนี้ (การจองเกมเป็นเวลาข้างหน้าเสมอ)
            start += dt.timedelta(days=1)
        lead = dt.timedelta(minutes=int(opt(cfg, "min_lead_minutes")))
        ahead = dt.timedelta(days=int(opt(cfg, "max_days_ahead")))
        end = start + dt.timedelta(hours=view.hours)
        start_local, end_local = start.astimezone(cfg.tz), end.astimezone(cfg.tz)
        problem = None
        if start < now + lead:
            problem = f"ต้องจองล่วงหน้าอย่างน้อย {int(lead.total_seconds() // 60)} นาที (ให้พนักงานมีเวลากดรับ)"
        elif start > now + ahead:
            problem = f"จองล่วงหน้าได้ไม่เกิน {ahead.days} วันค่ะ"
        elif overlaps_blocked(cfg, start_local, end_local):
            problem = f"ช่วง {opt(cfg, 'blocked')} เป็นเวลาร้านเปิด ไม่รับจองเล่นเกมค่ะ เลือกเวลาอื่นนะคะ"
        elif await self._staff_busy(view.staff.id, start, end):
            problem = f"{view.staff.mention} มีงานช่วงเวลานี้แล้ว ลองเลือกเวลาอื่นหรือพนักงานคนอื่นนะคะ"
        elif await self._pending_booking(interaction.user.id):
            problem = "คุณมีการจองเล่นเกมที่ยังไม่เสร็จอยู่แล้วค่ะ"
        if problem:
            await interaction.response.send_message(f"⚠️ {problem}", ephemeral=True)
            return

        view.stop()
        await interaction.response.defer(ephemeral=True)
        reception = self.bot.get_cog("ReceptionCog")
        guild = interaction.guild or self.bot.get_guild(cfg.guild_id)
        text = f"🎮 {game}" + (f" · {note}" if note else "")
        job_id = await reception.create_job(
            guild=guild,
            opener=interaction.user,
            customer_id=interaction.user.id,
            staff_ids=[view.staff.id],
            service_keys=[GAME_KEY] * view.hours,
            room_key=None,
            note=text,
            start=start,
        )
        job = await self.db.get_job(job_id)

        await interaction.followup.send(
            embed=discord.Embed(
                title="✅ ส่งคำขอจองแล้ว",
                description=(
                    f"🧾 บิล `#{job_id}` · {view.staff.mention} · {view.hours} ชม.\n"
                    f"📅 {fmt_datetime(start_local, cfg.tz)} – {end_local:%H:%M}\n"
                    f"💰 **{money(job['total_price'])}**\n\n"
                    "รอพนักงานกดรับ แล้วบอทจะส่ง **QR ชำระเงินใน DM** ค่ะ"
                ),
                color=COLOR_OK,
            ),
            ephemeral=True,
        )
        await send_dm(
            self.bot,
            interaction.user.id,
            embed=dm_embed(
                "🎮 ส่งคำขอจองเล่นเกมแล้ว",
                [
                    ("🧾", "บิล", f"`#{job_id}`"),
                    ("💃", "พนักงาน", view.staff.mention),
                    ("📅", "เวลา", f"{discord_ts(start, 'F')} ({view.hours} ชม.)"),
                    ("🎮", "เกม", game),
                    ("💰", "ยอด", f"**{money(job['total_price'])}**"),
                ],
                note="รอพนักงานกดรับ แล้วบอทจะส่ง QR ใน DM นี้ · เปลี่ยนใจกด ❌ ยกเลิกได้จนกว่าจะชำระเงิน",
                color=COLOR_INFO,
            ),
            view=cancel_view(job_id),
        )
        payments = self.bot.get_cog("PaymentsCog")
        await payments.notify_admin_text(
            f"🎮 <@{interaction.user.id}> จองเล่นเกมนอกเวลากับ <@{view.staff.id}> บิล `#{job_id}` · "
            f"{discord_ts(start, 'F')} · {view.hours} ชม. · {money(job['total_price'])} · {game}"
        )

    # ------------------------------------------------------- ลูกค้ายกเลิก
    async def customer_cancel(self, interaction: discord.Interaction, job_id: int) -> None:
        job = await self.db.get_job(job_id)
        if job is None or job["customer_id"] != interaction.user.id:
            await interaction.response.send_message("ไม่พบการจองนี้ค่ะ", ephemeral=True)
            return
        if job["status"] not in ("PENDING_STAFF", "ACCEPTED"):
            text = (
                "การจองนี้ชำระเงิน/ส่งสลิปแล้ว ยกเลิกเองไม่ได้ กรุณาติดต่อเจ้าหน้าที่ค่ะ"
                if job["status"] in ("SLIP_PENDING", "PAID", "COMPLETED") else "การจองนี้ถูกยกเลิกไปแล้วค่ะ"
            )
            await interaction.response.send_message(text, ephemeral=True)
            return
        payments = self.bot.get_cog("PaymentsCog")
        if not await payments.cancel_core(job, ["PENDING_STAFF", "ACCEPTED"]):
            await interaction.response.send_message("การจองนี้ถูกดำเนินการไปแล้วค่ะ", ephemeral=True)
            return
        await interaction.response.edit_message(
            embed=job_embed(self.cfg, await self.db.get_job(job_id), title="❌ ยกเลิกการจองแล้ว", color=COLOR_DANGER),
            view=None,
        )
        for sid in [job["staff_id"], *job.get("co_staff", [])]:
            await send_dm(
                self.bot, sid,
                embed=dm_embed("❌ ลูกค้ายกเลิกการจองเล่นเกม", [("🧾", "บิล", f"`#{job_id}`")], color=COLOR_DANGER),
            )
        await payments.notify_admin_text(f"❌ <@{job['customer_id']}> ยกเลิกการจองเล่นเกม บิล `#{job_id}`")


async def setup(bot: commands.Bot) -> None:
    bot.add_dynamic_items(GameCancelButton)
    await bot.add_cog(GameBookingCog(bot))
