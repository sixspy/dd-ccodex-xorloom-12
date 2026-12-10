"""切削迹预览 — 梳状块解析摘要（半齿不生成齿名）。"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from xorloom import db
from xorloom.comb.parser import HalfTooth, ParseOutcome, parse_comb_buffer
from xorloom.comb.tooth_dictionary import label_for_tooth, spindle_profile


def hex_to_bytes(raw_hex: str) -> bytes:
    cleaned = raw_hex.strip().replace(" ", "").replace("\n", "")
    if cleaned.startswith("0x"):
        cleaned = cleaned[2:]
    return bytes.fromhex(cleaned)


def stream_digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def store_feed(label: str, raw: bytes) -> int:
    conn = db.connect()
    try:
        cur = conn.execute(
            "INSERT INTO comb_feeds(label, raw_hex, byte_len) VALUES (?,?,?)",
            (label, raw.hex(), len(raw)),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def half_tooth_view(half: HalfTooth | None) -> dict[str, Any] | None:
    """半齿的对外形状 —— 只有字节事实，没有齿号/刀序/齿名。"""
    if half is None:
        return None
    return {
        "quarantined": True,
        "reason_code": "boundary_break",
        "reason_label": "断在齿边界",
        "tooth_name": None,
        "named": False,
        "offset": half.offset,
        "seen_bytes": half.seen_bytes,
        "expected_bytes": half.expected_bytes,
        "missing_bytes": half.missing_bytes,
        "head_hex_preview": half.head_hex_preview,
    }


def outcome_summary(feed_id: int, parsed: ParseOutcome) -> dict[str, Any]:
    teeth = [
        {
            "index": t.index,
            "cut_seq": t.cut_seq,
            "tooth_no": t.tooth_no,
            "payload_decl_len": t.payload_decl_len,
            "payload_preview": t.payload[:24].decode("latin-1", errors="replace"),
            "tooth_label": label_for_tooth(t.tooth_no),
            "parity_ok": t.parity_ok,
            "offset": t.offset,
        }
        for t in parsed.teeth
    ]
    half = half_tooth_view(parsed.half_tooth)
    return {
        "feed_id": feed_id,
        "header": {
            "version": parsed.header.version if parsed.header else None,
            "block_width": parsed.header.block_width if parsed.header else None,
            "spindle_id": parsed.header.spindle_id if parsed.header else None,
            "spindle_profile": spindle_profile(parsed.header.spindle_id) if parsed.header else None,
        },
        "teeth": teeth,
        "tooth_count": len(teeth),
        "half_tooth": half,
        "half_tooth_present": half is not None,
        "half_tooth_named": False,
        "boundary": {
            "status": parsed.boundary_status,
            "offset": parsed.half_tooth.offset if parsed.half_tooth else None,
            "half_tooth": half,
        },
        "scrap_reasons": parsed.scrap_reasons,
        "trailing_garbage_len": len(parsed.trailing_garbage),
        "parse_ok": parsed.ok,
        "bookable": bool(parsed.ok and half is None),
    }


def build_trace_from_feed(feed_id: int) -> dict[str, Any]:
    conn = db.connect()
    try:
        row = conn.execute("SELECT raw_hex FROM comb_feeds WHERE id=?", (feed_id,)).fetchone()
        if not row:
            return {"ok": False, "error": "feed_missing"}
        raw = hex_to_bytes(row["raw_hex"])
        parsed = parse_comb_buffer(raw)
        summary = outcome_summary(feed_id, parsed)
        digest = stream_digest(raw)
        bookable = 1 if summary["bookable"] else 0
        conn.execute(
            "INSERT INTO cut_traces"
            "(feed_id, tooth_count, spindle_id, summary_json, preview_ok, bookable, half_tooth, boundary_status, digest) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (
                feed_id,
                len(parsed.teeth),
                summary["header"]["spindle_id"] or 0,
                json.dumps(summary, ensure_ascii=False),
                1 if parsed.ok else 0,
                bookable,
                1 if parsed.half_tooth else 0,
                parsed.boundary_status,
                digest,
            ),
        )
        trace_id = int(conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"])
        conn.commit()
        summary["trace_id"] = trace_id
        return {"ok": True, "summary": summary, "digest": digest}
    finally:
        conn.close()


def _trace_row_to_dict(r) -> dict[str, Any]:
    return {
        "id": r["id"],
        "feed_id": r["feed_id"],
        "tooth_count": r["tooth_count"],
        "spindle_id": r["spindle_id"],
        "preview_ok": bool(r["preview_ok"]),
        "bookable": bool(r["bookable"]),
        "half_tooth": bool(r["half_tooth"]),
        "boundary_status": r["boundary_status"],
        "digest": r["digest"],
        "created_at": r["created_at"],
        "summary": json.loads(r["summary_json"]),
    }


_TRACE_COLS = (
    "id, feed_id, tooth_count, spindle_id, summary_json, preview_ok, bookable, "
    "half_tooth, boundary_status, digest, created_at"
)


def list_traces(limit: int = 50) -> list[dict[str, Any]]:
    conn = db.connect()
    try:
        rows = conn.execute(
            f"SELECT {_TRACE_COLS} FROM cut_traces ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [_trace_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def trace_detail(trace_id: int) -> dict[str, Any] | None:
    conn = db.connect()
    try:
        row = conn.execute(
            f"SELECT {_TRACE_COLS} FROM cut_traces WHERE id=?", (trace_id,)
        ).fetchone()
        return _trace_row_to_dict(row) if row else None
    finally:
        conn.close()


def find_trace_by_digest(digest: str) -> dict[str, Any] | None:
    conn = db.connect()
    try:
        row = conn.execute(
            f"SELECT {_TRACE_COLS} FROM cut_traces WHERE digest=? ORDER BY id DESC LIMIT 1",
            (digest,),
        ).fetchone()
        return _trace_row_to_dict(row) if row else None
    finally:
        conn.close()
