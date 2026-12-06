from __future__ import annotations

import shutil
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    """Runtime configuration for the terminal backend."""

    project_root: Path
    profiles_dir: Path
    logs_dir: Path
    static_dir: Path
    knowledge_dir: Path | None = None
    svd_dir: Path | None = None
    ring_capacity: int = 50_000
    ws_batch_interval_ms: int = 40
    ws_max_batch_lines: int = 500
    line_flush_timeout_ms: int = 80
    fault_collect_timeout_ms: int = 200
    fault_context_lines: int = 50
    default_chip_id: str = "stm32f103"


def _seed_writable_profiles(bundle_profiles: Path, writable_profiles: Path) -> None:
    """Copy bundled chip JSON profiles beside the .exe on first launch."""
    writable_profiles.mkdir(parents=True, exist_ok=True)
    if not bundle_profiles.exists():
        return
    for src in bundle_profiles.glob("*.json"):
        dest = writable_profiles / src.name
        # Copy on first launch, or upgrade when the bundled profile is newer than the local copy.
        if not dest.exists() or src.stat().st_mtime > dest.stat().st_mtime + 1:
            shutil.copy2(src, dest)


def get_settings(project_root: Path | None = None) -> Settings:
    """
    Build settings anchored to either the source tree or PyInstaller frozen layout.

    In frozen mode (PyInstaller --onedir/--onefile):
    - Read-only bundled UI assets live under `sys._MEIPASS`.
    - Writable data (`profiles/chips`, `logs`, `knowledge`) live beside the `.exe`.
    """
    if project_root is None and getattr(sys, "frozen", False):
        bundle_root = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
        data_root = Path(sys.executable).resolve().parent
        profiles_dir = data_root / "profiles" / "chips"
        _seed_writable_profiles(bundle_root / "profiles" / "chips", profiles_dir)
        return Settings(
            project_root=data_root,
            profiles_dir=profiles_dir,
            logs_dir=data_root / "logs",
            knowledge_dir=data_root / "knowledge",
            svd_dir=bundle_root / "profiles" / "svd",
            static_dir=bundle_root / "app" / "static",
        )

    root = project_root or Path(__file__).resolve().parent.parent
    return Settings(
        project_root=root,
        profiles_dir=root / "profiles" / "chips",
        logs_dir=root / "logs",
        knowledge_dir=root / "knowledge",
        svd_dir=root / "profiles" / "svd",
        static_dir=root / "app" / "static",
    )
