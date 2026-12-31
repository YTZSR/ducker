"""Shared storage for the local installation, independent of the launch directory."""
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent


def storage_dir(project):
    config = project / ".ducker-data-dir"
    try:
        value = config.read_text(encoding="utf-8-sig").strip()
    except FileNotFoundError:
        return project / "data"
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError(f"Expected an absolute data directory in {config}")
    return path


DATA_DIR = storage_dir(PROJECT)


def data_path(value):
    """Keep existing 'data/...' command lines working after moving storage."""
    path = Path(value)
    if path.is_relative_to("data"):
        return DATA_DIR / path.relative_to("data")
    return path
