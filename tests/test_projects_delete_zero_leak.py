"""Complete project deletion: after DELETE
/api/v1/projects/{pid} on a project that lived a FULL run lifecycle
(probe→normalise→detect→build_score→publish on an audio run, plus a
MIDI-sourced performance run with paired audio, plus an applied edit
revision), NOTHING may remain — zero project-scoped DB rows (cascade) and
zero files on disk under the project's data-dir subtree."""

import subprocess

import pytest
from httpx import ASGITransport, AsyncClient
from lifecycle_seed import all_db_state, data_dir_files, seed_full_lifecycle

from services.api.app import create_app
from services.api.config import Config

# the audio run drives probe + normalise, which shell out to ffmpeg
requires_ffmpeg = pytest.mark.skipif(
    subprocess.run(["which", "ffmpeg"], capture_output=True, check=False).returncode != 0,
    reason="ffmpeg not installed",
)
pytestmark = [pytest.mark.slow, requires_ffmpeg]


@pytest.fixture()
def cfg(tmp_path):
    return Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")})


async def test_delete_removes_everything_after_full_lifecycle(cfg):
    seeded = await seed_full_lifecycle(cfg)
    pid = seeded["projectId"]

    # the seeded project actually owns the complete surface
    pre = all_db_state(cfg)
    assert len(pre["projects"]) == 1
    assert len(pre["runs"]) == 2
    assert len(pre["artefacts"]) >= 10  # normalised/performance/score/musicxml/midi/manifest + midi-source set
    assert len(pre["media_assets"]) == 2  # original audio + midi
    assert len(pre["run_events"]) >= 8
    assert len(pre["score_revisions"]) == 2  # lazily seeded original + edit
    project_files = [f for f in seeded["files"] if f.startswith(f"projects/{pid}/")]
    assert len(project_files) >= 12

    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    response = await client.delete(f"/api/v1/projects/{pid}")
    assert response.status_code == 204

    # DB: zero project-scoped rows left in EVERY project table
    post = all_db_state(cfg)
    for table, rows in post.items():
        assert rows == [], f"{table} still has rows after delete: {rows}"

    # disk: the project's data-dir subtree is gone, byte-for-byte
    leftovers = [f for f in data_dir_files(cfg) if f.startswith(f"projects/{pid}")]
    assert leftovers == [], f"orphan files left on disk: {leftovers}"
    assert not (cfg.data_dir / "projects" / pid).exists()
    # the shared dirs the app maintains survive (empty projects/ root, tmp)
    assert (cfg.data_dir / "projects").exists()


async def test_delete_unknown_project_is_structured_404(cfg):
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    response = await client.delete("/api/v1/projects/p_does_not_exist")
    assert response.status_code == 404
    assert response.json() == {"code": "NOT_FOUND", "message": "project not found"}


async def test_delete_after_delete_reports_404_not_half_state(cfg):
    """Deleting twice: the second call must 404, never re-clean or 200."""
    seeded = await seed_full_lifecycle(cfg)
    pid = seeded["projectId"]
    app = create_app(cfg)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    assert (await client.delete(f"/api/v1/projects/{pid}")).status_code == 204
    again = await client.delete(f"/api/v1/projects/{pid}")
    assert again.status_code == 404
    assert again.json()["code"] == "NOT_FOUND"
