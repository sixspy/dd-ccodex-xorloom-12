"""REST 聚合路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from xorloom import auth
from xorloom.comb.parser import parse_comb_buffer
from xorloom.cut_registry import list_cuts
from xorloom.heatperf import thermal_service
from xorloom.loom import buffer_lock, feed_service, weave_log
from xorloom.scrap import box_service, reason_catalog
from xorloom.spindle import formal_book, trace_service, version_gate
from xorloom.spindle.trace_service import hex_to_bytes, stream_digest

router = APIRouter()


def require_user(x_xorloom_token: str | None = Header(default=None, alias=auth.TOKEN_HEADER)):
    user = auth.user_from_token(x_xorloom_token)
    if not user:
        raise HTTPException(status_code=401, detail="未登录")
    return user


class LoginBody(BaseModel):
    username: str
    password: str


@router.post("/api/auth/login")
def login(body: LoginBody) -> dict[str, Any]:
    user = auth.authenticate(body.username, body.password)
    if not user:
        raise HTTPException(status_code=403, detail="账号或口令错误")
    token = auth.issue_token(user.username)
    return {"token": token, "display_name": user.display_name}


@router.get("/api/auth/me")
def me(user=Depends(require_user)) -> dict[str, Any]:
    return {"username": user.username, "display_name": user.display_name}


class FeedBody(BaseModel):
    label: str = Field(min_length=1)
    raw_hex: str = Field(min_length=2)


@router.post("/api/loom/feed")
def loom_feed(body: FeedBody, user=Depends(require_user)) -> dict[str, Any]:
    return feed_service.ingest_hex_label(body.label, body.raw_hex)


@router.get("/api/loom/feeds")
def loom_feeds(user=Depends(require_user)) -> list[dict[str, Any]]:
    return feed_service.list_feeds()


@router.get("/api/spindle/traces")
def traces(user=Depends(require_user)) -> list[dict[str, Any]]:
    return trace_service.list_traces()


@router.get("/api/spindle/traces/{trace_id}")
def trace_one(trace_id: int, user=Depends(require_user)) -> dict[str, Any]:
    row = trace_service.trace_detail(trace_id)
    if not row:
        raise HTTPException(status_code=404, detail="迹不存在")
    return row


@router.get("/api/spindle/formal/count")
def formal_count(user=Depends(require_user)) -> dict[str, Any]:
    return {"count": formal_book.formal_row_count()}


class FormalBody(BaseModel):
    trace_id: int
    book_no: str
    version: int = 2


@router.post("/api/spindle/formal/propose")
def formal_propose(body: FormalBody, user=Depends(require_user)) -> dict[str, Any]:
    return formal_book.propose_book(body.trace_id, body.book_no, body.version)


@router.get("/api/spindle/formal")
def formal_list(user=Depends(require_user)) -> list[dict[str, Any]]:
    return formal_book.list_formal_books()


class AlignBody(BaseModel):
    digest: str
    book_no: str
    version: int = 2
    tail_hex: str | None = Field(default=None, description="接在原始投喂之后的补全字节")
    completed_hex: str | None = Field(default=None, description="以原始字节为前缀的完整流")


@router.post("/api/spindle/boundary/align")
def boundary_align(body: AlignBody, user=Depends(require_user)) -> dict[str, Any]:
    return formal_book.commit_boundary_aligned(
        body.digest, body.book_no, body.version, body.tail_hex, body.completed_hex
    )


class ReplayBody(BaseModel):
    raw_hex: str
    rounds: int = Field(default=1, ge=1, le=50)


@router.post("/api/spindle/boundary/replay")
def boundary_replay(body: ReplayBody, user=Depends(require_user)) -> dict[str, Any]:
    """边界切断重放：结果只由字节决定（无状态、无时钟）；轮数仅用于压延迟。

    无论重放多少次，half_tooth 都保持缺席齿名、不可入册，功能上不产生正式行。
    """
    raw = hex_to_bytes(body.raw_hex)
    results: list[dict[str, Any]] = []
    for _ in range(body.rounds):
        results.append(trace_service.outcome_summary(0, parse_comb_buffer(raw)))
    last = results[-1]
    # 稳定性自检：多轮结果的 bookable / half_tooth / scrap 必须逐轮一致。
    stable = all(
        (
            r["bookable"] == last["bookable"]
            and r["half_tooth_present"] == last["half_tooth_present"]
            and r["scrap_reasons"] == last["scrap_reasons"]
        )
        for r in results
    )
    return {
        "digest": stream_digest(raw),
        "bytes": len(raw),
        "rounds": body.rounds,
        "stable": stable,
        "half_tooth": last["half_tooth"],
        "half_tooth_present": last["half_tooth_present"],
        "bookable": last["bookable"],
        "scrap_reasons": last["scrap_reasons"],
        "boundary": last["boundary"],
        "teeth": last["teeth"],
        "tooth_count": last["tooth_count"],
        "formal_mutated": False,
    }


@router.get("/api/scrap/box")
def scrap_list(user=Depends(require_user)) -> list[dict[str, Any]]:
    return box_service.list_scrap()


@router.get("/api/scrap/reasons")
def scrap_reasons(user=Depends(require_user)) -> list[dict[str, Any]]:
    return reason_catalog.merged_reason_table()


@router.get("/api/heat/board")
def heat_board(user=Depends(require_user)) -> list[dict[str, Any]]:
    return thermal_service.board_rows()


class HeatSampleBody(BaseModel):
    loom_id: int
    mem_kb: int
    threshold_kb: int = 1024
    chunk_hex: list[str] = Field(default_factory=list)


@router.post("/api/heat/sample")
def heat_sample(body: HeatSampleBody, user=Depends(require_user)) -> dict[str, Any]:
    chunks = [bytes.fromhex(h) for h in body.chunk_hex if h]
    return thermal_service.sample_memory(body.loom_id, body.mem_kb, body.threshold_kb, chunks)


@router.get("/api/versions")
def versions(user=Depends(require_user)) -> list[dict[str, Any]]:
    return version_gate.registered_versions()


@router.get("/api/cuts")
def cuts_catalog(user=Depends(require_user)) -> list[dict[str, Any]]:
    return list_cuts()


class LeaseBody(BaseModel):
    token: str
    loom_id: int
    holder: str


@router.post("/api/loom/buffer/acquire")
def buffer_acquire(body: LeaseBody, user=Depends(require_user)) -> dict[str, Any]:
    ok, reason = buffer_lock.registry.try_acquire(body.token, body.loom_id, body.holder)
    return {"ok": ok, "reason": reason, "leases": buffer_lock.registry.snapshot()}


@router.get("/api/loom/sessions")
def loom_sessions(user=Depends(require_user)) -> list[dict[str, Any]]:
    return buffer_lock.active_loom_sessions()


@router.get("/api/loom/weave-logs")
def weave_logs(user=Depends(require_user), loom_id: int | None = None) -> list[dict[str, Any]]:
    return weave_log.list_logs(loom_id=loom_id)


@router.get("/api/dev/sample")
def dev_sample(kind: str = "boundary") -> dict[str, Any]:
    """无鉴权样例流 — 仅供演示页「载入断齿边界样例」按钮（不写库、不读库）。"""
    from xorloom.comb.parser import build_header_bytes, build_tooth_record

    bw = 48
    header = build_header_bytes(2, bw, 9011)
    t1 = build_tooth_record(bw, 1, 3, b"G01X12.5")
    t2 = build_tooth_record(bw, 2, 4, b"G02Y8.0")
    if kind == "clean":
        return {"kind": kind, "hex": (header + t1 + t2).hex()}
    if kind == "halves":
        half = len(t2) // 2
        return {"kind": kind, "hex": (header + t1 + t2[:half]).hex(), "tail_hex": t2[half:].hex()}
    half = len(t2) // 2
    return {"kind": "boundary", "hex": (header + t1 + t2[:half]).hex(), "tail_hex": t2[half:].hex()}
