from __future__ import annotations

import os
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
STORAGE = Path(os.environ.get("FRAMEWORK_STORAGE", ROOT / "storage")).resolve()
DATASETS = STORAGE / "datasets"
RUNS = STORAGE / "runs"
DATABASE = STORAGE / "framework.sqlite3"
REFERENCE_DIR = Path(os.environ.get("SMC_REFERENCE_DIR", ROOT / "reference")).resolve()
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "500"))
N_JOBS = max(1, int(os.environ.get("FRAMEWORK_N_JOBS", "2")))
POLL_SECONDS = max(1, int(os.environ.get("WORKER_POLL_SECONDS", "2")))


def ensure_storage() -> None:
    DATASETS.mkdir(parents=True, exist_ok=True)
    RUNS.mkdir(parents=True, exist_ok=True)
