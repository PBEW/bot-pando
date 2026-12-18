"""Request Panel สำหรับลูกค้า: สอบถามเจ้าหน้าที่ / ดูเมนู & ราคา / พนักงานวันนี้ / โดเนท / Top Donate (+VIP ถ้าเปิดใช้)"""
from __future__ import annotations

import datetime as dt

import discord
from discord import app_commands
from discord.ext import commands

from core.coins import enabled as coin_enabled, label as coin_label, opt as coin_opt
from core.embeds import COLOR_MAIN, menu_item, panel_embed
from core.utils import is_admin, purge_old_panels
from core.vip_logic import perks_lines
from cogs.gamebooking import GAME_KEY, enabled as game_enabled


COMFORT_NOTE = (
    "ทุกการเข้าห้องบริการขึ้นอยู่กับ**ความสบายใจของพนักงานเป็นหลัก** "
    "พนักงานมีสิทธิ์ปฏิเสธหรือขอหยุดได้ทุกเมื่อ ขอบคุณที่เคารพกันนะคะ"
)


def menu_embed(cfg) -> discord.Embed:
    """เมนูบริการ + ราคา สร้างจาก config.json (แก้ราคาใน config แล้วเมนูเปลี่ยนตาม)"""
    embed = discord.Embed(
        title=f"📜 เมนูบริการ · {cfg.shop_name}",
        description="ราคาต่อรอบ · แจ้งแอดมินผ่าน 💬 **สอบถามเจ้าหน้าที่** เพื่อจองได้เลยค่ะ",
        color=COLOR_MAIN,
    )

    extends = {s["key"]: s for s in cfg.services if s.get("extend_only")}
    for svc in cfg.bookable_services():
        price = svc.get("pricing", {}).get("normal", 0)
        if svc.get("vip_only"):
            head = f"ฟรีสำหรับสมาชิก VIP · {svc.get('duration_minutes', 10)} นาที"
        elif svc.get("per_unit"):
            head = f"{price:,.0f} บาท / {svc.get('unit_label', 'หน่วย')}"
        elif svc.get("addon_for"):
            head = f"+{price:,.0f} บาท ต่อรอบ (บริการเสริม)"
        else:
            head = f"{price:,.0f} บาท / {svc.get('duration_minutes', 60)} นาที"

        lines = [f"💰 **{head}**"]
        if svc.get("description"):
            lines.append(f"┗ {svc['description']}")
        if svc.get("multi_staff"):
            inc = int(svc.get("included_staff", 1))
            lines.append(
                "👥 "
                + (f"รวมพนักงาน {inc} คน · " if inc > 1 else "")
                + f"พนักงานเพิ่มคนละ {svc.get('extra_staff_price', 0):,.0f} บาท (สูงสุด {svc.get('max_staff', 10)} คน)"
            )
        if int(svc.get("max_customers", 1)) > 1:
            price = float(svc.get("extra_customer_price", 0))
            lines.append(
                f"👫 มากับเพื่อนได้ถึง {svc['max_customers']} คน · "
                + (f"เพิ่มคนละ {price:,.0f} บาท" if price else "ไม่คิดเพิ่ม")
                + (" (ขึ้นอยู่กับพนักงานยินยอม)" if svc.get("group_consent") else "")
            )
        ext = next((e for k, e in extends.items() if k.startswith(svc["key"])), None)
        if ext:
            lines.append(
                f"⏱️ {ext['name']}: {ext['pricing'].get('normal', 0):,.0f} บาท / {ext.get('duration_minutes', 0)} นาที"
            )
        if svc.get("addon_for"):
            bonus = [
                f"{cfg.service_name(k)} +{m} นาที" if m else f"{cfg.service_name(k)} (ไม่บวกเวลา)"
                for k, m in svc["addon_for"].items()
                if not (cfg.service(k) or {}).get("extend_only")
            ]
            if bonus:
                lines.append("🔗 ใช้คู่กับ: " + " · ".join(bonus))
        embed.add_field(name=f"{svc.get('emoji', '')} {svc['name']}", value="\n".join(lines)[:1024], inline=False)

    if cfg.top_donate_enabled:
        embed.add_field(
            name="🏆 Top Donate Service",
            value=(
                f"สิ้นเดือน ผู้ที่มียอดรวมสูงสุด (ขั้นต่ำ {cfg.top_donate_min:,.0f} บาท) "
                "พาพนักงานที่คุณโดเนทให้มากที่สุดไปเดทนอกร้านได้ ขอให้ถามความเห็นของพนักงานก่อนนะคะ"
            ),
            inline=False,
        )
    embed.add_field(name="💜 สำคัญ", value=COMFORT_NOTE, inline=False)
    embed.set_footer(text="เปิดบิล/ชำระเงินผ่านแอดมิน · บริการ 18+ ต้องตกลงกับพนักงานก่อนทุกครั้ง")
    return embed


async def _game_cog(interaction: discord.Interaction):
    """GameBookingCog หรือ None (ตอบลูกค้าให้แล้ว) — กันปุ่มค้างจน Discord ขึ้น "didn't respond" ถ้าบอทไม่ได้โหลดระบบเกม"""
    cog = interaction.client.get_cog("GameBookingCog")
    if cog is None:
        await interaction.response.send_message("ตอนนี้ร้านปิดรับจองเล่นเกมนอกเวลาชั่วคราวค่ะ", ephemeral=True)
    return cog


class RequestPanel(discord.ui.View):
    """แผงลูกค้า 5 แถว: บริการ / สนับสนุน / เล่นเกม / เหรียญ / VIP — แถวที่ปิดใช้งานจะหายไปทั้งแถว"""

    def __init__(self, vip_enabled: bool = False, coins_enabled: bool = True, game_enabled: bool = True) -> None:
        super().__init__(timeout=None)
        if not game_enabled:
            self.remove_item(self.game)
            self.remove_item(self.game_free)
        if not coins_enabled:
            for item in (self.coins_mine, self.coins_redeem, self.coins_top):
                self.remove_item(item)
        if not vip_enabled:
            self.remove_item(self.vip)
            self.remove_item(self.vip_check)

    @discord.ui.button(
        label="สอบถามเจ้าหน้าที่",
        emoji="💬",
        style=discord.ButtonStyle.primary,
        custom_id="olp:request:ticket",
        row=0,
    )
    async def ticket(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cog = interaction.client.get_cog("TicketsCog")
        await cog.open_ticket(interaction)

    @discord.ui.button(
        label="เมนู & ราคา",
        emoji="📜",
        style=discord.ButtonStyle.secondary,
        custom_id="olp:request:menu",
        row=0,
    )
    async def menu(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_message(embed=menu_embed(interaction.client.cfg), ephemeral=True)

    @discord.ui.button(
        label="พนักงานวันนี้",
        emoji="👥",
        style=discord.ButtonStyle.secondary,
        custom_id="olp:request:staff_today",
        row=0,
    )
    async def staff_today(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        # private=False: ลูกค้าเห็นแค่ใครเข้างานและรับงานอะไร ไม่เห็นรายชื่อคนที่พนักงานไม่รับ
        embed = await interaction.client.get_cog("AttendanceCog").today_embed(private=False)
        embed.add_field(name="💜 สำคัญ", value=COMFORT_NOTE, inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(
        label="โดเนท",
        emoji="💜",
        style=discord.ButtonStyle.success,
        custom_id="olp:request:donate",
        row=1,
    )
    async def donate(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.client.get_cog("DonateCog").open_donate(interaction)

    @discord.ui.button(
        label="Top Donate",
        emoji="🏆",
        style=discord.ButtonStyle.secondary,
        custom_id="olp:request:top_donate",
        row=1,
    )
    async def top_donate(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        scheduler = interaction.client.get_cog("SchedulerCog")
        now_local = dt.datetime.now(interaction.client.cfg.tz)
        await interaction.response.defer(ephemeral=True, thinking=True)
        embed = await scheduler.donate_embed(now_local.year, now_local.month, final=False)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @discord.ui.button(
        label="จองเล่นเกมนอกเวลา",
        emoji="🎮",
        style=discord.ButtonStyle.primary,
        custom_id="olp:request:game",
        row=2,
    )
    async def game(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cog = await _game_cog(interaction)
        if cog is not None:
            await cog.open_booking(interaction)

    @discord.ui.button(
        label="ใครว่างเล่นเกม",
        emoji="📅",
        style=discord.ButtonStyle.secondary,
        custom_id="olp:request:game_free",
        row=2,
    )
    async def game_free(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cog = await _game_cog(interaction)
        if cog is not None:
            await cog.show_availability(interaction)

    @discord.ui.button(label="เหรียญของฉัน", emoji="🪙", style=discord.ButtonStyle.primary, custom_id="olp:request:coins", row=3)
    async def coins_mine(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.client.get_cog("CoinsCog").my_coins(interaction)

    @discord.ui.button(label="แลกรางวัล", emoji="🎁", style=discord.ButtonStyle.success, custom_id="olp:request:redeem", row=3)
    async def coins_redeem(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.client.get_cog("CoinsCog").open_redeem(interaction)

    @discord.ui.button(label="อันดับนักสะสม", emoji="🏅", style=discord.ButtonStyle.secondary, custom_id="olp:request:coins_top", row=3)
    async def coins_top(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.client.get_cog("CoinsCog").show_leaderboard(interaction)

    @discord.ui.button(
        label="สมัคร VIP / ต่ออายุ",
        emoji="💎",
        style=discord.ButtonStyle.success,
        custom_id="olp:request:vip",
        row=4,
    )
    async def vip(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cog = interaction.client.get_cog("VipCog")
        await cog.open_vip_shop(interaction)

    @discord.ui.button(
        label="ตรวจสอบสิทธิ์ VIP",
        emoji="🔍",
        style=discord.ButtonStyle.secondary,
        custom_id="olp:request:vip_check",
        row=4,
    )
    async def vip_check(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cog = interaction.client.get_cog("VipCog")
        await cog.check_vip(interaction)


def _section(info: str, items: list[tuple[str, str]]) -> str:
    """หมวดที่มีข้อมูลสั้นๆ นำหน้า แล้วตามด้วยปุ่มแบบเดียวกับหมวดอื่น"""
    body = "\n".join(menu_item(t, d) for t, d in items)
    return f"{info}\n{body}" if info else body


def request_panel_embed(cfg, guild: discord.Guild | None = None) -> discord.Embed:
    """หน้าตาแผงลูกค้า — 1 หมวดต่อ 1 แถวปุ่ม เรียงตรงกัน ทุกปุ่มเขียนแบบเดียวกัน (ชื่อปุ่มตัวหนา ┗ คำอธิบาย)"""
    sections: list = [
        ("🛎️ บริการลูกค้า", [
            ("💬 สอบถามเจ้าหน้าที่", "คุยกับแอดมินตัวต่อตัว · จองพนักงาน / สั่งบริการ"),
            ("📜 เมนู & ราคา", "ดูบริการและราคาทั้งหมดของร้าน"),
            ("👥 พนักงานวันนี้", "ใครเข้างาน และรับงานแบบไหนบ้าง"),
        ]),
        ("💜 สนับสนุนพนักงาน", [
            ("💜 โดเนท", "ให้ร้าน · ทุกคน · หรือพนักงานที่เข้างานอยู่ (ซื้อ Drink Friend ได้)"),
            ("🏆 Top Donate", "อันดับยอดโดเนทของเดือนนี้"),
        ]),
    ]
    if game_enabled(cfg):
        svc = cfg.service(GAME_KEY) or {}
        price = float((svc.get("pricing") or {}).get("normal", 0))
        sections.append((f"🎮 เล่นเกมนอกเวลาร้าน · {price:,.0f} บาท/ชม.", [
            ("🎮 จองเล่นเกมนอกเวลา", "เลือกพนักงาน · ชั่วโมง · วันเวลา → พนักงานกดรับ → จ่ายผ่าน QR ใน DM"),
            ("📅 ใครว่างเล่นเกม", "เวลาว่างของพนักงาน 7 วันข้างหน้า"),
        ]))
    if coin_enabled(cfg):
        sections.append((f"{coin_label(cfg)} · 1 เหรียญทุก {coin_opt(cfg, 'baht_per_coin')} บาท", [
            ("🪙 เหรียญของฉัน", "เหรียญคงเหลือ · รางวัลถัดไปที่ใกล้แลกได้"),
            ("🎁 แลกรางวัล", "การ์ดแกล้ง 🃏 · ส่วนลด 💸 · สั่ง CEO 👑 · Host Night 🏰"),
            ("🏅 อันดับนักสะสม", "ใครสะสมเหรียญมากที่สุด"),
        ]))
    if cfg.vip_enabled:
        pkgs = cfg.vip_packages
        name = "💎 Pandora VIP" + (
            " · " + " · ".join(f"{p.get('months', 1)} เดือน {float(p['price']):,.0f} บาท" for p in pkgs) if pkgs else ""
        )
        perks = "\n".join(f"✦ {p}" for p in perks_lines(cfg, compact=True))
        sections.append((name, _section(perks, [
            ("💎 สมัคร VIP / ต่ออายุ", "สมัครเองได้ ชำระผ่าน QR ใน DM"),
            ("🔍 ตรวจสอบสิทธิ์ VIP", "วันหมดอายุ & Free Date วันนี้"),
        ])))
    sections.append(("💜 สำคัญ", COMFORT_NOTE))
    return panel_embed(
        f"✨ {cfg.shop_name}",
        "ยินดีต้อนรับค่ะ 💜\nกดปุ่มด้านล่างได้เลย บอทจะตอบกลับทาง **DM** ของคุณ",
        sections,
        footer="📩 กรุณาเปิดรับข้อความ DM จากสมาชิกในเซิร์ฟเวอร์ก่อนใช้งานนะคะ",
        guild=guild,
    )


class RequestPanelCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.cfg = bot.cfg

    @app_commands.command(name="panel_request", description="โพสต์ Request Panel สำหรับลูกค้า")
    async def panel_request(self, interaction: discord.Interaction) -> None:
        if not is_admin(interaction.user, self.cfg.admin_role_id):
            await interaction.response.send_message("เฉพาะแอดมินเท่านั้นค่ะ", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        removed = await purge_old_panels(interaction.channel, self.bot.user.id, "olp:request:")

        embed = request_panel_embed(self.cfg, interaction.guild)
        await interaction.channel.send(
            embed=embed, view=RequestPanel(self.cfg.vip_enabled, coin_enabled(self.cfg), game_enabled(self.cfg))
        )

        note = f" (ลบแผงเก่าออก {removed} อัน)" if removed else ""
        await interaction.followup.send(f"โพสต์ Request Panel แล้วค่ะ{note}", ephemeral=True)

    @app_commands.command(name="menu", description="ดูเมนูบริการและราคาของร้าน")
    async def menu(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=menu_embed(self.cfg), ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    # ลงทะเบียนปุ่มเหรียญ/VIP เสมอ — เปิด/ปิดระบบระหว่างบอทรันอยู่ ปุ่มในแผงที่โพสต์ใหม่ก็ยังกดได้
    # (ตอนระบบปิด ปุ่มจะตอบว่าปิดใช้งานเอง)
    bot.add_view(RequestPanel(vip_enabled=True, coins_enabled=True, game_enabled=True))
    await bot.add_cog(RequestPanelCog(bot))
