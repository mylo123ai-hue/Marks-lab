#!/usr/bin/env python3
"""Build the dependency-free static source tree into dist."""
from pathlib import Path
import os
import shutil
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def build_site(source=ROOT / 'site', target=ROOT / 'dist'):
    """Build through a complete staged tree, preserving the old target on failure."""
    source, target = Path(source), Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f'.{target.name}-stage-', dir=target.parent))
    backup = None
    moved_old = False
    try:
        shutil.rmtree(stage)
        shutil.copytree(source, stage)
        if target.exists():
            backup = Path(tempfile.mkdtemp(prefix=f'.{target.name}-backup-', dir=target.parent))
            backup.rmdir()
            os.replace(target, backup)
            moved_old = True
        try:
            os.replace(stage, target)
        except Exception:
            if moved_old and backup is not None and backup.exists():
                os.replace(backup, target)
                moved_old = False
            raise
        if moved_old:
            shutil.rmtree(backup)
            moved_old = False
    finally:
        if stage.exists():
            shutil.rmtree(stage)
        if moved_old and backup is not None and backup.exists() and not target.exists():
            os.replace(backup, target)


if __name__ == '__main__':
    build_site()
    print(f'Built {len(list((ROOT / "dist").rglob("*.html")))} HTML pages into dist/')
