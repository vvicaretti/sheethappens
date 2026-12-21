"""Backup/restore round-trip: back up a fully
populated data dir, restore into a fresh one, and prove the restored dir is
state-identical — same DB rows, same files — and that the API serves the same
projects/runs/artefacts from it. Corrupt archives and non-empty targets must
be refused."""

import io
import subprocess
import tarfile

import pytest
from httpx import ASGITransport, AsyncClient
from lifecycle_seed import all_db_state, data_dir_files, seed_full_lifecycle

from scripts.backup import create_backup
from scripts.backup_common import ARCHIVE_FILES_PREFIX, BackupError
from scripts.restore import restore_backup
from services.api.app import create_app
from services.api.config import Config

# the audio run drives probe + normalise, which shell out to ffmpeg
requires_ffmpeg = pytest.mark.skipif(
    subprocess.run(["which", "ffmpeg"], capture_output=True, check=False).returncode != 0,
    reason="ffmpeg not installed",
)
pytestmark = [pytest.mark.slow, requires_ffmpeg]


@pytest.fixture()
def cfg_factory(tmp_path):
    def make() -> Config:
        return Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(tmp_path / "data")})
    return make


def _rewrite_member(archive, member_name: str, payload: bytes) -> None:
    """Rebuild the archive replacing one member's bytes (corruption fixture)."""
    with tarfile.open(archive, "r:gz") as tar:
        members = {m.name: m for m in tar.getmembers()}
        blobs = {name: (tar.extractfile(m).read() if tar.extractfile(m) else b"")
                 for name, m in members.items()}
    blobs[member_name] = payload
    with tarfile.open(archive, "w:gz") as tar:
        for name, blob in blobs.items():
            info = tarfile.TarInfo(name)
            info.size = len(blob)
            tar.addfile(info, io.BytesIO(blob))


async def test_backup_restore_round_trip_is_state_identical(cfg_factory, tmp_path):
    source = cfg_factory()
    seeded = await seed_full_lifecycle(source)
    assert len(all_db_state(source)["runs"]) == 2  # full lifecycle actually ran

    archive = tmp_path / "backup.tar.gz"
    manifest = create_backup(source.data_dir, source.db_path, archive)
    assert manifest["format"] == "sheetright-backup-1"
    assert manifest["schemaVersion"] >= 6  # current migration head
    assert len(manifest["files"]) == len(
        [f for f in data_dir_files(source) if not f.endswith((".sqlite3", "-wal", "-shm"))]
    )
    # every seeded project file is in the manifest (the DB carries no own entry)
    archived_rels = {e["relPath"] for e in manifest["files"]}
    assert archived_rels == {
        f for f in seeded["files"] if not f.endswith((".sqlite3", "-wal", "-shm"))
    }

    target = tmp_path / "restored" / "data"
    restored_manifest = restore_backup(archive, target)
    assert restored_manifest == manifest

    restored_cfg = Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(target)})
    # DB state identical, row for row (created_at timestamps included)
    assert all_db_state(restored_cfg) == all_db_state(source)
    # file tree identical, byte for byte
    assert data_dir_files(restored_cfg) == data_dir_files(source)

    # the API serves the restored dir: same project, same run, same artefact bytes
    source_app = create_app(source)
    restored_app = create_app(restored_cfg)
    src = AsyncClient(transport=ASGITransport(source_app), base_url="http://t")
    dst = AsyncClient(transport=ASGITransport(restored_app), base_url="http://t")
    try:
        assert (await src.get("/api/v1/projects")).json() == (
            await dst.get("/api/v1/projects")
        ).json()
        for run_id in (seeded["audioRun"], seeded["midiRun"]):
            src_run = (await src.get(f"/api/v1/runs/{run_id}")).json()
            dst_run = (await dst.get(f"/api/v1/runs/{run_id}")).json()
            assert dst_run == src_run
            assert dst_run["status"] == "succeeded"
            # artefact content endpoint round-trips through the restored files
            src_art = await src.get(f"/api/v1/runs/{run_id}/artefacts/score")
            dst_art = await dst.get(f"/api/v1/runs/{run_id}/artefacts/score")
            assert dst_art.status_code == 200
            assert dst_art.content == src_art.content
        # paired audio content survives the round trip too
        src_asset = await src.get(f"/api/v1/assets/{src_run['assetId']}/content")
        dst_asset = await dst.get(f"/api/v1/assets/{dst_run['assetId']}/content")
        assert dst_asset.status_code == 200
        assert dst_asset.content == src_asset.content
    finally:
        await src.aclose()
        await dst.aclose()


async def test_restore_refuses_corrupt_file_checksum(cfg_factory, tmp_path):
    source = cfg_factory()
    await seed_full_lifecycle(source)
    archive = tmp_path / "backup.tar.gz"
    create_backup(source.data_dir, source.db_path, archive)

    victim = min(_manifest_rels(archive))
    _rewrite_member(archive, ARCHIVE_FILES_PREFIX + victim, b"tampered")

    target = tmp_path / "restored"
    with pytest.raises(BackupError, match="checksum mismatch"):
        restore_backup(archive, target)
    assert not target.exists()  # refusal happens before anything is written


def _manifest_rels(archive) -> list[str]:
    import json

    with tarfile.open(archive, "r:gz") as tar:
        payload = tar.extractfile("manifest.json")
        assert payload is not None
        return [e["relPath"] for e in json.loads(payload.read())["files"]]


async def test_restore_refuses_corrupt_db_checksum(cfg_factory, tmp_path):
    source = cfg_factory()
    await seed_full_lifecycle(source)
    archive = tmp_path / "backup.tar.gz"
    create_backup(source.data_dir, source.db_path, archive)
    _rewrite_member(archive, "db/app.sqlite3", b"not a sqlite database at all")

    target = tmp_path / "restored"
    with pytest.raises(BackupError, match="checksum mismatch.*db/app.sqlite3"):
        restore_backup(archive, target)
    assert not target.exists()


async def test_restore_refuses_non_empty_target_without_force(cfg_factory, tmp_path):
    source = cfg_factory()
    await seed_full_lifecycle(source)
    archive = tmp_path / "backup.tar.gz"
    create_backup(source.data_dir, source.db_path, archive)

    target = tmp_path / "restored"
    target.mkdir()
    (target / "user-file.txt").write_text("precious local state")

    with pytest.raises(BackupError, match="not empty"):
        restore_backup(archive, target)
    assert (target / "user-file.txt").read_text() == "precious local state"

    # --force is the explicit act that overwrites
    restore_backup(archive, target, force=True)
    restored_cfg = Config.from_env(env={"SHEETRIGHT_DATA_DIR": str(target)})
    assert all_db_state(restored_cfg) == all_db_state(source)


async def test_backup_fails_loudly_when_referenced_file_missing(cfg_factory, tmp_path):
    source = cfg_factory()
    seeded = await seed_full_lifecycle(source)
    # simulate an on-disk leak/partial loss: delete one referenced artefact
    with_tar = next(f for f in seeded["files"] if f.endswith("manifest.json"))
    (source.data_dir / with_tar).unlink()

    with pytest.raises(BackupError, match="missing on disk"):
        create_backup(source.data_dir, source.db_path, tmp_path / "backup.tar.gz")


async def test_restore_refuses_traversal_member(cfg_factory, tmp_path):
    source = cfg_factory()
    await seed_full_lifecycle(source)
    archive = tmp_path / "backup.tar.gz"
    create_backup(source.data_dir, source.db_path, archive)
    _rewrite_member(archive, "files/../evil.txt", b"escape attempt")

    with pytest.raises(BackupError, match="escapes the archive root"):
        restore_backup(archive, tmp_path / "restored")
    assert not (tmp_path / "evil.txt").exists()
    assert not (tmp_path / "restored").exists()
