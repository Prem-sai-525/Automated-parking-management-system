"""Parking core: garage layout, database, slot assignment, tokens, fees and QR codes.

The layout here must match the one drawn by garage_3d.html (same floors, rows and slot IDs).
"""
from __future__ import annotations

import hashlib
import io
import json
import random
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

import qrcode

DB_PATH = Path(__file__).with_name("parking.db")

# ---------------------------------------------------------------- layout
FLOORS = [("G", "Ground"), ("L1", "Level 1"), ("L2", "Level 2"), ("L3", "Roof · L3")]
ROWS = ["A", "B", "C", "D"]
VEHICLE_TYPES = ["Car", "SUV", "EV", "Bike"]
SLOT_TYPE_LABEL = {"CAR": "Car", "EV": "EV charging", "ACC": "Accessible", "2W": "Two-wheeler"}
# Which slot types each vehicle may use, in order of preference
SLOT_FOR = {"Bike": ["2W"], "EV": ["EV", "CAR"], "Car": ["CAR"], "SUV": ["CAR"]}

# Tariff in ₹: first hour, then each additional hour or part of an hour
TARIFF = {
    "Car": {"first": 40, "extra": 20},
    "EV": {"first": 40, "extra": 20},
    "SUV": {"first": 50, "extra": 25},
    "Bike": {"first": 20, "extra": 10},
}

PAINT = ["#c8312f", "#e8b22a", "#2f6fb5", "#e9ecef", "#5aa83a", "#e07a1f",
         "#1f3566", "#9aa5ad", "#178a8f", "#2b2b2b", "#7a1f2b"]


@dataclass(frozen=True)
class Slot:
    id: str
    floor: int
    row: str
    index: int
    type: str


def build_layout() -> list[Slot]:
    slots = []
    for f, (fid, _) in enumerate(FLOORS):
        for r in ROWS:
            n = 11 if (f == 0 and r == "D") else 16  # ground row D is shortened by the entry/exit gate
            for i in range(n):
                t = "CAR"
                if r == "A" and i < 4:
                    t = "2W"
                elif r == "B" and i < 2:
                    t = "ACC"
                elif r == "D" and i >= n - 4:
                    t = "EV"
                slots.append(Slot(f"{fid}-{r}{i + 1:02d}", f, r, i, t))
    return slots


SLOTS = build_layout()
SLOT_BY_ID = {s.id: s for s in SLOTS}

# ---------------------------------------------------------------- database
SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    token     TEXT UNIQUE NOT NULL,
    plate     TEXT NOT NULL,
    vtype     TEXT NOT NULL,
    slot      TEXT NOT NULL,
    entry_ts  REAL NOT NULL,
    exit_ts   REAL,
    amount    INTEGER,
    status    TEXT NOT NULL DEFAULT 'parked'   -- parked | closed
);
CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status);
CREATE TABLE IF NOT EXISTS events (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    ts    REAL NOT NULL,
    text  TEXT NOT NULL
);
"""


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def log_event(con, text: str, ts: float | None = None) -> None:
    con.execute("INSERT INTO events(ts, text) VALUES (?, ?)", (ts or time.time(), text))


def parked(con) -> list[sqlite3.Row]:
    return con.execute("SELECT * FROM tickets WHERE status='parked' ORDER BY entry_ts").fetchall()


def history(con, limit: int = 500) -> list[sqlite3.Row]:
    return con.execute("SELECT * FROM tickets ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def recent_events(con, limit: int = 30) -> list[sqlite3.Row]:
    return con.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


# ---------------------------------------------------------------- rules
PLATE_RE = re.compile(r"^([A-Z]{2})\s?(\d{1,2})\s?([A-Z]{0,3})\s?(\d{1,4})$")


def normalize_plate(raw: str) -> str | None:
    """Return a plate in 'TN 09 AB 1234' form, or None if it does not look like an Indian plate."""
    s = re.sub(r"[^A-Z0-9]", "", (raw or "").upper())
    m = PLATE_RE.match(s)
    if not m:
        return None
    st, dist, series, num = m.groups()
    return " ".join(p for p in (st, dist.zfill(2), series, num.zfill(4)) if p)


def fee(vtype: str, entry_ts: float, now: float | None = None) -> int:
    now = now or time.time()
    hours = max(1, -(-int(now - entry_ts) // 3600))  # ceil, minimum 1 hour
    t = TARIFF[vtype]
    return t["first"] + (hours - 1) * t["extra"]


def fmt_duration(seconds: float) -> str:
    m = max(0, int(seconds // 60))
    return f"{m // 60}h {m % 60:02d}m"


def car_color(plate: str) -> str:
    h = int(hashlib.md5(plate.encode()).hexdigest(), 16)
    return PAINT[h % len(PAINT)]


def find_free_slot(con, vtype: str) -> Slot | None:
    taken = {r["slot"] for r in parked(con)}
    for slot_type in SLOT_FOR[vtype]:
        for s in SLOTS:  # ordered ground floor first, then row, then slot number
            if s.type == slot_type and s.id not in taken:
                return s
    return None


def new_token(con, ts: float) -> str:
    n = con.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] + 1001
    return f"TK-{time.strftime('%m%d', time.localtime(ts))}-{n}"


class GateError(Exception):
    pass


def issue_token(con, plate_raw: str, vtype: str, entry_ts: float | None = None) -> sqlite3.Row:
    plate = normalize_plate(plate_raw)
    if not plate:
        raise GateError(f"“{plate_raw}” is not a valid number plate. Use a format like TN 09 AB 1234.")
    if vtype not in TARIFF:
        raise GateError(f"Unknown vehicle type {vtype}.")
    if con.execute("SELECT 1 FROM tickets WHERE plate=? AND status='parked'", (plate,)).fetchone():
        raise GateError(f"{plate} is already parked inside. Process its exit first.")
    slot = find_free_slot(con, vtype)
    if not slot:
        raise GateError(f"No free slot for a {vtype}. The garage is full for this vehicle type.")
    ts = entry_ts or time.time()
    token = new_token(con, ts)
    con.execute("INSERT INTO tickets(token, plate, vtype, slot, entry_ts) VALUES (?,?,?,?,?)",
                (token, plate, vtype, slot.id, ts))
    log_event(con, f"Entry {plate} ({vtype}) → {slot.id} · {token}", ts)
    con.commit()
    return con.execute("SELECT * FROM tickets WHERE token=?", (token,)).fetchone()


def find_ticket(con, token_or_payload: str) -> sqlite3.Row | None:
    """Accept a raw token, a QR JSON payload, or a plate number."""
    text = (token_or_payload or "").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
        text = data.get("token", text)
    except (ValueError, AttributeError):
        pass
    row = con.execute("SELECT * FROM tickets WHERE token=? COLLATE NOCASE", (text,)).fetchone()
    if row:
        return row
    plate = normalize_plate(text)
    if plate:
        return con.execute("SELECT * FROM tickets WHERE plate=? AND status='parked'", (plate,)).fetchone()
    return None


def close_ticket(con, token: str) -> tuple[sqlite3.Row, int]:
    row = con.execute("SELECT * FROM tickets WHERE token=?", (token,)).fetchone()
    if not row or row["status"] != "parked":
        raise GateError("This token is not active. It may already have been paid.")
    now = time.time()
    amount = fee(row["vtype"], row["entry_ts"], now)
    con.execute("UPDATE tickets SET status='closed', exit_ts=?, amount=? WHERE token=?", (now, amount, token))
    log_event(con, f"Exit {row['plate']} from {row['slot']} · paid ₹{amount}", now)
    con.commit()
    return row, amount


def qr_payload(row) -> str:
    return json.dumps({
        "token": row["token"], "plate": row["plate"], "type": row["vtype"], "slot": row["slot"],
        "entry": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(row["entry_ts"])),
    })


def qr_png(row) -> bytes:
    img = qrcode.make(qr_payload(row), box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def decode_qr(image_bytes: bytes) -> str | None:
    """Read a QR code from a photo (camera or upload). Returns the decoded text."""
    import cv2
    import numpy as np
    arr = np.frombuffer(image_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return None
    text, _, _ = cv2.QRCodeDetector().detectAndDecode(img)
    return text or None


def seed_demo(con, n: int = 160) -> int:
    """Fill the garage with sample vehicles parked over the last few hours."""
    rnd = random.Random(20261210)
    states = ["TN", "KA", "KL", "MH", "DL", "AP", "TS", "GJ"]
    letters = "ABCDEFGHJKLMNPRSTUVWXYZ"
    now = time.time()
    entries = sorted(now - rnd.uniform(5, 400) * 60 for _ in range(n))
    made = 0
    for ts in entries:
        vtype = rnd.choices(VEHICLE_TYPES, weights=[50, 22, 13, 15])[0]
        plate = f"{rnd.choice(states)} {rnd.randint(1, 38):02d} {rnd.choice(letters)}{rnd.choice(letters)} {rnd.randint(1, 9999):04d}"
        try:
            issue_token(con, plate, vtype, ts)
            made += 1
        except GateError:
            continue
    return made


def reset(con) -> None:
    con.executescript("DELETE FROM tickets; DELETE FROM events; DELETE FROM sqlite_sequence;")
    con.commit()


# ---------------------------------------------------------------- 3D viewer data
def viewer_state(con, focus: str | None = None) -> dict:
    return {
        "readonly": True,
        "label": "Live · database",
        "focus": focus,
        "tariff": TARIFF,
        "occupied": [
            {"slot": r["slot"], "plate": r["plate"], "vtype": r["vtype"], "token": r["token"],
             "entry": int(r["entry_ts"] * 1000), "color": car_color(r["plate"])}
            for r in parked(con)
        ],
        "log": [{"t": int(e["ts"] * 1000), "text": e["text"]} for e in recent_events(con)],
    }


def render_viewer_html(state: dict) -> str:
    html = Path(__file__).with_name("garage_3d.html").read_text(encoding="utf-8")
    data = json.dumps(state).replace("</", "<\\/")
    return html.replace("/*__GARAGE_DATA__*/null", data, 1)
