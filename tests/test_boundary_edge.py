"""边界断裂与半齿入册回归测试 — 编号 xorloom-12。

覆盖三面同源：齿边界断点面（parser/validator）、半齿预览面（trace/feed）、
整齿入册面（formal/count/scrap/thermal/争用/重放）。
"""

from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from xorloom import db, seed
from xorloom.app import create_app
from xorloom.comb.parser import build_header_bytes, build_tooth_record, parse_comb_buffer
from xorloom.comb.stream_validator import full_scan


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("XORLOOM_DB", str(tmp_path / "edge.sqlite"))
    db.init_schema()
    seed.bootstrap_database()
    return TestClient(create_app())


def _login(client) -> str:
    r = client.post("/api/auth/login", json={"username": "loom01", "password": "loom01"})
    assert r.status_code == 200
    return r.json()["token"]


def _streams():
    bw = 48
    header = build_header_bytes(2, bw, 9011)
    t1 = build_tooth_record(bw, 1, 3, b"G01X12.5")
    t2 = build_tooth_record(bw, 2, 4, b"G02Y8.0")
    return header + t1 + t2[: len(t2) // 2], header + t1 + t2, t2[len(t2) // 2 :]


def _feed(client, token, raw: bytes, label="LOOM-EDGE-2") -> dict:
    r = client.post(
        "/api/loom/feed",
        headers={"X-Xorloom-Token": token},
        json={"label": label, "raw_hex": raw.hex()},
    )
    assert r.status_code == 200
    return r.json()


def _count(client, token) -> int:
    return client.get("/api/spindle/formal/count", headers={"X-Xorloom-Token": token}).json()["count"]


# --- 齿边界断点面 ---------------------------------------------------------


def test_parser_does_not_name_half_tooth():
    edge, _, _ = _streams()
    parsed = parse_comb_buffer(edge)
    assert parsed.half_tooth is not None
    assert parsed.boundary_status == "half_tooth"
    assert "boundary_break" in parsed.scrap_reasons
    # 半齿绝不生成 ToothRecord，齿名缺席。
    assert all(t.index < len(parsed.teeth) for t in parsed.teeth)
    assert len(parsed.teeth) == 1
    assert parsed.half_tooth.seen_bytes == 24
    assert parsed.half_tooth.expected_bytes == 48


def test_validator_flags_boundary_break_but_not_trailing_garbage():
    edge, complete, _ = _streams()
    codes = {f.code for f in full_scan(edge).findings}
    assert "boundary_break" in codes
    assert "trailing_garbage" not in codes
    assert {f.code for f in full_scan(complete).findings} == set()


def test_trailing_garbage_is_not_half_tooth():
    bw = 48
    header = build_header_bytes(2, bw, 9011)
    tooth = build_tooth_record(bw, 1, 3, b"x")
    parsed = parse_comb_buffer(header + tooth + b"\xde\xad\xbe\xef")
    assert parsed.half_tooth is None
    assert "boundary_break" not in parsed.scrap_reasons
    assert "trailing_garbage" in parsed.scrap_reasons


# --- 半齿预览面 ---------------------------------------------------------


def test_preview_half_tooth_has_no_name(client):
    token = _login(client)
    edge, _, _ = _streams()
    body = _feed(client, token, edge)
    trace = body["trace"]["summary"]
    half = trace["half_tooth"]
    assert trace["bookable"] is False
    assert half["named"] is False and half["tooth_name"] is None
    assert half["seen_bytes"] == 24 and half["expected_bytes"] == 48
    assert [t["tooth_no"] for t in trace["teeth"]] == [3]
    listed = client.get("/api/spindle/traces", headers={"X-Xorloom-Token": token}).json()
    row = next(r for r in listed if r["id"] == trace["trace_id"])
    assert row["half_tooth"] is True and row["bookable"] is False


def test_half_tooth_lands_in_scrap_box_draft_only(client):
    token = _login(client)
    edge, _, _ = _streams()
    body = _feed(client, token, edge)
    drafts = [s for s in client.get("/api/scrap/box", headers={"X-Xorloom-Token": token}).json()
              if s["digest"] == body["digest"]]
    assert len(drafts) == 1
    assert drafts[0]["status"] == "draft"
    assert drafts[0]["tooth_name"] is None and drafts[0]["named"] is False


# --- 整齿入册面 ---------------------------------------------------------


def test_half_tooth_never_enters_formal(client):
    token = _login(client)
    edge, _, _ = _streams()
    body = _feed(client, token, edge)
    before = _count(client, token)
    r = client.post(
        "/api/spindle/formal/propose",
        headers={"X-Xorloom-Token": token},
        json={"trace_id": body["trace"]["summary"]["trace_id"], "book_no": "FC-A", "version": 2},
    ).json()
    assert r["ok"] is False and r["error"] == "half_tooth_not_bookable"
    assert _count(client, token) == before == 0


def test_boundary_alignment_requires_proof_then_books_once(client):
    token = _login(client)
    edge, complete, tail = _streams()
    body = _feed(client, token, edge)
    no_proof = client.post(
        "/api/spindle/boundary/align",
        headers={"X-Xorloom-Token": token},
        json={"digest": body["digest"], "book_no": "FC-B"},
    ).json()
    assert no_proof["ok"] is False and no_proof["error"] == "alignment_proof_required"
    assert _count(client, token) == 0
    aligned = client.post(
        "/api/spindle/boundary/align",
        headers={"X-Xorloom-Token": token},
        json={"digest": body["digest"], "book_no": "FC-B", "tail_hex": tail.hex()},
    ).json()
    assert aligned["ok"] is True and aligned["half_tooth_promoted"] is False
    assert aligned["tooth_count"] == 2
    assert _count(client, token) == 1
    again = client.post(
        "/api/spindle/boundary/align",
        headers={"X-Xorloom-Token": token},
        json={"digest": body["digest"], "book_no": "FC-B", "tail_hex": tail.hex()},
    ).json()
    assert again["idempotent"] is True
    assert _count(client, token) == 1
    draft = [s for s in client.get("/api/scrap/box", headers={"X-Xorloom-Token": token}).json()
             if s["digest"] == body["digest"]][0]
    assert draft["status"] == "aligned"


def test_contention_same_stream_only_one_row(client):
    token = _login(client)
    _, complete, _ = _streams()
    bodies = [_feed(client, token, complete, label=f"织机-{i}") for i in range(2)]
    tids = [b["trace"]["summary"]["trace_id"] for b in bodies]
    results: list[dict] = []

    def worker(tid: int) -> None:
        results.append(
            client.post(
                "/api/spindle/formal/propose",
                headers={"X-Xorloom-Token": token},
                json={"trace_id": tid, "book_no": "FC-RACE", "version": 2},
            ).json()
        )

    threads = [threading.Thread(target=worker, args=(t,)) for t in tids]
    [t.start() for t in threads]
    [t.join() for t in threads]
    ids = {r["formal_id"] for r in results}
    assert len(ids) == 1
    assert _count(client, token) == 1


def test_thermal_never_green_with_half_tooth(client):
    token = _login(client)
    edge, complete, _ = _streams()
    half = client.post(
        "/api/heat/sample",
        headers={"X-Xorloom-Token": token},
        json={"loom_id": 7, "mem_kb": 500, "threshold_kb": 1024, "chunk_hex": [edge.hex()]},
    ).json()
    assert half["half_tooth"] is True and half["kit_green"] is False
    clean = client.post(
        "/api/heat/sample",
        headers={"X-Xorloom-Token": token},
        json={"loom_id": 7, "mem_kb": 500, "threshold_kb": 1024, "chunk_hex": [complete.hex()]},
    ).json()
    assert clean["kit_green"] is True


def test_replay_is_stable_and_writes_nothing(client):
    token = _login(client)
    edge, _, _ = _streams()
    before = _count(client, token)
    r = client.post(
        "/api/spindle/boundary/replay",
        headers={"X-Xorloom-Token": token},
        json={"raw_hex": edge.hex(), "rounds": 10},
    ).json()
    assert r["stable"] is True and r["bookable"] is False
    assert r["formal_mutated"] is False and _count(client, token) == before
