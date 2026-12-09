#!/usr/bin/env python3
"""Local private-data / secret scanner for the publication candidate.

This is a deliberate, documented approximation: the packaging host had no
gitleaks / trufflehog / detect-secrets available. It scans text files only and
reports findings; exit code 1 means findings were found.

Usage: python3 tools/scan_private.py [root]
"""
from __future__ import annotations
import os, re, sys
from pathlib import Path

PATTERNS = [
    ("private_key_block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("github_pat", re.compile(r"\b(?:ghp_|github_pat_)[A-Za-z0-9_]{20,}")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{8,}")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{6,}")),
    # /home/labuser is the documented placeholder; /home/private is an intentional
    # synthetic fixture used by the upstream negative tests ("must-not-escape").
    ("private_home_path", re.compile(r"/home/(?!(?:labuser|private)\b)[a-z][a-z0-9_-]{2,}")),
    ("real_hostname", re.compile(r"\bvps-[0-9a-f]{4,}\b")),
    ("tailnet_name", re.compile(r"\b[a-z0-9-]+\.tail[0-9a-f]{4,}\.ts\.net\b")),
    ("email_like", re.compile(r"\b[A-Za-z0-9._%+\-]+@(?!example\.com\b)[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")),
    ("nonloopback_ipv4", re.compile(r"\b(?!(?:127\.0\.0\.1|0\.0\.0\.0|255\.255\.255\.255|192\.0\.2\.)\b)(?:\d{1,3}\.){3}\d{1,3}\b")),
    ("owner_name", re.compile(r"\bMark\b")),
]

TEXT_EXT = {".py", ".js", ".mjs", ".cjs", ".ts", ".json", ".md", ".txt", ".html",
            ".css", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".sh", ".env", ".example"}
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv"}

def scan(root: Path):
    findings = []
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            p = Path(dirpath) / name
            if p.suffix.lower() not in TEXT_EXT and name != ".env.example":
                continue
            try:
                text = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            scanned += 1
            for label, rx in PATTERNS:
                for m in rx.finditer(text):
                    line = text.count("\n", 0, m.start()) + 1
                    findings.append((str(p.relative_to(root)), line, label, m.group(0)[:40]))
    return scanned, findings

def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    scanned, findings = scan(root)
    print(f"scanned_text_files={scanned} findings={len(findings)}")
    for rel, line, label, sample in findings:
        print(f"  {rel}:{line}: {label}: {sample!r}")
    return 1 if findings else 0

if __name__ == "__main__":
    raise SystemExit(main())
