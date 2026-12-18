"""ช่องเลือกพนักงานที่ใช้ร่วมกันทุกหน้าจอ (จองเล่นเกม · เปิดบิลรีเซปชั่น · โดเนท)

เมนูค้นหาสมาชิกของ Discord (UserSelect) กรองตาม Role ไม่ได้ — ทุกคนในเซิร์ฟเวอร์จะขึ้นมาหมด
จึงสร้างรายชื่อเองจากคนที่มี Role พนักงาน (roles.staff) แล้วแสดงเป็น Select ปกติ
Select แสดงได้ทีละ 25 ตัวเลือก ถ้าเกินจะแบ่งหน้าและมีปุ่ม ◀️ ▶️ ให้เปลี่ยนหน้า
"""
from __future__ import annotations

from typing import Awaitable, Callable, Iterable

import discord

PAGE_SIZE = 25  # Discord ให้ตัวเลือกใน Select ได้สูงสุด 25


def has_staff_role(cfg, member) -> bool:
    """มี Role พนักงาน (roles.staff) และไม่ใช่บอท — แอดมินที่ไม่มี Role พนักงานไม่นับ"""
    if member is None or getattr(member, "bot", False):
        return False
    allowed = set(cfg.staff_role_ids)
    return bool(allowed) and any(r.id in allowed for r in getattr(member, "roles", []))


def role_staff(
    cfg, guild: discord.Guild | None, *, only_ids: Iterable[int] | None = None, exclude: Iterable[int] = ()
) -> list[discord.Member]:
    """สมาชิกที่มี Role พนักงาน เรียงตามชื่อ · only_ids = เอาเฉพาะคนในชุดนี้ (เช่น คนที่เข้างานอยู่)"""
    if guild is None:
        return []
    keep = set(only_ids) if only_ids is not None else None
    skip = set(exclude)
    found: dict[int, discord.Member] = {}
    for rid in cfg.staff_role_ids:
        role = guild.get_role(rid)
        for m in role.members if role else []:
            if m.id in skip or (keep is not None and m.id not in keep):
                continue
            if has_staff_role(cfg, m):
                found[m.id] = m
    return sorted(found.values(), key=lambda m: m.display_name.casefold())


class PagedSelect:
    """Select ที่มีตัวเลือกเกิน 25 ได้ — แบ่งหน้า + ปุ่ม ◀️ ▶️ (ปุ่มโผล่เฉพาะตอนมีหลายหน้า)

    เลือกหลายคนข้ามหน้าได้: คนที่เลือกไว้ในหน้าอื่นยังอยู่ · ค่าที่เลือกอยู่ใน `selected` (list ของ value)
    on_select(interaction) ถูกเรียกหลังเลือก — ต้องตอบ interaction เอง (เช่น edit_message)
    """

    def __init__(
        self,
        view: discord.ui.View,
        options: list[discord.SelectOption],
        *,
        placeholder: str,
        row: int,
        nav_row: int,
        on_select: Callable[[discord.Interaction], Awaitable[None]],
        max_values: int = 1,
    ) -> None:
        self.view = view
        self.options = options or [discord.SelectOption(label="ไม่มีรายชื่อ", value="__none__")]
        self.empty = not options
        self.placeholder = placeholder
        self.max_values = max(1, max_values)
        self.on_select = on_select
        self.selected: list[str] = []
        self.page = 0
        self.pages = max(1, -(-len(self.options) // PAGE_SIZE))

        self.select = discord.ui.Select(placeholder=placeholder, row=row, options=self.options[:1])
        self.select.callback = self._on_select
        view.add_item(self.select)
        self.prev_button: discord.ui.Button | None = None
        self.next_button: discord.ui.Button | None = None
        if self.pages > 1:
            self.prev_button = discord.ui.Button(label="หน้าก่อน", emoji="◀️", style=discord.ButtonStyle.secondary, row=nav_row)
            self.next_button = discord.ui.Button(label="หน้าถัดไป", emoji="▶️", style=discord.ButtonStyle.secondary, row=nav_row)
            self.prev_button.callback = self._prev
            self.next_button.callback = self._next
            view.add_item(self.prev_button)
            view.add_item(self.next_button)
        self.refresh()

    def _chunk(self) -> list[discord.SelectOption]:
        return self.options[self.page * PAGE_SIZE:(self.page + 1) * PAGE_SIZE]

    def refresh(self) -> None:
        """วาดหน้าปัจจุบันใหม่ — ตัวเลือกที่เลือกไว้ค้างอยู่ในช่อง"""
        chunk = self._chunk()
        for o in chunk:
            o.default = o.value in self.selected
        self.select.options = chunk
        multi = self.max_values > 1
        self.select.min_values = 0 if multi else 1  # หลายคน: ล้างหน้านี้ได้ (คนที่เลือกในหน้าอื่นยังอยู่)
        self.select.max_values = min(self.max_values, len(chunk))
        self.select.disabled = self.empty
        note = f" (หน้า {self.page + 1}/{self.pages})" if self.pages > 1 else ""
        self.select.placeholder = f"{self.placeholder}{note}"[:150]
        if self.prev_button and self.next_button:
            self.prev_button.disabled = self.page == 0
            self.next_button.disabled = self.page >= self.pages - 1

    async def _on_select(self, interaction: discord.Interaction) -> None:
        values = list(self.select.values)
        if self.max_values == 1:
            self.selected = values[:1]
        else:
            on_page = {o.value for o in self._chunk()}
            self.selected = [v for v in self.selected if v not in on_page] + values
        self.refresh()
        await self.on_select(interaction)

    async def _prev(self, interaction: discord.Interaction) -> None:
        self.page = max(0, self.page - 1)
        self.refresh()
        await interaction.response.edit_message(view=self.view)

    async def _next(self, interaction: discord.Interaction) -> None:
        self.page = min(self.pages - 1, self.page + 1)
        self.refresh()
        await interaction.response.edit_message(view=self.view)
