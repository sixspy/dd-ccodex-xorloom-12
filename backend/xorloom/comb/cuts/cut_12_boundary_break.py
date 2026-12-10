"""第十五刀之第 12 刀：流式断在齿边界禁半齿入册。

诊断与主线解析同源（comb.parser.classify_tail）；POST 仍只记 pending，绝不写正式册。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from xorloom.comb.parser import parse_comb_buffer
from xorloom.comb.stream_validator import full_scan
from xorloom.cut_registry import cut_meta, record_pending
from xorloom.spindle.trace_service import hex_to_bytes, outcome_summary, stream_digest

router = APIRouter(tags=["cuts"])


class CutPayload(BaseModel):
    sample_hex: str | None = Field(default=None, description="可选样例十六进制流")
    note: str | None = None
    loom_id: int | None = None
    buffer_cap: int | None = None


@router.get("/api/cuts/12/info")
def cut_info() -> dict[str, Any]:
    meta = cut_meta(12)
    return {"cut": meta, "status": "pending", "writes_formal": False}


def diagnose_buffer(buf: bytes) -> dict[str, Any]:
    """离线诊断钩 —— 半齿只报字节事实，不具名，不可入册。"""
    out: dict[str, Any] = {
        "cut_no": 12,
        "code": "boundary_break",
        "byte_len": len(buf),
        "pending_only": True,
        "half_tooth_present": False,
        "half_tooth": None,
        "bookable": False,
        "scrap_reasons": [],
        "scan_findings": [],
    }
    try:
        parsed = parse_comb_buffer(bytes(buf))
    except Exception:
        return out
    summary = outcome_summary(0, parsed)
    out.update(
        {
            "half_tooth_present": parsed.half_tooth is not None,
            "half_tooth": summary["half_tooth"],
            "boundary_status": parsed.boundary_status,
            "bookable": summary["bookable"],
            "teeth": [t.tooth_no for t in parsed.teeth],
            "scrap_reasons": parsed.scrap_reasons,
            "digest": stream_digest(bytes(buf)),
        }
    )
    try:
        out["scan_findings"] = [f.code for f in full_scan(bytes(buf)).findings]
    except Exception:
        pass
    return out


@router.post("/api/cuts/12/run")
def cut_run(body: CutPayload) -> dict[str, Any]:
    run_id = record_pending(12, body.model_dump())
    meta = cut_meta(12) or {}
    diagnosis = None
    if body.sample_hex:
        try:
            diagnosis = diagnose_buffer(hex_to_bytes(body.sample_hex))
        except Exception:
            diagnosis = {"error": "bad_hex"}
    return {
        "status": "pending",
        "run_id": run_id,
        "cut_no": 12,
        "code": meta.get("code"),
        "title": meta.get("title"),
        "formal_mutated": False,
        "hint": "流式断在齿边界禁半齿入册",
        "diagnosis": diagnosis,
    }
