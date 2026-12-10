"""整齿入册闸 — 断在齿边界禁半齿入册；双织机争用只留一册。

入册键（booking_key）＝ 流摘要 + 册号，唯一索引把并发争用压成一行：
两台织机同时把同一半齿送入册，只有一台拿到 ok，另一台拿 loom_contention。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from xorloom import db
from xorloom.comb.parser import parse_comb_buffer
from xorloom.scrap import box_service
from xorloom.spindle.trace_service import hex_to_bytes, outcome_summary, stream_digest


class BookingError(Exception):
    def __init__(self, reason: str, **extra: Any) -> None:
        super().__init__(reason)
        self.reason = reason
        self.extra = extra


def inspect_raw(raw: bytes) -> dict[str, Any]:
    """仅解析字节，不落库 —— 供预览/重放同一判据使用。"""
    return {"parsed": parse_comb_buffer(raw), "digest": stream_digest(raw)}


def _load_trace(conn: sqlite3.Connection, trace_id: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT id, feed_id, tooth_count, spindle_id, summary_json, preview_ok, bookable, "
        "half_tooth, boundary_status, digest FROM cut_traces WHERE id=?",
        (trace_id,),
    ).fetchone()
    if not row:
        raise BookingError("trace_missing")
    return dict(row)


def _booking_key(digest: str, book_no: str) -> str:
    return f"{digest}:{book_no.strip()}"


def _existing_by_key(conn: sqlite3.Connection, key: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, trace_id, book_no, version, status, promoted_at, feed_digest "
        "FROM formal_cuts WHERE booking_key=?",
        (key,),
    ).fetchone()
    return dict(row) if row else None


def _existing_booked_by_digest(conn: sqlite3.Connection, digest: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, trace_id, book_no, version, status, promoted_at, feed_digest "
        "FROM formal_cuts "
        "WHERE (feed_digest=? OR source_digest=?) AND status IN ('booked','aligned') "
        "ORDER BY id LIMIT 1",
        (digest, digest),
    ).fetchone()
    return dict(row) if row else None


def _contended(existing: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": True,
        "formal_id": existing["id"],
        "status": existing["status"],
        "idempotent": True,
        "loom_contention": True,
        "formal_mutated": False,
    }


def propose_book(trace_id: int, book_no: str, version: int) -> dict[str, Any]:
    """晋升正式册入口。

    - 迹带半齿 / 预览非绿 / 不可入册 → 拒绝，正式册零增。
    - 同一 booking_key 再次请求 → 幂等返回既有一行（用同一个 id，不追加第二行）。
    - 双织机并发同 digest → 唯一索引只放行一行，另一方走 loom_contention。
    """
    conn = db.connect()
    try:
        try:
            trace = _load_trace(conn, trace_id)
        except BookingError as e:
            return {"ok": False, "error": e.reason, "status": "pending"}
        summary = json.loads(trace["summary_json"])
        digest = trace["digest"]
        if not digest:
            digest = stream_digest(str(summary).encode("utf-8"))
        key = _booking_key(digest, book_no)

        if trace["half_tooth"] or trace["boundary_status"] == "half_tooth":
            return {
                "ok": False,
                "error": "half_tooth_not_bookable",
                "status": "pending",
                "formal_mutated": False,
                "half_tooth": summary.get("half_tooth"),
            }
        if not trace["preview_ok"]:
            return {
                "ok": False,
                "error": "preview_not_green",
                "status": "pending",
                "formal_mutated": False,
            }
        if not trace["bookable"]:
            return {"ok": False, "error": "not_bookable", "status": "pending", "formal_mutated": False}

        existing = _existing_by_key(conn, key)
        if existing:
            return _contended(existing)
        existing = _existing_booked_by_digest(conn, digest)
        if existing:
            # 同一流转已入册（哪怕换了册号）—— 只留一行结局。
            return _contended(existing)

        try:
            conn.execute(
                "INSERT INTO formal_cuts"
                "(trace_id, book_no, version, status, booking_key, feed_digest, meta_json) "
                "VALUES (?,?,?, 'booked', ?,?,?)",
                (
                    trace_id,
                    book_no.strip(),
                    version,
                    key,
                    digest,
                    json.dumps(
                        {
                            "tooth_count": trace["tooth_count"],
                            "spindle_id": trace["spindle_id"],
                            "source": "propose",
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            existing = _existing_by_key(conn, key) or _existing_booked_by_digest(conn, digest)
            if existing:
                return _contended(existing)
            raise
        formal_id = int(conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"])
        return {
            "ok": True,
            "formal_id": formal_id,
            "status": "booked",
            "idempotent": False,
            "loom_contention": False,
            "formal_mutated": True,
        }
    finally:
        conn.close()


def commit_boundary_aligned(
    digest: str,
    book_no: str,
    version: int = 2,
    tail_hex: str | None = None,
    completed_hex: str | None = None,
) -> dict[str, Any]:
    """乙路径：边界对齐确认后，一次入账完整齿；半齿草稿标记已对齐，半齿绝不晋升。

    对齐确认需要「补全字节」（tail_hex，接在原始投喂之后）或「完整流」（completed_hex，
    必须以原始字节为前缀）。只接受字节证据，从不把半齿本身晋升为正式齿。
    """
    conn = db.connect()
    try:
        draft = conn.execute(
            "SELECT * FROM scrap_blocks WHERE digest=? AND reason_code='boundary_break'",
            (digest,),
        ).fetchone()
        if not draft:
            return {"ok": False, "error": "no_half_tooth_draft"}
        if draft["status"] != "draft":
            booked = _existing_booked_by_digest(conn, digest)
            return {
                "ok": True,
                "status": booked["status"] if booked else "aligned",
                "formal_id": booked["id"] if booked else None,
                "idempotent": True,
                "formal_mutated": False,
                "half_tooth_promoted": False,
            }
        feed_row = conn.execute(
            "SELECT raw_hex FROM comb_feeds WHERE id=?", (draft["feed_id"],)
        ).fetchone()
        if not feed_row:
            return {"ok": False, "error": "feed_missing"}
        if not (tail_hex or completed_hex):
            return {"ok": False, "error": "alignment_proof_required", "status": "draft"}

        raw = hex_to_bytes(feed_row["raw_hex"])
        if stream_digest(raw) != digest:
            return {"ok": False, "error": "digest_mismatch"}
        if completed_hex:
            completed = hex_to_bytes(completed_hex)
            if not completed.startswith(raw):
                # 调用方给的是「补全字节」而非「完整流」时自动归一。
                completed = raw + completed
        elif tail_hex:
            completed = raw + hex_to_bytes(tail_hex)
        else:
            completed = raw

        parsed = parse_comb_buffer(completed)
        if parsed.half_tooth is not None:
            return {"ok": False, "error": "still_boundary_broken", "status": "draft"}
        if not parsed.ok:
            return {"ok": False, "error": "preview_not_green", "scrap_reasons": parsed.scrap_reasons}

        completed_digest = stream_digest(completed)
        # 已有按补全流入账的行 → 幂等，不追加第二行。
        already = _existing_booked_by_digest(conn, completed_digest) or _existing_booked_by_digest(
            conn, digest
        )
        if already:
            box_service.mark_draft_aligned(int(draft["id"]))
            return {
                "ok": True,
                "status": already["status"],
                "formal_id": already["id"],
                "idempotent": True,
                "formal_mutated": False,
                "half_tooth_promoted": False,
            }

        summary = outcome_summary(int(draft["feed_id"]), parsed)
        key = _booking_key(digest, book_no)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO cut_traces"
                "(feed_id, tooth_count, spindle_id, summary_json, preview_ok, bookable, half_tooth, "
                "boundary_status, digest) VALUES (?,?,?,?,1,1,0,'aligned',?)",
                (
                    draft["feed_id"],
                    len(parsed.teeth),
                    parsed.header.spindle_id if parsed.header else 0,
                    json.dumps(summary, ensure_ascii=False),
                    completed_digest,
                ),
            )
            trace_id = int(conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"])
            conn.execute(
                "INSERT INTO formal_cuts"
                "(trace_id, book_no, version, status, promoted_at, booking_key, feed_digest, "
                "source_digest, meta_json) "
                "VALUES (?,?,?, 'aligned', datetime('now'), ?,?,?,?)",
                (
                    trace_id,
                    book_no.strip(),
                    version,
                    key,
                    completed_digest,
                    digest,
                    json.dumps(
                        {"source": "boundary_align", "scrap_id": draft["id"], "half_teeth_promoted": 0},
                        ensure_ascii=False,
                    ),
                ),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            booked = _existing_booked_by_digest(conn, completed_digest) or _existing_booked_by_digest(
                conn, digest
            )
            box_service.mark_draft_aligned(int(draft["id"]))
            return {
                "ok": True,
                "status": booked["status"] if booked else "aligned",
                "formal_id": booked["id"] if booked else None,
                "idempotent": True,
                "formal_mutated": False,
                "half_tooth_promoted": False,
            }
        formal_id = int(conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"])
    finally:
        conn.close()

    box_service.mark_draft_aligned(int(draft["id"]))
    return {
        "ok": True,
        "status": "aligned",
        "formal_id": formal_id,
        "scrap_id": draft["id"],
        "tooth_count": len(parsed.teeth),
        "half_tooth_promoted": False,
        "formal_mutated": True,
    }


def list_formal_books(limit: int = 100) -> list[dict[str, Any]]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id, trace_id, book_no, version, status, promoted_at FROM formal_cuts "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def formal_row_count() -> int:
    conn = db.connect()
    try:
        return int(conn.execute("SELECT COUNT(*) AS c FROM formal_cuts").fetchone()["c"])
    finally:
        conn.close()


def book_with_trace(formal_id: int) -> dict[str, Any] | None:
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT f.id, f.trace_id, f.book_no, f.version, f.status, f.promoted_at, t.summary_json "
            "FROM formal_cuts f LEFT JOIN cut_traces t ON t.id=f.trace_id WHERE f.id=?",
            (formal_id,),
        ).fetchone()
        if not row:
            return None
        data = dict(row)
        if row["summary_json"]:
            data["trace_summary"] = json.loads(row["summary_json"])
        data.pop("summary_json", None)
        return data
    finally:
        conn.close()
