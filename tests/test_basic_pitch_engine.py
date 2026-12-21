import json
import pathlib
import subprocess

import pytest
from jsonschema import Draft202012Validator

from engines.adapters.basic_pitch_engine import ENGINE_ENV_DIR, PROJECT_ROOT, BasicPitchEngine
from engines.contracts import AudioToPerformanceEngine
from engines.performance import MusicalSettings

pytestmark = pytest.mark.slow

PERF_SCHEMA = json.loads(
    (pathlib.Path("contracts/schemas/performance-document-1.schema.json")).read_text()
)


def make_tiny_fixture(tmp_path: pathlib.Path) -> pathlib.Path:
    from scripts.smoke_audio import generate, write_wav

    wav = tmp_path / "piano.wav"
    write_wav(wav, generate())
    return wav


@pytest.fixture(scope="module")
def transcribe_result(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("bp")
    wav = make_tiny_fixture(tmp)
    engine = BasicPitchEngine()
    settings = MusicalSettings(mode="composition", metre="4/4", bpm=120)
    return engine.transcribe(str(wav), settings), wav


def test_engine_satisfies_contract():
    assert isinstance(BasicPitchEngine(), AudioToPerformanceEngine)


def test_engine_env_resampy_imports_without_pkg_resources():
    """Regression: resampy < 0.4.3 imports
    pkg_resources at import time, which is absent once setuptools >= 81 is
    installed. The engine env must resolve to a resampy that never touches
    pkg_resources, independent of which setuptools version is present."""
    result = subprocess.run(
        ["uv", "run", "--project", str(ENGINE_ENV_DIR), "--python", "3.10",
         "python", "-c",
         ("import basic_pitch, resampy, sys;"
          "assert 'pkg_resources' not in sys.modules;"
          "print(resampy.__version__)")],
        capture_output=True, text=True, cwd=str(PROJECT_ROOT), check=False,
    )
    assert result.returncode == 0, result.stderr[-400:]
    assert tuple(int(p) for p in result.stdout.strip().split(".")) >= (0, 4, 3)


def test_capabilities_document_limits():
    caps = BasicPitchEngine().capabilities()
    assert caps["devices"] == ["cpu"]
    assert caps["supports_pedal"] is False
    assert caps["supports_confidence"] is True
    assert "wav-pcm" in caps["formats"]


def test_transcribe_validates_against_schema(transcribe_result):
    doc, _ = transcribe_result
    Draft202012Validator(PERF_SCHEMA).validate(
        json.loads(doc.model_dump_json(by_alias=True, exclude_none=True))
    )


def test_ids_deterministic_and_unique(transcribe_result):
    doc, _ = transcribe_result
    ids = [n.id for n in doc.notes]
    assert len(ids) == len(set(ids))
    assert ids == sorted(ids)  # ordered by construction


def test_missing_file_fails_cleanly():
    engine = BasicPitchEngine()
    with pytest.raises((FileNotFoundError, RuntimeError, OSError)):
        engine.transcribe("/nonexistent/nope.wav", MusicalSettings(mode="composition", metre="4/4", bpm=120))
