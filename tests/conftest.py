from pathlib import Path

import pytest

SAMPLE_STUDY = Path(__file__).resolve().parents[1] / "examples" / "sample_study"


@pytest.fixture(autouse=True)
def data_dir(monkeypatch):
    monkeypatch.setenv("CLINICAL_DATA_DIR", str(SAMPLE_STUDY))
    return SAMPLE_STUDY


@pytest.fixture
def anyio_backend():
    return "asyncio"
