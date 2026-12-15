"""Synchronize custom_components/echomap into echomap_engine/bundled_integration."""

from __future__ import annotations

from pathlib import Path
import shutil


def sync_integration_bundle(repo_root: Path | None = None) -> Path:
    """Mirror custom_components/echomap into echomap_engine/bundled_integration/echomap."""
    root = (repo_root or Path(__file__).resolve().parents[1]).resolve()
    src = root / "custom_components" / "echomap"
    dst = root / "echomap_engine" / "bundled_integration" / "echomap"

    if not src.is_dir():
        raise FileNotFoundError(f"Source integration directory not found: {src}")

    if dst.exists():
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)

    shutil.copytree(
        src,
        dst,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    return dst


def main() -> None:
    """CLI entrypoint."""
    target = sync_integration_bundle()
    print(f"Synchronized integration bundle to {target}")


if __name__ == "__main__":
    main()
