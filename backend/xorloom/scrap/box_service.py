"""废块匣 — 解析失败与半齿边界废块归档。

半齿只许以草稿（status=draft）落在废块匣，且在正式册零增前对齐确认。
"""

from __future__ import annotations

import json
from typing import Any

from xorloom import db
from xorloom.comb.constants import SCRAP_REASON_LABELS
from xorloom.comb.parser import HalfTooth, ParseOutcome


def box_scrap(feed_id: int | None, reason_code: str, detail: str | None = None) -> int:
    conn = db.connect()
    try:
        cur = conn.execute(
            "INSERT INTO scrap_blocks(feed_id, reason_code, detail, status) VALUES (?,?,?, 'boxed')",
            (feed_id, reason_code, detail),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def box_half_tooth(feed_id: int, trace_id: int, half: HalfTooth, digest: str | None, parsed: ParseOutcome) -> int:
    """半齿入废块匣草稿 — 幂等（同一 digest 只有一份边界草稿）。"""
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT raw_hex FROM comb_feeds WHERE id=?", (feed_id,)
        ).fetchone()
        raw = row["raw_hex"] if row else ""
        head = raw[half.offset * 2 : half.offset * 2 + min(32, len(raw))] if raw else ""
        extra = {
            "header": {
                "version": parsed.header.version if parsed.header else None,
                "block_width": parsed.header.block_width if parsed.header else None,
                "spindle_id": parsed.header.spindle_id if parsed.header else None,
            },
            "teeth_before_break": [t.tooth_no for t in parsed.teeth],
            "promotable": False,
            "head_hex": head,
        }
        detail = json.dumps(extra, ensure_ascii=False)
        existing = None
        if digest:
            existing = conn.execute(
                "SELECT id FROM scrap_blocks WHERE digest=? AND reason_code='boundary_break'",
                (digest,),
            ).fetchone()
        if existing:
            return int(existing["id"])
        cur = conn.execute(
            "INSERT INTO scrap_blocks"
            "(feed_id, reason_code, detail, status, digest, trace_id, start_offset, seen_bytes, expected_bytes) "
            "VALUES (?,?,?, 'draft',?,?,?,?,?)",
            (
                feed_id,
                "boundary_break",
                detail,
                digest,
                trace_id,
                half.offset,
                half.seen_bytes,
                half.expected_bytes,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def find_half_draft(digest: str) -> dict[str, Any] | None:
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT * FROM scrap_blocks WHERE digest=? AND reason_code='boundary_break'",
            (digest,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def mark_draft_aligned(scrap_id: int) -> dict[str, Any] | None:
    conn = db.connect()
    try:
        conn.execute(
            "UPDATE scrap_blocks SET status='aligned', aligned_at=datetime('now') "
            "WHERE id=? AND reason_code='boundary_break' AND status='draft'",
            (scrap_id,),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM scrap_blocks WHERE id=?", (scrap_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _scrap_item(r) -> dict[str, Any]:
    item = dict(r)
    item["reason_label"] = SCRAP_REASON_LABELS.get(r["reason_code"], r["reason_code"])
    item["half_tooth"] = r["reason_code"] == "boundary_break" and bool(r["digest"])
    item["tooth_name"] = None
    item["named"] = False
    if r["reason_code"] == "boundary_break":
        item["status"] = r["status"] or "boxed"
        item["seen_bytes"] = r["seen_bytes"]
        item["expected_bytes"] = r["expected_bytes"]
        item["missing_bytes"] = (
            (r["expected_bytes"] or 0) - (r["seen_bytes"] or 0)
            if r["expected_bytes"] is not None and r["seen_bytes"] is not None
            else None
        )
        item["start_offset"] = r["start_offset"]
        item["digest"] = r["digest"]
    return item


def list_scrap(limit: int = 80) -> list[dict[str, Any]]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id, feed_id, reason_code, detail, boxed_at, status, digest, trace_id, "
            "start_offset, seen_bytes, expected_bytes, aligned_at "
            "FROM scrap_blocks ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [_scrap_item(r) for r in rows]
    finally:
        conn.close()


def scrap_stats() -> dict[str, int]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT reason_code, COUNT(*) AS cnt FROM scrap_blocks GROUP BY reason_code"
        ).fetchall()
        return {r["reason_code"]: r["cnt"] for r in rows}
    finally:
        conn.close()
