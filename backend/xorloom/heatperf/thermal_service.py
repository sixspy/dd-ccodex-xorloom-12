"""温升内存板 — XOR _lane _digest 与齐套绿（半齿禁标齐套绿）。

温升内存板与齿边界面同源：任何一次采样若携带半齿，就不许标齐套绿，
哪怕 mem_kb 低于阈值。半齿的真值来自解析器 classify_tail，别处不另判。
"""

from __future__ import annotations

from typing import Any

from xorloom import db
from xorloom.comb.parser import parse_comb_buffer
from xorloom.comb.xor_lane import xor_lane_over_buffer


def _half_from_chunks(chunks: list[bytes]) -> tuple[int, str | None, bytes]:
    """把多段缓冲按投喂顺序拼接后判断是否带半齿；失败则按段各自判断。"""
    if not chunks:
        return 0, None, b""
    joined = b"".join(chunks)
    parsed = parse_comb_buffer(joined)
    if parsed.half_tooth is not None:
        return 1, "boundary_break", joined
    for ch in chunks:
        p = parse_comb_buffer(ch)
        if p.half_tooth is not None:
            return 1, "boundary_break", joined
    return 0, None, joined


def sample_memory(loom_id: int, mem_kb: int, threshold_kb: int, chunks: list[bytes]) -> dict[str, Any]:
    digest = xor_lane_over_buffer(chunks)
    half_tooth, boundary_code, _joined = _half_from_chunks(chunks)
    under_threshold = mem_kb <= threshold_kb
    # 半齿在册 → 无论内存是否越阈，都不许齐套绿。
    kit_green = 1 if (under_threshold and not half_tooth) else 0
    conn = db.connect()
    try:
        cur = conn.execute(
            "INSERT INTO thermal_samples"
            "(loom_id, mem_kb, threshold_kb, xor_digest_hex, kit_green, half_tooth, boundary_code) "
            "VALUES (?,?,?,?,?,?,?)",
            (loom_id, mem_kb, threshold_kb, digest.hex(), kit_green, half_tooth, boundary_code),
        )
        conn.commit()
        return {
            "id": cur.lastrowid,
            "loom_id": loom_id,
            "mem_kb": mem_kb,
            "threshold_kb": threshold_kb,
            "under_threshold": under_threshold,
            "half_tooth": bool(half_tooth),
            "boundary_code": boundary_code,
            "kit_green": bool(kit_green),
            "xor_digest_hex": digest.hex(),
        }
    finally:
        conn.close()


def board_rows(limit: int = 60) -> list[dict[str, Any]]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id, loom_id, mem_kb, threshold_kb, xor_digest_hex, kit_green, half_tooth, "
            "boundary_code, sampled_at FROM thermal_samples ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["kit_green"] = bool(r["kit_green"])
            item["half_tooth"] = bool(r["half_tooth"])
            out.append(item)
        return out
    finally:
        conn.close()


def latest_kit_status(loom_id: int) -> dict[str, Any] | None:
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT mem_kb, threshold_kb, kit_green, half_tooth, sampled_at FROM thermal_samples "
            "WHERE loom_id=? ORDER BY id DESC LIMIT 1",
            (loom_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()
