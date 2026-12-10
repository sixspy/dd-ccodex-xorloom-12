"""梳状块投喂服务 — 解析、废块匣归档、迹落库（半齿只落草稿）。"""

from __future__ import annotations

from typing import Any

from xorloom.comb.parser import parse_comb_buffer
from xorloom.scrap import box_service
from xorloom.spindle import trace_service
from xorloom.spindle.trace_service import hex_to_bytes, store_feed, stream_digest


def ingest_hex_label(label: str, raw_hex: str) -> dict[str, Any]:
    raw = hex_to_bytes(raw_hex)
    feed_id = store_feed(label, raw)
    parsed = parse_comb_buffer(raw)
    digest = stream_digest(raw)
    if parsed.scrap_reasons:
        for reason in set(parsed.scrap_reasons):
            # 半齿的唯一归宿是废块匣草稿（下方 box_half_tooth），不重复落普通废块。
            if reason == "boundary_break" and parsed.half_tooth is not None:
                continue
            box_service.box_scrap(feed_id, reason, detail=label)
    trace = trace_service.build_trace_from_feed(feed_id)
    trace_id = trace.get("summary", {}).get("trace_id") if trace.get("ok") else None
    half_draft = None
    if parsed.half_tooth is not None:
        draft_id = box_service.box_half_tooth(feed_id, int(trace_id or 0), parsed.half_tooth, digest, parsed)
        half_draft = {"scrap_id": draft_id, "status": "draft", "reason_code": "boundary_break"}
    return {
        "feed_id": feed_id,
        "bytes": len(raw),
        "parse_ok": parsed.ok,
        "scrap_reasons": parsed.scrap_reasons,
        "half_tooth_present": parsed.half_tooth is not None,
        "half_tooth": trace.get("summary", {}).get("half_tooth") if trace.get("ok") else None,
        "half_tooth_draft": half_draft,
        "digest": digest,
        "trace": trace,
    }


def list_feeds(limit: int = 40) -> list[dict[str, Any]]:
    from xorloom import db

    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id, label, byte_len, created_at FROM comb_feeds ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
