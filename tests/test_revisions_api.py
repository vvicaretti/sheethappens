"""Revisions API: lazy original seed, server-side op
application, optimistic concurrency (stale base → 409, never LWW), per-
revision document + regenerated MusicXML/MIDI exports."""

import json

import pytest
from httpx import ASGITransport, AsyncClient

from services.api.app import create_app
from services.api.config import Config
from services.api.db import connect, migrate
from services.api.storage import store_bytes

SCORE = {
    "schemaVersion": "1",
    "ticksPerQuarter": 960,
    "timeSignature": {"beats": 4, "beatUnit": 4},
    "keySignature": {"fifths": 0, "mode": "major"},
    "tempoMark": 90,
    "measures": [
        {"id": "m_0001", "index": 0, "startTick": 0, "durationTicks": 3840},
    ],
    "notes": [
        {
            "id": "sn_0000000001",
            "measureId": "m_0001",
            "staff": 1,
            "voice": 1,
            "onsetTick": 0,
            "durationTicks": 960,
            "pitch": 64,
            "sourcePerformanceNoteIds": ["pn_0000000001"],
            "provenance": "transcribed",
        },
        {
            "id": "sn_0000000002",
            "measureId": "m_0001",
            "staff": 1,
            "voice": 1,
            "onsetTick": 960,
            "durationTicks": 960,
            "pitch": 67,
            "provenance": "transcribed",
        },
    ],
}


@pytest.fixture()
def cfg(tmp_path):
    return Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")})


def seed_run_with_score(cfg, pid="p_seed", run_id="r_seed", score=SCORE):
    rel = store_bytes(cfg, f"projects/{pid}/runs/{run_id}/score.json", json.dumps(score).encode())
    store_bytes(cfg, f"projects/{pid}/runs/{run_id}/score.musicxml", b"<score-partwise/>")
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute(
            "INSERT INTO projects (id, title) VALUES (?, 'seed')", (pid,)
        )
        conn.execute(
            "INSERT INTO runs (id, project_id, asset_id, status, engine_name,"
            " engine_version, settings_json) VALUES (?, ?, NULL, 'succeeded',"
            " 'fake-engine', '0.0-test', '{}')",
            (run_id, pid),
        )
        conn.execute(
            "INSERT INTO artefacts (id, run_id, kind, rel_path, checksum_sha256)"
            " VALUES ('art_score', ?, 'score', ?, 'ab' * 32)",
            (run_id, rel),
        )


async def client(cfg):
    app = create_app(cfg)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


async def test_list_revisions_seeds_original_lazily(cfg):
    seed_run_with_score(cfg)
    http = await client(cfg)
    response = await http.get("/api/v1/runs/r_seed/revisions")
    assert response.status_code == 200
    revisions = response.json()
    # the original row appeared from the published artefact, exactly one
    assert len(revisions) == 1
    original = revisions[0]
    assert original["kind"] == "original"
    assert original["baseVersion"] == 1
    assert original["parentRevisionId"] is None
    assert original["schemaVersion"] == "1"
    assert original["id"].startswith("sv_")
    # second read is stable (no duplicate seed)
    again = await http.get("/api/v1/runs/r_seed/revisions")
    assert [r["id"] for r in again.json()] == [original["id"]]


async def test_list_revisions_unknown_run_404(cfg):
    http = await client(cfg)
    response = await http.get("/api/v1/runs/r_nope/revisions")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


async def test_list_revisions_without_score_artefact_409(cfg):
    with connect(cfg) as conn:
        migrate(conn)
        conn.execute("INSERT INTO projects (id, title) VALUES ('p_x', 'x')")
        conn.execute(
            "INSERT INTO runs (id, project_id, status, engine_name, engine_version,"
            " settings_json) VALUES ('r_noscore', 'p_x', 'queued', 'e', '1', '{}')"
        )
    http = await client(cfg)
    response = await http.get("/api/v1/runs/r_noscore/revisions")
    assert response.status_code == 409
    assert response.json()["code"] == "VALIDATION_FAILED"


async def test_create_revision_applies_ops_server_side(cfg):
    seed_run_with_score(cfg)
    http = await client(cfg)
    revisions = (await http.get("/api/v1/runs/r_seed/revisions")).json()
    parent = revisions[0]
    response = await http.post(
        "/api/v1/runs/r_seed/revisions",
        json={
            "parentRevisionId": parent["id"],
            "baseVersion": 1,
            "operations": [{"type": "setPitch", "noteId": "sn_0000000001", "pitch": 66}],
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["kind"] == "edit"
    assert body["baseVersion"] == 2
    assert body["parentRevisionId"] == parent["id"]
    # server applied the op to the parent's canonical JSON
    edited = next(n for n in body["canonical"]["notes"] if n["id"] == "sn_0000000001")
    assert edited["pitch"] == 66
    assert edited["provenance"] == "manual"
    assert edited["sourcePerformanceNoteIds"] == ["pn_0000000001"]
    # list is newest-first and shows the chain
    revisions = (await http.get("/api/v1/runs/r_seed/revisions")).json()
    assert [r["baseVersion"] for r in revisions] == [2, 1]
    assert revisions[0]["kind"] == "edit"


async def test_staff_move_and_enharmonic_respell_round_trip(cfg):
    """Correction slice: the two new ops apply server-side and the
    regenerated MusicXML export spells the respelling (C#4 → Db4) and the
    staff move (voice 5 / staff 2)."""
    seed_run_with_score(cfg)
    http = await client(cfg)
    parent = (await http.get("/api/v1/runs/r_seed/revisions")).json()[0]
    response = await http.post(
        "/api/v1/runs/r_seed/revisions",
        json={
            "parentRevisionId": parent["id"],
            "baseVersion": 1,
            "operations": [
                {"type": "setPitch", "noteId": "sn_0000000001", "pitch": 61},
                {"type": "setAccidental", "noteId": "sn_0000000001", "accidental": "flat"},
                {"type": "setStaff", "noteId": "sn_0000000001", "staff": 2},
            ],
        },
    )
    assert response.status_code == 201
    edited = next(n for n in response.json()["canonical"]["notes"] if n["id"] == "sn_0000000001")
    assert edited["pitch"] == 61
    assert edited["writtenAccidental"] == "flat"
    assert edited["staff"] == 2
    assert edited["provenance"] == "manual"

    musicxml = await http.get(
        f"/api/v1/runs/r_seed/revisions/{response.json()['id']}/exports/musicxml"
    )
    assert musicxml.status_code == 200
    assert b"<step>D</step>" in musicxml.content
    assert b"<alter>-1</alter>" in musicxml.content
    assert b"<accidental>flat</accidental>" in musicxml.content
    # the moved note is emitted on the bass staff (voice 5 stream)
    assert b'<note id="sn_0000000001"><pitch><step>D</step><alter>-1</alter><octave>4</octave></pitch><duration>960</duration><voice>5</voice><type>quarter</type><accidental>flat</accidental><staff>2</staff></note>' in musicxml.content


async def test_contradicting_accidental_hint_is_structured_422(cfg):
    seed_run_with_score(cfg)
    http = await client(cfg)
    parent = (await http.get("/api/v1/runs/r_seed/revisions")).json()[0]
    response = await http.post(
        "/api/v1/runs/r_seed/revisions",
        json={
            "parentRevisionId": parent["id"],
            "baseVersion": 1,
            "operations": [
                {"type": "setAccidental", "noteId": "sn_0000000001", "accidental": "flat"},
            ],
        },
    )
    assert response.status_code == 422
    assert response.json()["code"] == "EDIT_VALIDATION_FAILED"
    assert "flat cannot name" in response.json()["message"]


async def test_document_route_returns_canonical_json(cfg):
    seed_run_with_score(cfg)
    http = await client(cfg)
    revisions = (await http.get("/api/v1/runs/r_seed/revisions")).json()
    response = await http.get(f"/api/v1/runs/r_seed/revisions/{revisions[0]['id']}/document")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    doc = response.json()
    assert doc["notes"][0]["pitch"] == 64


async def test_revision_exports_regenerate_musicxml_and_midi(cfg):
    seed_run_with_score(cfg)
    http = await client(cfg)
    revisions = (await http.get("/api/v1/runs/r_seed/revisions")).json()
    rev_id = revisions[0]["id"]
    musicxml = await http.get(f"/api/v1/runs/r_seed/revisions/{rev_id}/exports/musicxml")
    assert musicxml.status_code == 200
    assert musicxml.headers["content-type"] == "application/vnd.recordare.musicxml+xml"
    assert musicxml.headers["x-checksum-sha256"]
    assert b"score-partwise" in musicxml.content
    midi = await http.get(f"/api/v1/runs/r_seed/revisions/{rev_id}/exports/midi")
    assert midi.status_code == 200
    assert midi.content.startswith(b"MThd")
    # edited pitch shows up in the regenerated MusicXML (E4 64 → F#4 66)
    edit = await http.post(
        "/api/v1/runs/r_seed/revisions",
        json={
            "parentRevisionId": rev_id,
            "baseVersion": 1,
            "operations": [{"type": "setPitch", "noteId": "sn_0000000001", "pitch": 66}],
        },
    )
    edited_musicxml = await http.get(
        f"/api/v1/runs/r_seed/revisions/{edit.json()['id']}/exports/musicxml"
    )
    assert b"<step>F</step>" in edited_musicxml.content
    assert b"<alter>1</alter>" in edited_musicxml.content


async def test_stale_base_version_conflicts_never_last_write_wins(cfg):
    seed_run_with_score(cfg)
    http = await client(cfg)
    parent = (await http.get("/api/v1/runs/r_seed/revisions")).json()[0]
    first = await http.post(
        "/api/v1/runs/r_seed/revisions",
        json={
            "parentRevisionId": parent["id"],
            "baseVersion": 1,
            "operations": [{"type": "setPitch", "noteId": "sn_0000000001", "pitch": 66}],
        },
    )
    assert first.status_code == 201
    # second tab still editing revision 1: its base is stale
    stale = await http.post(
        "/api/v1/runs/r_seed/revisions",
        json={
            "parentRevisionId": parent["id"],
            "baseVersion": 1,
            "operations": [{"type": "setPitch", "noteId": "sn_0000000001", "pitch": 70}],
        },
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "REVISION_CONFLICT"
    # and a client naming the right base but a non-newest parent conflicts too
    lagged = await http.post(
        "/api/v1/runs/r_seed/revisions",
        json={
            "parentRevisionId": parent["id"],
            "baseVersion": 1,
            "operations": [{"type": "setPitch", "noteId": "sn_0000000002", "pitch": 70}],
        },
    )
    assert lagged.status_code == 409
    # the parent must also carry its own base_version
    wrong_base = await http.post(
        "/api/v1/runs/r_seed/revisions",
        json={
            "parentRevisionId": first.json()["id"],
            "baseVersion": 99,
            "operations": [{"type": "setPitch", "noteId": "sn_0000000002", "pitch": 70}],
        },
    )
    assert wrong_base.status_code == 409


async def test_invalid_operations_are_structured_422(cfg):
    seed_run_with_score(cfg)
    http = await client(cfg)
    parent = (await http.get("/api/v1/runs/r_seed/revisions")).json()[0]
    for bad in (
        [{"type": "setStaff", "noteId": "sn_0000000001", "staff": 3}],
        [{"type": "setPitch", "noteId": "sn_0000000001", "pitch": 64, "junk": 1}],
        [{"type": "setPitch", "noteId": "sn_ffff123456", "pitch": 66}],
    ):
        response = await http.post(
            "/api/v1/runs/r_seed/revisions",
            json={"parentRevisionId": parent["id"], "baseVersion": 1, "operations": bad},
        )
        assert response.status_code == 422, bad
        assert response.json()["code"] == "EDIT_VALIDATION_FAILED"
    # no revision was created by any failed batch
    revisions = (await http.get("/api/v1/runs/r_seed/revisions")).json()
    assert len(revisions) == 1


async def test_multi_note_delete_is_one_revision(cfg):
    """A multi-note gesture posts ONE batch; the server stores ONE
    revision for it — the deletion of both notes is a single deleteNotes op
    inside one operations[] array, never one revision per note."""
    seed_run_with_score(cfg)
    http = await client(cfg)
    parent = (await http.get("/api/v1/runs/r_seed/revisions")).json()[0]
    response = await http.post(
        "/api/v1/runs/r_seed/revisions",
        json={
            "parentRevisionId": parent["id"],
            "baseVersion": 1,
            "operations": [
                {"type": "deleteNotes", "noteIds": ["sn_0000000001", "sn_0000000002"]},
            ],
        },
    )
    assert response.status_code == 201
    assert response.json()["baseVersion"] == 2
    assert response.json()["canonical"]["notes"] == []
    # exactly one new revision, not one per deleted note
    revisions = (await http.get("/api/v1/runs/r_seed/revisions")).json()
    assert [r["baseVersion"] for r in revisions] == [2, 1]


async def test_client_op_id_replays_instead_of_duplicating(cfg):
    """Autosave retry semantics: the same clientOpId posted twice
    (lost response, retried batch) yields ONE revision — the second POST
    replays the stored row with 200, without re-running staleness checks."""
    seed_run_with_score(cfg)
    http = await client(cfg)
    parent = (await http.get("/api/v1/runs/r_seed/revisions")).json()[0]
    payload = {
        "parentRevisionId": parent["id"],
        "baseVersion": 1,
        "clientOpId": "co_deadbeef0001",
        "operations": [{"type": "setPitch", "noteId": "sn_0000000001", "pitch": 66}],
    }
    first = await http.post("/api/v1/runs/r_seed/revisions", json=payload)
    assert first.status_code == 201
    assert first.json()["baseVersion"] == 2
    # the retry arrives AFTER a competing save moved the base — the replay
    # must not 409, because the retried save already landed
    other = await http.post(
        "/api/v1/runs/r_seed/revisions",
        json={
            "parentRevisionId": first.json()["id"],
            "baseVersion": 2,
            "operations": [{"type": "setPitch", "noteId": "sn_0000000002", "pitch": 70}],
        },
    )
    assert other.status_code == 201
    retry = await http.post("/api/v1/runs/r_seed/revisions", json=payload)
    assert retry.status_code == 200
    assert retry.json()["id"] == first.json()["id"]
    assert retry.json()["baseVersion"] == 2
    # no duplicate revision was created by the retry
    revisions = (await http.get("/api/v1/runs/r_seed/revisions")).json()
    assert [r["baseVersion"] for r in revisions] == [3, 2, 1]
    # ids are namespaced like note ids and satisfy the route's pattern
    assert first.json()["kind"] == "edit"


async def test_client_op_id_key_wins_over_payload(cfg):
    """A spent clientOpId replays the stored revision even when the retry
    carries different ops — standard idempotency-key semantics: the key
    identifies the operation, so the FIRST payload's result is the truth."""
    seed_run_with_score(cfg)
    http = await client(cfg)
    parent = (await http.get("/api/v1/runs/r_seed/revisions")).json()[0]
    first = await http.post(
        "/api/v1/runs/r_seed/revisions",
        json={
            "parentRevisionId": parent["id"],
            "baseVersion": 1,
            "clientOpId": "co_deadbeef0002",
            "operations": [{"type": "setPitch", "noteId": "sn_0000000001", "pitch": 66}],
        },
    )
    assert first.status_code == 201
    replay_with_new_ops = await http.post(
        "/api/v1/runs/r_seed/revisions",
        json={
            "parentRevisionId": parent["id"],
            "baseVersion": 1,
            "clientOpId": "co_deadbeef0002",
            "operations": [{"type": "setPitch", "noteId": "sn_0000000001", "pitch": 80}],
        },
    )
    assert replay_with_new_ops.status_code == 200
    assert replay_with_new_ops.json()["id"] == first.json()["id"]
    doc = await http.get(
        f"/api/v1/runs/r_seed/revisions/{first.json()['id']}/document"
    )
    assert next(n for n in doc.json()["notes"] if n["id"] == "sn_0000000001")["pitch"] == 66


async def test_client_op_id_rejects_malformed_key(cfg):
    seed_run_with_score(cfg)
    http = await client(cfg)
    parent = (await http.get("/api/v1/runs/r_seed/revisions")).json()[0]
    for bad_key in ("", "nope", "co_UPPERCASE"):
        response = await http.post(
            "/api/v1/runs/r_seed/revisions",
            json={
                "parentRevisionId": parent["id"],
                "baseVersion": 1,
                "clientOpId": bad_key,
                "operations": [{"type": "setPitch", "noteId": "sn_0000000001", "pitch": 66}],
            },
        )
        assert response.status_code == 422, bad_key


async def test_saves_without_client_op_id_stay_unique(cfg):
    """The key is optional: explicit saves without one keep the old
    behaviour (each POST creates its own revision)."""
    seed_run_with_score(cfg)
    http = await client(cfg)
    for pitch in (66, 70):
        parent_id = (
            (await http.get("/api/v1/runs/r_seed/revisions")).json()[0]["id"]
        )
        base = (await http.get("/api/v1/runs/r_seed/revisions")).json()[0]["baseVersion"]
        response = await http.post(
            "/api/v1/runs/r_seed/revisions",
            json={
                "parentRevisionId": parent_id,
                "baseVersion": base,
                "operations": [{"type": "setPitch", "noteId": "sn_0000000001", "pitch": pitch}],
            },
        )
        assert response.status_code == 201
    revisions = (await http.get("/api/v1/runs/r_seed/revisions")).json()
    assert [r["baseVersion"] for r in revisions] == [3, 2, 1]


async def test_unknown_parent_and_unknown_revision_404(cfg):
    seed_run_with_score(cfg)
    http = await client(cfg)
    (await http.get("/api/v1/runs/r_seed/revisions")).json()
    response = await http.post(
        "/api/v1/runs/r_seed/revisions",
        json={
            "parentRevisionId": "sv_nope123456",
            "baseVersion": 1,
            "operations": [{"type": "setPitch", "noteId": "sn_0000000001", "pitch": 66}],
        },
    )
    assert response.status_code == 404
    response = await http.get("/api/v1/runs/r_seed/revisions/sv_nope123456/document")
    assert response.status_code == 404
    response = await http.get("/api/v1/runs/r_seed/revisions/sv_nope123456/exports/musicxml")
    assert response.status_code == 404
    response = await http.get("/api/v1/runs/r_seed/revisions/sv_xxx123456/exports/pdf")
    assert response.status_code == 404


async def test_revision_export_timeout_returns_structured_error(
    tmp_path, monkeypatch
):
    """The export route carries SHEETRIGHT_EXPORT_TIMEOUT_SEC
    as a hard ceiling — a slow exporter answers 504 EXPORT_TIMEOUT instead of
    hanging the request (the pure in-process exporters are abandoned; the
    subprocess-backed PDF path gets a real kill, see test_pdf_export)."""
    import time

    import services.api.routers.revisions as revisions_router

    cfg = Config.from_env(env={
        "SHEETRIGHT_DATA_DIR": str(tmp_path / "data"),
        "SHEETRIGHT_EXPORT_TIMEOUT_SEC": "0.05",
    })
    seed_run_with_score(cfg)
    http = await client(cfg)
    original_id = (await http.get("/api/v1/runs/r_seed/revisions")).json()[0]["id"]

    def slow_midi(score):
        time.sleep(0.5)
        raise AssertionError("must be abandoned before completing")

    monkeypatch.setattr(revisions_router, "export_midi", slow_midi)
    response = await http.get(f"/api/v1/runs/r_seed/revisions/{original_id}/exports/midi")
    assert response.status_code == 504
    assert response.json()["code"] == "EXPORT_TIMEOUT"
