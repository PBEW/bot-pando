"""บันทึกบัญชีลง Google Sheets (ทำงานแบบ optional — ปิดได้ใน config)

ชีตรอบบิล (Cycle_YYYY-MM-DD): ตาราง A:P + บล็อกสรุปด้านขวา Q:S
ชีต Attendance: บันทึกเข้างานรายวัน
ทุกชีตจัดรูปแบบให้อ่านง่าย (หัวตารางสีม่วง, แยกสีคอลัมน์เงิน, ไฮไลต์โดเนท/ต่อเวลา) — สั่งจัดใหม่ได้ด้วย /sheets_format
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
from pathlib import Path

from .config import Config

log = logging.getLogger("olp.sheets")

# ลำดับคอลัมน์ต้องตรงกับแถวที่ PaymentsCog.log_job_to_sheet เขียน (A..P)
HEADERS = [
    "เลขบิล",                   # A
    "วันที่",                    # B
    "เริ่ม",                     # C
    "จบ",                       # D
    "ลูกค้า",                    # E
    "ID ลูกค้า",                 # F (ซ่อน)
    "พนักงาน",                  # G
    "ID พนักงาน",               # H (ซ่อน)
    "บริการ",                    # I
    "ห้อง",                      # J
    "💰 ยอดบิล (In)",            # K
    "💃 ส่วนแบ่งพนักงาน (Out)",   # L
    "🏠 รายได้ร้าน",              # M
    "ประเภท",                   # N
    "ระดับ VIP",                 # O (ซ่อน — ร้านไม่ใช้ VIP)
    "หมายเหตุ",                 # P
]

# บล็อกสรุปด้านขวา (คอลัมน์ Q:S)
COIN_SHEET = "เหรียญ Pandora"
COIN_HEADERS = ["เวลา", "ลูกค้า", "ID", "+/- เหรียญ", "ประเภท", "รายละเอียด", "คงเหลือ"]

PAYOUT_SHEET = "บัญชีพนักงาน"
PAYOUT_HEADERS = ["พนักงาน", "ID พนักงาน", "ธนาคาร / ช่องทาง", "เลขบัญชี / พร้อมเพย์", "ชื่อบัญชี", "อัปเดตล่าสุด"]

# บล็อกสรุปด้านขวา (คอลัมน์ Q:T) — คอลัมน์ T ดึงบัญชีรับเงินจากแท็บบัญชีพนักงาน
# จับคู่ด้วย ID ไม่ใช่ชื่อ: ชื่อพนักงาน (Q) → ID ในคอลัมน์ H ของแถวบิล → ID ในคอลัมน์ B ของแท็บบัญชีพนักงาน
# พนักงานเปลี่ยนชื่อใน Discord บัญชีก็ยังขึ้น (ID ไม่เปลี่ยน)
_PAYOUT_LOOKUP = (
    "=ARRAYFORMULA(IF(Q8:Q=\"\",,IFERROR(VLOOKUP(VLOOKUP(Q8:Q,{G2:G,H2:H},2,FALSE),{"
    f"'{PAYOUT_SHEET}'!B2:B,'{PAYOUT_SHEET}'!C2:C&\" \"&'{PAYOUT_SHEET}'!D2:D&\" · \"&'{PAYOUT_SHEET}'!E2:E"
    "},2,FALSE),\"⚠️ ยังไม่ได้ให้ข้อมูล\")))"
)
PAYOUT_LOOKUP_CELL = "T8"  # แถวสูตรของบล็อกสรุป (Q8:T8)
WITHDRAW_SHEET = "เบิกเงิน"
WITHDRAW_HEADERS = ["เลขที่", "วันที่", "เวลา", "รายการ", "💸 จำนวนเงิน", "ผู้เบิก", "ID ผู้เบิก", "หมายเหตุ", "รอบบิล", "วันทำงาน"]


# แท็บสัปดาห์ (Cycle_): ตารางแยกรายวันที่คอลัมน์ V:Y (รวมจากคอลัมน์ วันที่/ยอด ของแท็บเดียวกัน)
DAILY_BREAKDOWN = [
    ["📅 แยกรายวัน", "💰 ยอดบิล", "💃 พนักงาน", "🏠 รายได้ร้าน"],
    [
        "=IFERROR(QUERY(B2:M,\"select B, sum(K), sum(L), sum(M) where B is not null group by B "
        "label sum(K) '', sum(L) '', sum(M) ''\",0),\"\")",
        "", "", "",
    ],
]


def summary_block(cycle_title: str) -> list[list[str]]:
    """บล็อกสรุปด้านขวาของชีตรอบ — แถว 6 ดึงยอดเบิกของรอบนี้จากแท็บเบิกเงิน แล้วหักจากรายได้ร้าน"""
    block = [list(r) for r in SUMMARY_BLOCK]
    block[0][0] = "📊 สรุปวันนี้" if cycle_title.startswith("Day_") else "📊 สรุปทั้งสัปดาห์"
    block[5] = [
        "💸 เบิกใช้" + ("วันนี้" if cycle_title.startswith("Day_") else "สัปดาห์นี้"),
        # แท็บรายวัน (Day_) จับคู่คอลัมน์ J วันทำงาน · แท็บสัปดาห์ (Cycle_) จับคู่คอลัมน์ I รอบบิล
        f"=SUMIF('{WITHDRAW_SHEET}'!{'J:J' if cycle_title.startswith('Day_') else 'I:I'},\"{cycle_title}\",'{WITHDRAW_SHEET}'!E:E)",
        "💵 คงเหลือร้าน",
        "=R4-R6",
    ]
    if cycle_title.startswith(("Day_", "Cycle_")):
        # ยอดสะสมต่อเนื่องข้ามวัน/ข้ามสัปดาห์: ยกมา (T2 = คงเหลือสะสมของวันก่อน บอทใส่สูตรให้) + คงเหลือวันนี้
        block[1][2:] = [BALANCE_IN_LABEL, 0]
        block[2][2:] = ["🏦 คงเหลือสะสม", "=T2+T6"]
    return block


BALANCE_IN_LABEL = "🏦 ยอดยกมา"
BALANCE_CELL = "T3"  # คงเหลือสะสมของแท็บรายวัน (วันถัดไปดึงค่านี้ไปเป็นยอดยกมา)


SUMMARY_BLOCK = [
    ["📊 สรุปรอบนี้", "", "", ""],
    ["💰 ยอดบิลรวม (In)", "=SUM(K2:K)", "", ""],
    ["💃 จ่ายพนักงาน (Out)", "=SUM(L2:L)", "", ""],
    ["🏠 รายได้เข้าร้าน", "=SUM(M2:M)", "", ""],
    # บิลที่มีพนักงานหลายคนเขียนแถวละคน (เลขบิลซ้ำ) จึงต้องนับแบบไม่ซ้ำ
    ["🧾 จำนวนบิล", "=IFERROR(COUNTUNIQUE(FILTER(A2:A,A2:A<>\"\",N2:N<>\"VIP\")),0)", "💎 รายได้ VIP", "=SUMIF(N2:N,\"VIP\",K2:K)"],
    ["", "", "", ""],
    ["พนักงาน", "ยอดบิล", "ส่วนแบ่ง (ต้องโอน)", "💳 บัญชีรับเงิน"],
    [
        "=IFERROR(UNIQUE(FILTER(G2:G,G2:G<>\"\")),\"\")",
        "=ARRAYFORMULA(IF(Q8:Q=\"\",,SUMIF(G:G,Q8:Q,K:K)))",
        "=ARRAYFORMULA(IF(Q8:Q=\"\",,SUMIF(G:G,Q8:Q,L:L)))",
        _PAYOUT_LOOKUP,
    ],
]

ATTENDANCE_SHEET = "Attendance"
ATTENDANCE_HEADERS = [
    "เลขที่",        # A
    "วันที่",        # B
    "เข้างาน",       # C
    "ออกงาน",       # D
    "พนักงาน",      # E
    "ID พนักงาน",   # F (ซ่อน)
    "ชั่วโมง",       # G
    "หมายเหตุ",     # H
]

VIP_SHEET = "สมาชิก VIP"
VIP_HEADERS = [
    "ลูกค้า", "ID", "ระดับ", "แพ็กเกจล่าสุด", "สถานะ", "หมดอายุ", "เหลือ (วัน)",
    "เดือนสะสม", "ซื้อแล้ว (ครั้ง)", "💰 ยอดซื้อรวม", "ซื้อล่าสุด",
]

# ---------------------------------------------------------------- สี
PURPLE = "#6A1B9A"
PURPLE_DARK = "#4A148C"
PURPLE_LIGHT = "#F3E5F5"
GREEN, GREEN_LIGHT = "#2E7D32", "#E8F5E9"
ORANGE, ORANGE_LIGHT = "#EF6C00", "#FFF3E0"
BLUE, BLUE_LIGHT = "#1565C0", "#E3F2FD"
PINK_LIGHT = "#FCE4EC"
YELLOW_LIGHT = "#FFF8E1"
WHITE = "#FFFFFF"
MONEY = "#,##0.00"


def _rgb(hex_color: str) -> dict:
    h = hex_color.lstrip("#")
    return {"red": int(h[0:2], 16) / 255, "green": int(h[2:4], 16) / 255, "blue": int(h[4:6], 16) / 255}


def _range(sheet_id: int, r1: int, r2: int | None, c1: int, c2: int) -> dict:
    """ช่วงเซลล์แบบ 0-based (r2=None = ถึงแถวสุดท้าย)"""
    rng = {"sheetId": sheet_id, "startRowIndex": r1, "startColumnIndex": c1, "endColumnIndex": c2}
    if r2 is not None:
        rng["endRowIndex"] = r2
    return rng


def _cell(sheet_id, r1, r2, c1, c2, fmt: dict) -> dict:
    fields = ",".join(f"userEnteredFormat.{k}" for k in fmt)
    return {"repeatCell": {"range": _range(sheet_id, r1, r2, c1, c2), "cell": {"userEnteredFormat": fmt}, "fields": fields}}


def _header_fmt(bg: str, *, size: int = 10) -> dict:
    return {
        "backgroundColor": _rgb(bg),
        "textFormat": {"bold": True, "foregroundColor": _rgb(WHITE), "fontSize": size},
        "horizontalAlignment": "CENTER",
        "verticalAlignment": "MIDDLE",
        "wrapStrategy": "WRAP",
    }


def _width(sheet_id: int, col: int, px: int) -> dict:
    return {
        "updateDimensionProperties": {
            "range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": col, "endIndex": col + 1},
            "properties": {"pixelSize": px},
            "fields": "pixelSize",
        }
    }


def _hide(sheet_id: int, col: int) -> dict:
    return {
        "updateDimensionProperties": {
            "range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": col, "endIndex": col + 1},
            "properties": {"hiddenByUser": True},
            "fields": "hiddenByUser",
        }
    }


def _row_height(sheet_id: int, row: int, px: int) -> dict:
    return {
        "updateDimensionProperties": {
            "range": {"sheetId": sheet_id, "dimension": "ROWS", "startIndex": row, "endIndex": row + 1},
            "properties": {"pixelSize": px},
            "fields": "pixelSize",
        }
    }


def _row_rule(sheet_id: int, formula: str, bg: str, index: int) -> dict:
    """ไฮไลต์ทั้งแถวของตาราง (A2:P) เมื่อสูตรเป็นจริง"""
    return {
        "addConditionalFormatRule": {
            "index": index,
            "rule": {
                "ranges": [_range(sheet_id, 1, None, 0, 16)],
                "booleanRule": {
                    "condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": formula}]},
                    "format": {"backgroundColor": _rgb(bg)},
                },
            },
        }
    }


def _box(sheet_id, r1, r2, c1, c2) -> dict:
    line = {"style": "SOLID", "color": _rgb(PURPLE)}
    return {
        "updateBorders": {
            "range": _range(sheet_id, r1, r2, c1, c2),
            "top": line, "bottom": line, "left": line, "right": line,
            "innerHorizontal": {"style": "SOLID", "color": _rgb("#E1BEE7")},
        }
    }


def cycle_style_requests(sheet_id: int) -> list[dict]:
    """คำสั่งจัดรูปแบบชีตรอบบิล (ส่งด้วย spreadsheet.batch_update)"""
    K, L, M, N = 10, 11, 12, 13
    Q, R, S, T = 16, 17, 18, 19
    reqs: list[dict] = [
        {"updateSheetProperties": {
            "properties": {"sheetId": sheet_id, "gridProperties": {"frozenRowCount": 1}},
            "fields": "gridProperties.frozenRowCount",
        }},
        _row_height(sheet_id, 0, 40),
        # หัวตาราง: ม่วง ตัวขาว — คอลัมน์เงินแยกสี เขียว (เข้า) / ส้ม (จ่ายพนักงาน) / น้ำเงิน (ร้าน)
        _cell(sheet_id, 0, 1, 0, 16, _header_fmt(PURPLE)),
        _cell(sheet_id, 0, 1, K, K + 1, _header_fmt(GREEN)),
        _cell(sheet_id, 0, 1, L, L + 1, _header_fmt(ORANGE)),
        _cell(sheet_id, 0, 1, M, M + 1, _header_fmt(BLUE)),
        # เนื้อตาราง
        _cell(sheet_id, 1, None, 0, 16, {"verticalAlignment": "MIDDLE"}),
        _cell(sheet_id, 1, None, 0, 1, {"horizontalAlignment": "CENTER", "textFormat": {"bold": True}}),
        _cell(sheet_id, 1, None, 6, 7, {"textFormat": {"bold": True}}),  # ชื่อพนักงาน
        _cell(sheet_id, 1, None, 8, 9, {"wrapStrategy": "WRAP"}),        # บริการ
        _cell(sheet_id, 1, None, K, K + 1, {"backgroundColor": _rgb(GREEN_LIGHT), "numberFormat": {"type": "NUMBER", "pattern": MONEY}}),
        _cell(sheet_id, 1, None, L, L + 1, {"backgroundColor": _rgb(ORANGE_LIGHT), "numberFormat": {"type": "NUMBER", "pattern": MONEY}}),
        _cell(sheet_id, 1, None, M, M + 1, {"backgroundColor": _rgb(BLUE_LIGHT), "numberFormat": {"type": "NUMBER", "pattern": MONEY}, "textFormat": {"bold": True}}),
        _cell(sheet_id, 1, None, N, N + 1, {"horizontalAlignment": "CENTER"}),
        # บล็อกสรุป
        {"unmergeCells": {"range": _range(sheet_id, 0, 1, Q, S + 1)}},
        {"mergeCells": {"range": _range(sheet_id, 0, 1, Q, S + 1), "mergeType": "MERGE_ALL"}},
        _cell(sheet_id, 0, 1, Q, S + 1, _header_fmt(PURPLE_DARK, size=12)),
        _cell(sheet_id, 1, 5, Q, Q + 1, {"backgroundColor": _rgb(PURPLE_LIGHT), "textFormat": {"bold": True}}),
        _cell(sheet_id, 1, 5, R, R + 1, {"numberFormat": {"type": "NUMBER", "pattern": MONEY}, "textFormat": {"bold": True, "fontSize": 11}, "horizontalAlignment": "RIGHT"}),
        _cell(sheet_id, 1, 2, R, R + 1, {"backgroundColor": _rgb(GREEN_LIGHT)}),
        _cell(sheet_id, 2, 3, R, R + 1, {"backgroundColor": _rgb(ORANGE_LIGHT)}),
        _cell(sheet_id, 3, 4, R, R + 1, {"backgroundColor": _rgb(BLUE_LIGHT), "textFormat": {"bold": True, "fontSize": 12, "foregroundColor": _rgb(BLUE)}}),
        _cell(sheet_id, 4, 5, R, R + 1, {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}}),
        _cell(sheet_id, 4, 5, S, S + 1, {"backgroundColor": _rgb("#EDE7F6"), "textFormat": {"bold": True}}),
        _cell(sheet_id, 4, 5, T, T + 1, {"numberFormat": {"type": "NUMBER", "pattern": MONEY}, "textFormat": {"bold": True}, "horizontalAlignment": "LEFT"}),
        _box(sheet_id, 0, 5, Q, S + 1),
        # แถวเบิกเงิน / คงเหลือร้าน
        _cell(sheet_id, 5, 6, Q, Q + 1, {"backgroundColor": _rgb(PINK_LIGHT), "textFormat": {"bold": True}}),
        _cell(sheet_id, 5, 6, R, R + 1, {"numberFormat": {"type": "NUMBER", "pattern": MONEY}, "textFormat": {"bold": True, "foregroundColor": _rgb("#C62828")}, "horizontalAlignment": "RIGHT"}),
        _cell(sheet_id, 5, 6, S, S + 1, {"backgroundColor": _rgb(BLUE_LIGHT), "textFormat": {"bold": True}}),
        _cell(sheet_id, 5, 6, T, T + 1, {"numberFormat": {"type": "NUMBER", "pattern": MONEY}, "textFormat": {"bold": True, "fontSize": 12, "foregroundColor": _rgb(BLUE)}, "horizontalAlignment": "LEFT"}),
        _cell(sheet_id, 6, 7, Q, T + 1, _header_fmt(PURPLE)),
        _cell(sheet_id, 7, None, R, S + 1, {"numberFormat": {"type": "NUMBER", "pattern": MONEY}}),
        _cell(sheet_id, 7, None, S, S + 1, {"backgroundColor": _rgb(ORANGE_LIGHT), "textFormat": {"bold": True}}),
        _cell(sheet_id, 7, None, T, T + 1, {"wrapStrategy": "WRAP"}),
        _cell(sheet_id, 7, None, Q, Q + 1, {"textFormat": {"bold": True}}),
        # ไฮไลต์ทั้งแถว: โดเนท = ชมพู, ต่อเวลา = เหลือง
        _row_rule(sheet_id, '=$N2="โดเนท"', PINK_LIGHT, 0),
        _row_rule(sheet_id, '=$N2="ต่อเวลา"', YELLOW_LIGHT, 1),
        _row_rule(sheet_id, '=$N2="VIP"', "#EDE7F6", 2),
        # ปุ่มตัวกรอง/เรียงลำดับบนหัวตาราง
        {"setBasicFilter": {"filter": {"range": _range(sheet_id, 0, None, 0, 16)}}},
    ]
    widths = {0: 70, 1: 95, 2: 65, 3: 65, 4: 150, 6: 150, 8: 230, 9: 140, K: 120, L: 130, M: 120, N: 80, 15: 240, Q: 200, R: 130, S: 140, T: 300}
    reqs += [_width(sheet_id, col, px) for col, px in widths.items()]
    reqs += [_hide(sheet_id, col) for col in (5, 7, 14)]  # ID ลูกค้า, ID พนักงาน, ระดับ VIP
    return reqs


def withdraw_style_requests(sheet_id: int) -> list[dict]:
    reqs: list[dict] = [
        {"updateSheetProperties": {
            "properties": {"sheetId": sheet_id, "gridProperties": {"frozenRowCount": 1}},
            "fields": "gridProperties.frozenRowCount",
        }},
        _row_height(sheet_id, 0, 36),
        _cell(sheet_id, 0, 1, 0, 10, _header_fmt(PURPLE)),
        _cell(sheet_id, 0, 1, 4, 5, _header_fmt("#C62828")),
        _cell(sheet_id, 1, None, 0, 1, {"horizontalAlignment": "CENTER", "textFormat": {"bold": True}}),
        _cell(sheet_id, 1, None, 3, 4, {"wrapStrategy": "WRAP"}),
        _cell(sheet_id, 1, None, 4, 5, {"numberFormat": {"type": "NUMBER", "pattern": MONEY},
                                         "backgroundColor": _rgb(PINK_LIGHT), "textFormat": {"bold": True}}),
        {"setBasicFilter": {"filter": {"range": _range(sheet_id, 0, None, 0, 10)}}},
    ]
    widths = {0: 70, 1: 100, 2: 70, 3: 240, 4: 120, 5: 150, 7: 240, 8: 150, 9: 150}
    reqs += [_width(sheet_id, col, px) for col, px in widths.items()]
    reqs.append(_hide(sheet_id, 6))
    return reqs


def vip_style_requests(sheet_id: int) -> list[dict]:
    gold = "#B8860B"
    reqs: list[dict] = [
        {"updateSheetProperties": {
            "properties": {"sheetId": sheet_id, "gridProperties": {"frozenRowCount": 1}},
            "fields": "gridProperties.frozenRowCount",
        }},
        _row_height(sheet_id, 0, 36),
        _cell(sheet_id, 0, 1, 0, 11, _header_fmt(gold)),
        _cell(sheet_id, 1, None, 0, 1, {"textFormat": {"bold": True}}),
        _cell(sheet_id, 1, None, 4, 5, {"horizontalAlignment": "CENTER"}),
        _cell(sheet_id, 1, None, 6, 9, {"horizontalAlignment": "CENTER"}),
        _cell(sheet_id, 1, None, 9, 10, {"numberFormat": {"type": "NUMBER", "pattern": MONEY},
                                         "backgroundColor": _rgb(GREEN_LIGHT), "textFormat": {"bold": True}}),
        # ใช้งานอยู่ = เหลืองทอง · ใกล้หมด (≤ 7 วัน) = ส้ม
        {"addConditionalFormatRule": {"index": 0, "rule": {
            "ranges": [_range(sheet_id, 1, None, 0, 11)],
            "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": '=AND($E2="🟢 ใช้งานอยู่",$G2<=7)'}]},
                            "format": {"backgroundColor": _rgb(ORANGE_LIGHT)}}}}},
        {"addConditionalFormatRule": {"index": 1, "rule": {
            "ranges": [_range(sheet_id, 1, None, 0, 11)],
            "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": '=$E2="🟢 ใช้งานอยู่"'}]},
                            "format": {"backgroundColor": _rgb("#FFF8E1")}}}}},
        {"setBasicFilter": {"filter": {"range": _range(sheet_id, 0, None, 0, 11)}}},
    ]
    widths = {0: 170, 2: 120, 3: 170, 4: 110, 5: 140, 6: 80, 7: 80, 8: 90, 9: 120, 10: 140}
    reqs += [_width(sheet_id, col, px) for col, px in widths.items()]
    reqs.append(_hide(sheet_id, 1))
    return reqs


def attendance_style_requests(sheet_id: int) -> list[dict]:
    reqs: list[dict] = [
        {"updateSheetProperties": {
            "properties": {"sheetId": sheet_id, "gridProperties": {"frozenRowCount": 1}},
            "fields": "gridProperties.frozenRowCount",
        }},
        _row_height(sheet_id, 0, 36),
        _cell(sheet_id, 0, 1, 0, 8, _header_fmt(PURPLE)),
        _cell(sheet_id, 1, None, 0, 1, {"horizontalAlignment": "CENTER"}),
        _cell(sheet_id, 1, None, 4, 5, {"textFormat": {"bold": True}}),
        _cell(sheet_id, 1, None, 6, 7, {
            "numberFormat": {"type": "NUMBER", "pattern": '0.00 "ชม."'},
            "backgroundColor": _rgb(GREEN_LIGHT),
            "textFormat": {"bold": True},
            "horizontalAlignment": "CENTER",
        }),
        {"setBasicFilter": {"filter": {"range": _range(sheet_id, 0, None, 0, 8)}}},
    ]
    widths = {0: 70, 1: 100, 2: 140, 3: 140, 4: 160, 6: 100, 7: 260}
    reqs += [_width(sheet_id, col, px) for col, px in widths.items()]
    reqs.append(_hide(sheet_id, 5))
    return reqs


def payout_style_requests(sheet_id: int) -> list[dict]:
    reqs: list[dict] = [
        {"updateSheetProperties": {
            "properties": {"sheetId": sheet_id, "gridProperties": {"frozenRowCount": 1}},
            "fields": "gridProperties.frozenRowCount",
        }},
        _row_height(sheet_id, 0, 36),
        _cell(sheet_id, 0, 1, 0, 6, _header_fmt(PURPLE)),
        _cell(sheet_id, 1, None, 0, 1, {"textFormat": {"bold": True}}),
        # เลขบัญชีเป็นข้อความเสมอ (กันเลข 0 นำหน้าหาย) ตัวหนาให้อ่านง่ายตอนโอน
        _cell(sheet_id, 1, None, 3, 4, {
            "numberFormat": {"type": "TEXT"},
            "backgroundColor": _rgb(ORANGE_LIGHT),
            "textFormat": {"bold": True, "fontSize": 11},
        }),
    ]
    widths = {0: 160, 2: 150, 3: 190, 4: 200, 5: 140}
    reqs += [_width(sheet_id, col, px) for col, px in widths.items()]
    reqs.append(_hide(sheet_id, 1))
    return reqs


def coin_style_requests(sheet_id: int) -> list[dict]:
    reqs: list[dict] = [
        {"updateSheetProperties": {
            "properties": {"sheetId": sheet_id, "gridProperties": {"frozenRowCount": 1}},
            "fields": "gridProperties.frozenRowCount",
        }},
        _row_height(sheet_id, 0, 36),
        _cell(sheet_id, 0, 1, 0, 7, _header_fmt("#B8860B")),
        _cell(sheet_id, 1, None, 1, 2, {"textFormat": {"bold": True}}),
        _cell(sheet_id, 1, None, 3, 4, {"numberFormat": {"type": "NUMBER", "pattern": "+#,##0;-#,##0;0"},
                                         "textFormat": {"bold": True}, "horizontalAlignment": "CENTER"}),
        _cell(sheet_id, 1, None, 6, 7, {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"},
                                         "backgroundColor": _rgb("#FFF8E1"), "horizontalAlignment": "CENTER"}),
        # ได้เหรียญ = เขียว / ใช้-ดึงคืน = แดง
        {"addConditionalFormatRule": {"index": 0, "rule": {
            "ranges": [_range(sheet_id, 1, None, 3, 4)],
            "booleanRule": {"condition": {"type": "NUMBER_GREATER", "values": [{"userEnteredValue": "0"}]},
                            "format": {"textFormat": {"foregroundColor": _rgb(GREEN)}}}}}},
        {"addConditionalFormatRule": {"index": 1, "rule": {
            "ranges": [_range(sheet_id, 1, None, 3, 4)],
            "booleanRule": {"condition": {"type": "NUMBER_LESS", "values": [{"userEnteredValue": "0"}]},
                            "format": {"textFormat": {"foregroundColor": _rgb("#C62828")}}}}}},
        {"setBasicFilter": {"filter": {"range": _range(sheet_id, 0, None, 0, 7)}}},
    ]
    widths = {0: 130, 1: 150, 3: 90, 4: 90, 5: 260, 6: 90}
    reqs += [_width(sheet_id, col, px) for col, px in widths.items()]
    reqs.append(_hide(sheet_id, 2))
    return reqs


class SheetsClient:
    """ห่อ gspread ให้เรียกใช้แบบ async ได้ (gspread เป็น sync ล้วน)"""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._client = None
        self._spreadsheet = None
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("google_sheets.enabled", False))

    @property
    def ready(self) -> bool:
        return self._spreadsheet is not None

    # ------------------------------------------------------------- startup
    async def start(self) -> None:
        if not self.enabled:
            log.info("ปิดการใช้งาน Google Sheets (google_sheets.enabled = false)")
            return
        try:
            await asyncio.to_thread(self._connect)
            log.info("เชื่อมต่อ Google Sheets สำเร็จ")
        except Exception:  # noqa: BLE001 - ไม่ให้บอทล่มเพราะ Sheets
            log.exception("เชื่อมต่อ Google Sheets ไม่สำเร็จ บอทจะทำงานต่อโดยไม่บันทึกชีต")

    def _connect(self) -> None:
        import gspread
        from google.oauth2.service_account import Credentials

        creds_file = Path(self.cfg.get("google_sheets.credentials_file", "credentials.json"))
        if not creds_file.exists():
            raise FileNotFoundError(f"ไม่พบไฟล์ credential: {creds_file}")

        scopes = [
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive",
        ]
        creds = Credentials.from_service_account_file(str(creds_file), scopes=scopes)
        self._client = gspread.authorize(creds)
        # ไม่ให้คำขอที่ค้างทำให้ลูปบอทหยุด (gspread ค่าเริ่มต้นรอได้ไม่มีกำหนด) — เกินเวลา = ล้มแล้วลองใหม่ภายหลัง
        if hasattr(self._client, "set_timeout"):
            self._client.set_timeout(30)
        self._spreadsheet = self._client.open_by_key(self.cfg.get("google_sheets.spreadsheet_id"))

    # ------------------------------------------------------------- helpers
    @staticmethod
    def cycle_name(day: dt.date) -> str:
        return f"Cycle_{day.isoformat()}"

    def _get_or_create_ws(self, title: str):
        import gspread

        assert self._spreadsheet is not None
        try:
            return self._spreadsheet.worksheet(title)
        except gspread.WorksheetNotFound:
            # แท็บรายวันมีบิลไม่กี่สิบแถว — เริ่ม 100 แถว (เต็มแล้วบอทเพิ่มให้เอง) ประหยัดโควตาเซลล์ของไฟล์
            ws = self._spreadsheet.add_worksheet(title=title, rows=100 if title.startswith("Day_") else 500, cols=26)
            self._init_ws(ws)
            return ws

    def _clear_conditional_rules(self, sheet_id: int) -> list[dict]:
        """คำสั่งลบกฎไฮไลต์เดิมของชีต (กันกฎซ้ำเวลาจัดรูปแบบใหม่)"""
        assert self._spreadsheet is not None
        meta = self._spreadsheet.fetch_sheet_metadata(
            {"fields": "sheets(properties.sheetId,conditionalFormats)"}
        )
        sheet = next((s for s in meta.get("sheets", []) if s["properties"]["sheetId"] == sheet_id), {})
        count = len(sheet.get("conditionalFormats", []))
        return [{"deleteConditionalFormatRule": {"sheetId": sheet_id, "index": 0}} for _ in range(count)]

    def _init_ws(self, ws) -> None:
        assert self._spreadsheet is not None
        # ยอดตั้งต้นที่แอดมินพิมพ์ใน T2 ของแท็บรายวันแรก — อ่านเก็บไว้ก่อนเขียนบล็อกสรุปทับ
        chained = ws.title.startswith(("Day_", "Cycle_"))
        opening = ws.acell("T2", value_render_option="FORMULA").value if chained else None
        ws.update(values=[HEADERS], range_name="A1")
        ws.update(values=summary_block(ws.title), range_name="Q1", value_input_option="USER_ENTERED")
        requests = self._clear_conditional_rules(ws.id) + cycle_style_requests(ws.id)
        if chained:
            self._link_day_balance(ws, opening)
            requests += [
                _cell(ws.id, 1, 3, 18, 19, {"backgroundColor": _rgb(GREEN_LIGHT), "textFormat": {"bold": True}}),
                _cell(ws.id, 1, 3, 19, 20, {"numberFormat": {"type": "NUMBER", "pattern": MONEY},
                                             "textFormat": {"bold": True}, "horizontalAlignment": "LEFT"}),
                _cell(ws.id, 2, 3, 19, 20, {"backgroundColor": _rgb(GREEN_LIGHT),
                                             "textFormat": {"bold": True, "fontSize": 12, "foregroundColor": _rgb(GREEN)}}),
            ]
        if ws.title.startswith("Cycle_"):
            ws.update(values=DAILY_BREAKDOWN, range_name="V1", value_input_option="USER_ENTERED")
            requests += [
                _cell(ws.id, 0, 1, 21, 25, _header_fmt(PURPLE_DARK)),
                _cell(ws.id, 1, None, 21, 22, {"textFormat": {"bold": True},
                                               "numberFormat": {"type": "DATE", "pattern": "dd/mm/yyyy"}}),
                _cell(ws.id, 1, None, 22, 25, {"numberFormat": {"type": "NUMBER", "pattern": MONEY}}),
                _cell(ws.id, 1, None, 24, 25, {"backgroundColor": _rgb(BLUE_LIGHT), "textFormat": {"bold": True}}),
                _width(ws.id, 21, 120), _width(ws.id, 22, 110), _width(ws.id, 23, 110), _width(ws.id, 24, 120),
            ]
        self._spreadsheet.batch_update({"requests": requests})

    def _link_day_balance(self, ws, opening=None) -> None:
        """ต่อยอดคงเหลือสะสมข้ามวัน: T2 ของแท็บนี้ = คงเหลือสะสมของแท็บรายวันก่อนหน้า
        และแท็บรายวันถัดไป (ถ้ามี เช่นตอนคีย์บิลย้อนหลังแทรกวันใหม่) ต้องมาดึงจากแท็บนี้แทน
        แท็บรายวันแรกสุด: เก็บยอดที่แอดมินพิมพ์ไว้ใน T2 (ยอดเงินในบัญชีตั้งต้น) ไม่ทับ"""
        assert self._spreadsheet is not None
        prefix = ws.title.split("_", 1)[0] + "_"  # Day_ ต่อกับ Day_ · Cycle_ (สัปดาห์) ต่อกับ Cycle_
        days = sorted(w.title for w in self._spreadsheet.worksheets() if w.title.startswith(prefix))
        before = [t for t in days if t < ws.title]
        after = [t for t in days if t > ws.title]
        if before:
            ws.update(values=[[f"='{before[-1]}'!{BALANCE_CELL}"]], range_name="T2", value_input_option="USER_ENTERED")
        else:
            keep = opening if opening not in (None, "") and not str(opening).startswith("=") else None
            if keep is None and after:
                # แท็บนี้กลายเป็นวันแรกสุด (คีย์ย้อนหลังก่อนวันแรกเดิม) — ย้ายยอดตั้งต้นที่แอดมินพิมพ์ไว้มาที่นี่
                old_first = self._spreadsheet.worksheet(after[0]).acell("T2", value_render_option="FORMULA").value
                if old_first not in (None, "") and not str(old_first).startswith("="):
                    keep = old_first
            ws.update(values=[[keep if keep is not None else 0]], range_name="T2", value_input_option="USER_ENTERED")
        if after:
            self._spreadsheet.worksheet(after[0]).update(
                values=[[f"='{ws.title}'!{BALANCE_CELL}"]], range_name="T2", value_input_option="USER_ENTERED"
            )

    def _init_attendance_ws(self, ws) -> None:
        assert self._spreadsheet is not None
        ws.update(values=[ATTENDANCE_HEADERS], range_name="A1")
        self._spreadsheet.batch_update({"requests": attendance_style_requests(ws.id)})

    # -------------------------------------------------------------- public
    async def append_job_row(self, sheet_title: str, row: list) -> bool:
        if not self.ready:
            return False
        async with self._lock:
            try:
                await asyncio.to_thread(self._append_sync, sheet_title, row)
                return True
            except Exception:  # noqa: BLE001
                log.exception("บันทึกแถวลง Google Sheets ไม่สำเร็จ")
                return False

    def _append_sync(self, sheet_title: str, row: list) -> None:
        ws = self._get_or_create_ws(sheet_title)
        # ไม่ใช้ append_row: Google จะนับบล็อกสรุปด้านขวา (Q:T) เป็นส่วนของตาราง
        # แล้วเขียนแถวใหม่ไว้ใต้บล็อกสรุป ทำให้มีแถวว่างแทรก — เขียนต่อจากแถวสุดท้ายของคอลัมน์ A แทน
        line = len(ws.col_values(1)) + 1
        if line > ws.row_count:
            ws.add_rows(200)
        ws.update(values=[row], range_name=f"A{line}:P{line}", value_input_option="USER_ENTERED")

    # ------------------------------------------------------ ลบแถวตามเลขที่
    def _delete_rows_sync(self, ws, key: str, width: int) -> int:
        """ลบทุกแถวที่คอลัมน์ A = key (ลบเฉพาะคอลัมน์ A..width แล้วเลื่อนขึ้น ไม่แตะบล็อกสรุปด้านขวา)"""
        assert self._spreadsheet is not None
        ids = ws.col_values(1)
        lines = [i for i, value in enumerate(ids) if i > 0 and str(value).strip() == key]
        if not lines:
            return 0
        requests = [
            {"deleteRange": {
                "range": {"sheetId": ws.id, "startRowIndex": i, "endRowIndex": i + 1,
                          "startColumnIndex": 0, "endColumnIndex": width},
                "shiftDimension": "ROWS",
            }}
            for i in sorted(lines, reverse=True)  # ลบจากล่างขึ้นบน แถวที่เหลือจะได้ไม่เลื่อนผิดตำแหน่ง
        ]
        self._spreadsheet.batch_update({"requests": requests})
        return len(lines)

    async def delete_job_rows(self, job_id: int, prefer_title: str | list[str] | None = None) -> int | None:
        """ลบแถวของบิลออกจากชีตรอบบิล — หาในชีตรอบที่ควรอยู่ก่อน ไม่เจอค่อยหาชีตรอบอื่น
        คืนจำนวนแถวที่ลบ (0 = ไม่พบ) หรือ None ถ้าลบไม่สำเร็จ/ยังไม่ได้เชื่อม Sheets"""
        if not self.ready:
            return None
        async with self._lock:
            try:
                return await asyncio.to_thread(self._delete_job_rows_sync, str(job_id), prefer_title)
            except Exception:  # noqa: BLE001
                log.exception("ลบแถวบิล #%s ใน Google Sheets ไม่สำเร็จ", job_id)
                return None

    def _delete_job_rows_sync(self, key: str, prefer_title: str | list[str] | None) -> int:
        """ลบจากแท็บสัปดาห์และแท็บรายวัน — หาในแท็บที่ควรอยู่ก่อน ไม่เจอค่อยไล่หาแท็บอื่น"""
        assert self._spreadsheet is not None
        prefer = [prefer_title] if isinstance(prefer_title, str) else list(prefer_title or [])
        sheets = [ws for ws in self._spreadsheet.worksheets() if ws.title.startswith(("Cycle_", "Day_"))]
        removed = sum(self._delete_rows_sync(ws, key, len(HEADERS)) for ws in sheets if ws.title in prefer)
        if removed:
            return removed
        for ws in sorted((w for w in sheets if w.title not in prefer), key=lambda w: w.title, reverse=True):
            removed += self._delete_rows_sync(ws, key, len(HEADERS))
        return removed

    # ---------------------------------------------------------- เบิกเงิน
    def _withdraw_ws(self):
        import gspread

        assert self._spreadsheet is not None
        try:
            return self._spreadsheet.worksheet(WITHDRAW_SHEET)
        except gspread.WorksheetNotFound:
            ws = self._spreadsheet.add_worksheet(title=WITHDRAW_SHEET, rows=500, cols=len(WITHDRAW_HEADERS))
            ws.update(values=[WITHDRAW_HEADERS], range_name="A1")
            self._spreadsheet.batch_update({"requests": withdraw_style_requests(ws.id)})
            return ws

    async def append_withdraw_row(self, row: list) -> bool:
        """row ตาม WITHDRAW_HEADERS (คอลัมน์ I = ชื่อชีตรอบบิล)"""
        if not self.ready:
            return False
        async with self._lock:
            try:
                await asyncio.to_thread(self._append_withdraw_sync, row)
                return True
            except Exception:  # noqa: BLE001
                log.exception("บันทึกการเบิกเงินลง Google Sheets ไม่สำเร็จ")
                return False

    def _append_withdraw_sync(self, row: list) -> None:
        import gspread

        assert self._spreadsheet is not None
        self._withdraw_ws().append_row(row, value_input_option="USER_ENTERED", table_range="A1")
        # ชีตรอบที่สร้างก่อนมีระบบเบิกเงินยังไม่มีแถวเบิก/คงเหลือ — เติมให้ (ไม่ต้องรอสั่ง /sheets_format)
        for title in dict.fromkeys((str(row[8]), str(row[9]))):  # แท็บสัปดาห์ + แท็บรายวัน
            if title.startswith("Day_"):
                # วันที่มีแต่เบิกเงิน (ไม่มีบิล) ก็ต้องมีแท็บ ไม่งั้นยอดคงเหลือสะสมไม่ถูกหัก
                cycle_ws = self._get_or_create_ws(title)
            else:
                try:
                    cycle_ws = self._spreadsheet.worksheet(title)
                except gspread.WorksheetNotFound:
                    continue
            if not cycle_ws.acell("Q6").value:
                cycle_ws.update(values=[summary_block(title)[5]], range_name="Q6", value_input_option="USER_ENTERED")

    async def delete_withdraw_row(self, wid: int) -> int | None:
        if not self.ready:
            return None
        async with self._lock:
            try:
                return await asyncio.to_thread(
                    lambda: self._delete_rows_sync(self._withdraw_ws(), str(wid), len(WITHDRAW_HEADERS))
                )
            except Exception:  # noqa: BLE001
                log.exception("ลบรายการเบิก #%s ใน Google Sheets ไม่สำเร็จ", wid)
                return None

    async def append_attendance_row(self, row: list) -> bool:
        if not self.ready:
            return False
        async with self._lock:
            try:
                await asyncio.to_thread(self._append_attendance_sync, row)
                return True
            except Exception:  # noqa: BLE001
                log.exception("บันทึกเวลาเข้างานลง Google Sheets ไม่สำเร็จ")
                return False

    def _attendance_ws(self):
        import gspread

        assert self._spreadsheet is not None
        try:
            return self._spreadsheet.worksheet(ATTENDANCE_SHEET)
        except gspread.WorksheetNotFound:
            ws = self._spreadsheet.add_worksheet(title=ATTENDANCE_SHEET, rows=1000, cols=8)
            self._init_attendance_ws(ws)
            return ws

    def _append_attendance_sync(self, row: list) -> None:
        """เขียนกะลงชีต — ถ้ากะนี้ (คอลัมน์ A = เลขกะ) เคยลงแล้วให้แก้แถวเดิม ไม่เพิ่มแถวซ้ำ (เช่น แอดมินแก้เวลา)"""
        ws = self._attendance_ws()
        ids = ws.col_values(1)
        key = str(row[0])
        if key in ids[1:]:
            line = ids.index(key, 1) + 1
            ws.update(values=[row], range_name=f"A{line}:H{line}", value_input_option="USER_ENTERED")
        else:
            ws.append_row(row, value_input_option="USER_ENTERED", table_range="A1")

    async def create_cycle_sheet(self, title: str) -> bool:
        if not self.ready:
            return False
        async with self._lock:
            try:
                await asyncio.to_thread(self._get_or_create_ws, title)
                return True
            except Exception:  # noqa: BLE001
                log.exception("สร้างชีตรอบใหม่ (%s) ไม่สำเร็จ", title)
                return False

    async def restyle(self, cycle_title: str, day_title: str | None = None) -> list[str]:
        """จัดรูปแบบชีตรอบปัจจุบัน + Attendance ใหม่ (หัวตาราง/สูตรสรุป/สี) — ข้อมูลเดิมไม่หาย"""
        if not self.ready:
            return []
        async with self._lock:
            return await asyncio.to_thread(self._restyle_sync, cycle_title, day_title)

    # ---------------------------------------------------------- เหรียญ
    def _coin_ws(self):
        import gspread

        assert self._spreadsheet is not None
        try:
            return self._spreadsheet.worksheet(COIN_SHEET)
        except gspread.WorksheetNotFound:
            ws = self._spreadsheet.add_worksheet(title=COIN_SHEET, rows=1000, cols=7)
            ws.update(values=[COIN_HEADERS], range_name="A1")
            self._spreadsheet.batch_update(
                {"requests": self._clear_conditional_rules(ws.id) + coin_style_requests(ws.id)}
            )
            return ws

    async def append_coin_row(self, row: list) -> bool:
        if not self.ready:
            return False
        async with self._lock:
            try:
                await asyncio.to_thread(
                    lambda: self._coin_ws().append_row(row, value_input_option="RAW", table_range="A1")
                )
                return True
            except Exception:  # noqa: BLE001
                log.exception("บันทึกเหรียญลง Google Sheets ไม่สำเร็จ")
                return False

    # ------------------------------------------------------ บัญชีพนักงาน
    def _payout_ws(self):
        import gspread

        assert self._spreadsheet is not None
        try:
            return self._spreadsheet.worksheet(PAYOUT_SHEET)
        except gspread.WorksheetNotFound:
            ws = self._spreadsheet.add_worksheet(title=PAYOUT_SHEET, rows=200, cols=6)
            self._init_payout_ws(ws)
            return ws

    def _init_payout_ws(self, ws) -> None:
        assert self._spreadsheet is not None
        ws.update(values=[PAYOUT_HEADERS], range_name="A1")
        self._spreadsheet.batch_update({"requests": payout_style_requests(ws.id)})

    async def upsert_payout_row(self, row: list[str]) -> bool:
        """เขียน/อัปเดตบัญชีรับเงินของพนักงาน 1 คน (row ตาม PAYOUT_HEADERS, คอลัมน์ B = ID)"""
        if not self.ready:
            return False
        async with self._lock:
            try:
                await asyncio.to_thread(self._upsert_payout_sync, row)
                return True
            except Exception:  # noqa: BLE001
                log.exception("บันทึกบัญชีพนักงานลง Google Sheets ไม่สำเร็จ")
                return False

    def _upsert_payout_sync(self, row: list[str]) -> None:
        ws = self._payout_ws()
        ids = ws.col_values(2)  # RAW: ID เก็บเป็นข้อความ
        if row[1] in ids:
            line = ids.index(row[1]) + 1
            ws.update(values=[row], range_name=f"A{line}:F{line}", value_input_option="RAW")
        else:
            ws.append_row(row, value_input_option="RAW", table_range="A1")

    # ------------------------------------------------ ชื่อพนักงานเปลี่ยน
    async def sync_staff_names(self, names: dict[str, str], titles: list[str]) -> int:
        """อัปเดตชื่อพนักงานตามชื่อ Discord ปัจจุบัน (names = {ID: ชื่อ})
        แก้คอลัมน์ A ของแท็บบัญชีพนักงาน + คอลัมน์ G (พนักงาน) ของแท็บบิลใน titles — จับคู่ด้วย ID
        คืนจำนวนช่องที่แก้ (0 = ชื่อตรงอยู่แล้ว หรือเขียนไม่สำเร็จ)"""
        if not self.ready or not names:
            return 0
        async with self._lock:
            try:
                return await asyncio.to_thread(self._sync_names_sync, names, titles)
            except Exception:  # noqa: BLE001
                log.exception("อัปเดตชื่อพนักงานใน Google Sheets ไม่สำเร็จ")
                return 0

    def _sync_names_sync(self, names: dict[str, str], titles: list[str]) -> int:
        assert self._spreadsheet is not None
        existing = {ws.title for ws in self._spreadsheet.worksheets()}
        # (แท็บ, คอลัมน์ชื่อ, คอลัมน์ ID) — อ่านทุกแท็บในคำขอเดียว แล้วเขียนเฉพาะช่องที่ชื่อไม่ตรงในคำขอเดียว
        targets = [(PAYOUT_SHEET, "A", "B")] if PAYOUT_SHEET in existing else []
        targets += [(t, "G", "H") for t in dict.fromkeys(titles) if t in existing]
        if not targets:
            return 0
        got = self._spreadsheet.values_batch_get(
            [f"'{title}'!{name_col}2:{id_col}" for title, name_col, id_col in targets]
        ).get("valueRanges", [])
        data = []
        for (title, name_col, _), block in zip(targets, got):
            for offset, row in enumerate(block.get("values", [])):
                staff_id = str(row[1]).strip().lstrip("'") if len(row) > 1 else ""
                new_name = names.get(staff_id)
                old_name = row[0] if row else ""
                if new_name and old_name and old_name != new_name:
                    data.append({"range": f"'{title}'!{name_col}{offset + 2}", "values": [[new_name]]})
        if data:
            # RAW: ชื่อที่ขึ้นต้นด้วย = หรือ + ต้องไม่กลายเป็นสูตร
            self._spreadsheet.values_batch_update({"valueInputOption": "RAW", "data": data})
        return len(data)

    def _relink_payout_lookup_sync(self) -> int:
        """เปลี่ยนสูตรคอลัมน์ T (บัญชีรับเงิน) ของแท็บรายวัน/สัปดาห์ที่มีอยู่แล้วให้จับคู่ด้วย ID
        แก้เฉพาะแท็บที่ T8 เป็นสูตรดึงบัญชีแบบเดิม — อ่าน 1 ครั้ง เขียน 1 ครั้ง ไม่ว่าจะมีกี่แท็บ"""
        assert self._spreadsheet is not None
        tabs = [ws.title for ws in self._spreadsheet.worksheets() if ws.title.startswith(("Day_", "Cycle_"))]
        if not tabs:
            return 0
        got = self._spreadsheet.values_batch_get(
            [f"'{t}'!{PAYOUT_LOOKUP_CELL}" for t in tabs], params={"valueRenderOption": "FORMULA"}
        ).get("valueRanges", [])
        stale = []
        for title, block in zip(tabs, got):
            formula = str(((block.get("values") or [[""]])[0] or [""])[0])
            # สูตรเดิมจับคู่ด้วยชื่อ (VLOOKUP(Q8:Q,…) — สูตรใหม่ซ้อน VLOOKUP หา ID ก่อน
            if PAYOUT_SHEET in formula and "VLOOKUP(VLOOKUP(" not in formula.upper():
                stale.append(title)
        if stale:
            self._spreadsheet.values_batch_update({
                "valueInputOption": "USER_ENTERED",
                "data": [{"range": f"'{t}'!{PAYOUT_LOOKUP_CELL}", "values": [[_PAYOUT_LOOKUP]]} for t in stale],
            })
        return len(stale)

    def _restyle_sync(self, cycle_title: str, day_title: str | None = None) -> list[str]:
        done = []
        ws = self._withdraw_ws()
        ws.update(values=[WITHDRAW_HEADERS], range_name="A1")
        self._spreadsheet.batch_update({"requests": withdraw_style_requests(ws.id)})
        done.append(WITHDRAW_SHEET)
        self._init_payout_ws(self._payout_ws())
        done.append(PAYOUT_SHEET)
        existing = {ws.title: ws for ws in self._spreadsheet.worksheets()}
        # จัดเฉพาะแท็บรอบ/วันที่มีอยู่แล้ว — ไม่สร้างแท็บเปล่า (แท็บรายวันเกิดเมื่อมีบิลแรกของวันนั้น)
        for title in dict.fromkeys(t for t in (cycle_title, day_title) if t):
            if title in existing:
                self._init_ws(existing[title])
                done.append(title)
        relinked = self._relink_payout_lookup_sync()
        if relinked:
            done.append(f"สูตรบัญชีรับเงินจับคู่ด้วย ID {relinked} แท็บ")
        removed = self._cleanup_empty_days_sync()
        if removed:
            done.append(f"ลบแท็บรายวันที่ไม่มีรายได้ {removed} แท็บ")
        self._init_attendance_ws(self._attendance_ws())
        done.append(ATTENDANCE_SHEET)
        return done

    def _cleanup_empty_days_sync(self) -> int:
        """ลบแท็บ Day_ ที่ไม่มีบิลเลย แล้วต่อสายยอดยกมาใหม่ (ยอดตั้งต้นของแท็บแรกย้ายไปแท็บแรกที่เหลือ)
        ใช้คำขอแบบรวมชุด (batch) ไม่กี่ครั้ง ไม่ว่าจะมีกี่แท็บ"""
        assert self._spreadsheet is not None
        days = sorted((ws for ws in self._spreadsheet.worksheets() if ws.title.startswith("Day_")), key=lambda w: w.title)
        if not days:
            return 0
        got = self._spreadsheet.values_batch_get(
            [f"'{w.title}'!A2:A3" for w in days] + [f"'{w.title}'!T2" for w in days],
            params={"valueRenderOption": "FORMULA"},
        ).get("valueRanges", [])
        has_rows = [bool(r.get("values")) for r in got[: len(days)]]
        # วันที่มีเบิกเงิน (คอลัมน์ J แท็บเบิกเงิน = วันทำงาน) ถือว่ามีความเคลื่อนไหว ไม่ลบ
        try:
            withdraw_days = set(self._spreadsheet.worksheet(WITHDRAW_SHEET).col_values(10))
        except Exception:  # noqa: BLE001 - ยังไม่มีแท็บเบิกเงิน
            withdraw_days = set()
        has_rows = [rows or w.title in withdraw_days for w, rows in zip(days, has_rows)]
        t2 = [((r.get("values") or [[None]])[0] or [None])[0] for r in got[len(days):]]
        opening = t2[0] if t2 and t2[0] not in (None, "") and not str(t2[0]).startswith("=") else None
        empty = [w for w, rows in zip(days, has_rows) if not rows]
        if not empty:
            return 0
        self._spreadsheet.batch_update({"requests": [{"deleteSheet": {"sheetId": w.id}} for w in empty]})
        keep = [w for w, rows in zip(days, has_rows) if rows]
        data = []
        for i, w in enumerate(keep):
            value = f"='{keep[i - 1].title}'!{BALANCE_CELL}" if i else (opening if opening is not None else 0)
            data.append({"range": f"'{w.title}'!T2", "values": [[value]]})
        if data:
            self._spreadsheet.values_batch_update({"valueInputOption": "USER_ENTERED", "data": data})
        return len(empty)

    # ------------------------------------------------------ สมาชิก VIP
    async def write_vip_rows(self, rows: list[list]) -> bool:
        """เขียนแท็บสมาชิก VIP ใหม่ทั้งแท็บ (สมาชิกไม่เยอะ เขียนทับง่ายและข้อมูลตรงกับบอทเสมอ)"""
        if not self.ready:
            return False
        async with self._lock:
            try:
                await asyncio.to_thread(self._write_vip_sync, rows)
                return True
            except Exception:  # noqa: BLE001
                log.exception("เขียนแท็บสมาชิก VIP ไม่สำเร็จ")
                return False

    def _write_vip_sync(self, rows: list[list]) -> None:
        import gspread

        assert self._spreadsheet is not None
        try:
            ws = self._spreadsheet.worksheet(VIP_SHEET)
        except gspread.WorksheetNotFound:
            ws = self._spreadsheet.add_worksheet(title=VIP_SHEET, rows=max(len(rows) + 50, 100), cols=len(VIP_HEADERS))
            self._spreadsheet.batch_update({"requests": self._clear_conditional_rules(ws.id) + vip_style_requests(ws.id)})
        if ws.row_count < len(rows) + 2:
            ws.add_rows(len(rows) + 50 - ws.row_count)
        ws.batch_clear([f"A2:K{ws.row_count}"])
        ws.update(values=[VIP_HEADERS, *rows], range_name="A1", value_input_option="USER_ENTERED")

    async def spreadsheet_url(self) -> str | None:
        if not self.ready:
            return None
        return f"https://docs.google.com/spreadsheets/d/{self.cfg.get('google_sheets.spreadsheet_id')}"
