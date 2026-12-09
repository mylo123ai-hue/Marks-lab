#!/usr/bin/env python3
"""Structural and syntax sanity checks for the publication candidate."""
from __future__ import annotations
import json, subprocess, sys
from pathlib import Path

REQUIRED = [
    "README.md", "LICENSING.md", ".gitignore", ".env.example",
    "docs/ARCHITECTURE.md", "docs/SETUP.md", "docs/GOVERNANCE.md",
    "docs/SECURITY_AND_SANITIZATION.md", "docs/DEPS_AND_PROVENANCE.md",
    "manifest/allowlist.json", "manifest/manifest.json",
    "manifest/exclusions.md", "manifest/sanitization.md",
    "components/hal/LAB_CORE.md", "components/project-sync/hal_project_sync.py",
    "components/code3/core.py", "components/neural/neuralctl",
    "components/wiki/dashboard_snapshot.py",
    "components/mission-control/bridge.py",
]
FORBIDDEN_DIRS = ("jobs", "backups", "__pycache__", "sessions", "state", "data")

def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    ok, problems = True, []
    for rel in REQUIRED:
        if not (root / rel).is_file():
            ok = False; problems.append(f"missing required file: {rel}")
    for d in FORBIDDEN_DIRS:
        for hit in root.rglob(d):
            if hit.is_dir() and ".git" not in hit.parts:
                ok = False; problems.append(f"forbidden runtime dir present: {hit.relative_to(root)}")
    pys = [p for p in root.rglob("*.py") if ".git" not in p.parts]
    js = [p for p in root.rglob("*") if p.suffix in (".js", ".mjs", ".cjs") and ".git" not in p.parts]
    bad = []
    for p in pys:
        try:
            compile(p.read_text(encoding="utf-8"), str(p), "exec")
        except (SyntaxError, UnicodeDecodeError, OSError):
            bad.append(f"py syntax: {p.relative_to(root)}")
    for p in js:
        r = subprocess.run(["node", "--check", str(p)], capture_output=True)
        if r.returncode != 0:
            bad.append(f"js syntax: {p.relative_to(root)}")
    if bad:
        ok = False; problems += bad
    try:
        json.loads((root / "manifest/manifest.json").read_text())
        json.loads((root / "manifest/allowlist.json").read_text())
    except Exception as e:
        ok = False; problems.append(f"manifest json invalid: {e}")
    print(f"python_files={len(pys)} js_files={len(js)}")
    print("RESULT:", "PASS" if ok else "FAIL")
    for p in problems:
        print("  -", p)
    return 0 if ok else 1

if __name__ == "__main__":
    raise SystemExit(main())
