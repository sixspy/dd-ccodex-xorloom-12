"""主线：定长梳状块 + 异或校验带解析。

断在齿边界的半齿绝不生成 ToothRecord（无齿名、不进入 teeth 列表），
只以 HalfTooth 边界事实 + boundary_break 废因暴露；入册闸据此拒绝。
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

from xorloom.comb.constants import (
    COMB_MAGIC,
    HEADER_FIXED_WIDTH,
    MAX_TOOTH_INDEX,
    REGISTERED_BLACKBOX_VERSIONS,
    TOOTH_MAGIC,
)
from xorloom.comb.width import WidthCursor, read_block_width_be, validate_block_width
from xorloom.comb.xor_lane import diagnose_xor_lane, verify_record_parity

BOUNDARY_CLEAN = "clean"
BOUNDARY_HALF_TOOTH = "half_tooth"
BOUNDARY_TRAILING_GARBAGE = "trailing_garbage"
BOUNDARY_INVALID_HEADER = "invalid_header"
BOUNDARY_ALIGNED = "aligned"


@dataclass(slots=True)
class CombHeader:
    version: int
    block_width: int
    spindle_id: int
    raw: bytes


@dataclass(slots=True)
class ToothRecord:
    index: int
    cut_seq: int
    tooth_no: int
    payload_decl_len: int
    payload: bytes
    parity_ok: bool
    offset: int


@dataclass(slots=True)
class HalfTooth:
    """断裂在齿边界处的半齿 —— 只记录字节事实，不给齿名。

    tooth_no / cut_seq 字段即使可读也不外露：半齿不该有名字。
    """

    offset: int
    seen_bytes: int
    expected_bytes: int
    head_hex_preview: str
    magic_ok: bool = True

    @property
    def missing_bytes(self) -> int:
        return max(0, self.expected_bytes - self.seen_bytes)


@dataclass(slots=True)
class ParseOutcome:
    ok: bool
    header: CombHeader | None = None
    teeth: list[ToothRecord] = field(default_factory=list)
    scrap_reasons: list[str] = field(default_factory=list)
    trailing_garbage: bytes = b""
    messages: list[str] = field(default_factory=list)
    half_tooth: HalfTooth | None = None
    boundary_status: str = BOUNDARY_CLEAN

    @property
    def has_half_tooth(self) -> bool:
        return self.half_tooth is not None


def parse_comb_header(buf: bytes, endian: str = "big") -> tuple[CombHeader | None, str | None]:
    if len(buf) < HEADER_FIXED_WIDTH:
        return None, "header_short"
    raw = buf[:HEADER_FIXED_WIDTH]
    if raw[:4] != COMB_MAGIC:
        return None, "bad_comb_magic"
    if not verify_record_parity(raw):
        return None, "header_xor_fail"
    ver = struct.unpack(">H", raw[4:6])[0]
    if ver not in REGISTERED_BLACKBOX_VERSIONS:
        return None, "version_unregistered"
    width = read_block_width_be(raw, endian=endian)
    ok, reason = validate_block_width(width, buffer_cap=len(buf))
    if not ok:
        return None, reason
    spindle_id = struct.unpack(">I", raw[8:12])[0]
    return CombHeader(version=ver, block_width=width, spindle_id=spindle_id, raw=raw), None


def parse_tooth_record(record: bytes, block_width: int, index: int, offset: int) -> ToothRecord | None:
    if len(record) < block_width:
        return None
    body = record[:block_width]
    parity_ok = verify_record_parity(body)
    if body[:4] != TOOTH_MAGIC:
        return None
    cut_seq, tooth_no, payload_decl = struct.unpack(">HHH", body[4:10])
    payload_end = block_width - 1
    payload = body[10:payload_end]
    return ToothRecord(
        index=index,
        cut_seq=cut_seq,
        tooth_no=tooth_no,
        payload_decl_len=payload_decl,
        payload=payload[: min(len(payload), payload_decl)],
        parity_ok=parity_ok,
        offset=offset,
    )


def looks_like_tooth_prefix(tail: bytes) -> bool:
    """尾段是否是截断的 TOTH 记录（哪怕只留下 'T' / 'TO' 等前缀）。"""
    if not tail:
        return False
    head = tail[: len(TOOTH_MAGIC)]
    return TOOTH_MAGIC.startswith(head)


def classify_tail(tail: bytes, block_width: int) -> HalfTooth | None:
    """尾段不足一条记录且带 TOTH 前缀 → 半齿；否则是尾随垃圾。"""
    if not tail or len(tail) >= block_width:
        return None
    if not looks_like_tooth_prefix(tail):
        return None
    return HalfTooth(
        offset=0,
        seen_bytes=len(tail),
        expected_bytes=block_width,
        head_hex_preview=tail[:16].hex(),
        magic_ok=True,
    )


def parse_comb_buffer(buf: bytes, endian: str = "big") -> ParseOutcome:
    out = ParseOutcome(ok=False)
    header, err = parse_comb_header(buf, endian=endian)
    if err:
        out.scrap_reasons.append(err)
        out.messages.append(f"header_error:{err}")
        out.boundary_status = BOUNDARY_INVALID_HEADER
        return out
    assert header is not None
    out.header = header
    cursor = WidthCursor(offset=HEADER_FIXED_WIDTH, block_width=header.block_width, total_bytes=len(buf))
    idx = 0
    seen_teeth: set[int] = set()
    while cursor.can_read_record():
        start = cursor.offset
        chunk = buf[start : start + header.block_width]
        tooth = parse_tooth_record(chunk, header.block_width, idx, start)
        if tooth is None:
            out.scrap_reasons.append("invalid_tooth_magic")
            break
        if not tooth.parity_ok:
            diag = diagnose_xor_lane(chunk)
            out.scrap_reasons.append("xor_mismatch")
            out.messages.append(f"xor_at_{diag.lane_index}")
        if tooth.tooth_no > MAX_TOOTH_INDEX:
            out.scrap_reasons.append("tooth_oob")
        if tooth.tooth_no in seen_teeth:
            out.scrap_reasons.append("tooth_overlap")
        seen_teeth.add(tooth.tooth_no)
        if tooth.payload_decl_len > len(tooth.payload):
            out.scrap_reasons.append("padding_lie")
        out.teeth.append(tooth)
        cursor.advance_one_record()
        idx += 1

    tail_start = cursor.offset
    tail = buf[tail_start:]
    if tail:
        half = classify_tail(tail, header.block_width)
        if half is not None:
            half.offset = tail_start
            out.half_tooth = half
            out.boundary_status = BOUNDARY_HALF_TOOTH
            out.scrap_reasons.append("boundary_break")
            out.messages.append(
                f"half_tooth_at:{tail_start}:seen={half.seen_bytes}:expected={half.expected_bytes}"
            )
        else:
            out.trailing_garbage = tail
            out.boundary_status = BOUNDARY_TRAILING_GARBAGE
            out.scrap_reasons.append("trailing_garbage")
    else:
        out.boundary_status = BOUNDARY_CLEAN

    out.ok = len(out.scrap_reasons) == 0 and len(out.teeth) > 0
    return out


def build_header_bytes(version: int, block_width: int, spindle_id: int) -> bytes:
    from xorloom.comb.xor_lane import compute_lane_parity

    raw = bytearray(HEADER_FIXED_WIDTH)
    raw[0:4] = COMB_MAGIC
    struct.pack_into(">H", raw, 4, version)
    struct.pack_into(">H", raw, 6, block_width)
    struct.pack_into(">I", raw, 8, spindle_id)
    raw[31] = compute_lane_parity(bytes(raw[:31]))
    return bytes(raw)


def build_tooth_record(
    block_width: int,
    cut_seq: int,
    tooth_no: int,
    payload: bytes,
) -> bytes:
    from xorloom.comb.xor_lane import compute_lane_parity

    raw = bytearray(block_width)
    raw[0:4] = TOOTH_MAGIC
    decl = min(len(payload), block_width - 11)
    struct.pack_into(">H", raw, 4, cut_seq)
    struct.pack_into(">H", raw, 6, tooth_no)
    struct.pack_into(">H", raw, 8, decl)
    raw[10 : 10 + decl] = payload[:decl]
    raw[block_width - 1] = compute_lane_parity(bytes(raw[: block_width - 1]))
    return bytes(raw)
