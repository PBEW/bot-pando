"""จองพนักงานเล่นเกมนอกเวลาร้าน (ลูกค้าจองเองจากแผง /panel_request)

ขั้นตอน: ลูกค้าเลือกพนักงาน + จำนวนชั่วโมง + วันเวลา → พนักงานได้ DM กดรับ/ปฏิเสธ
→ รับแล้วลูกค้าได้ QR ใน DM → ส่งสลิป → แอดมิน/รีเซปชั่นยืนยัน (ใช้ระบบบิลเดิมทั้งหมด)

ราคาและส่วนแบ่งอยู่ที่บริการ `game_outside` (ค่าเริ่มต้น 99 บาท/ชม. หักเข้าร้าน 10 บาท/ชม.)
ตั้งค่าได้ที่ ⚙️ ตั้งค่าร้าน → 🎮 จองเล่นเกมนอกเวลา
"""
from __future__ import annotations

import datetime as dt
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


def is_staff(cfg, member) -> bool:
    if getattr(member, "bot", False):
        return False
    allowed = set(cfg.staff_role_ids)
    return bool(allowed) and any(r.id in allowed for r in getattr(member, "roles", []))


# ----------------------------------------------------------------- views
class GameBookView(discord.ui.View):
    """หน้าจองของลูกค้า (เห็นคนเดียว): เลือกพนักงาน → จำนวนชั่วโมง → กรอกวันเวลา"""

    def __init__(self, cog: "GameBookingCog", customer: discord.abc.User) -> None:
        super().__init__(timeout=600)
        self.cog = cog
        self.cfg = cog.cfg
        self.customer = customer
        self.staff: discord.Member | None = None
        self.hours = 1

        self.staff_select = discord.ui.UserSelect(placeholder="💃 พิมพ์ค้นหาพนักงานที่อยากเล่นด้วย", row=0)
        self.staff_select.callback = self._on_staff
        self.add_item(self.staff_select)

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
        notes = [f"จองล่วงหน้าได้ไม่เกิน {opt(self.cfg, 'max_days_ahead')} วัน"]
        if str(opt(self.cfg, "blocked")).strip():
            notes.append(f"ไม่รับจองช่วง {opt(self.cfg, 'blocked')} (เวลาร้านเปิด)")
        embed.set_footer(text=" · ".join(notes) + " · พนักงานมีสิทธิ์ปฏิเสธได้")
        return embed

    async def _on_staff(self, interaction: discord.Interaction) -> None:
        member = self.staff_select.values[0]
        if member.id == self.customer.id:
            await interaction.response.send_message("⚠️ เลือกตัวเองไม่ได้ค่ะ", ephemeral=True)
            return
        if not isinstance(member, discord.Member) and interaction.guild:
            member = interaction.guild.get_member(member.id) or member
        if not is_staff(self.cfg, member):
            await interaction.response.send_message(f"⚠️ {member.mention} ไม่ใช่พนักงานของร้านค่ะ", ephemeral=True)
            return
        self.staff = member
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
        view = GameBookView(self, interaction.user)
        await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True)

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
