#!/usr/bin/env python3
"""Publish a sanitized, evidence-backed daily journal entry without dependencies."""
from __future__ import annotations

import argparse
from datetime import date
import html
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

import build

ROOT = Path(__file__).resolve().parents[1]
SAFE_CHARS = re.compile(r"^[A-Za-z0-9 .,;:!?()'’\"&–—-]+$")
SECRET = re.compile(
    r"(?i)\b(?:api[ _-]?key|access[ _-]?token|refresh[ _-]?token|password|passwd|secret|bearer|authorization|cookie|private[ _-]?key)\b"
)
URL_OR_HOST = re.compile(r"(?i)(?:https?\s*:|\bwww\s*\.|\b[a-z0-9-]+\.(?:com|net|org|io|dev|local|internal)\b)")
ENDPOINT = re.compile(r"(?i)\b(?:localhost|127(?:\.\d{1,3}){3}|0\.0\.0\.0|(?:\d{1,3}\.){3}\d{1,3})(?::\d{1,5})?\b|\b[a-z0-9.-]+:\d{2,5}\b")
UUID = re.compile(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\b")
PRIVATE_ID = re.compile(r"(?i)\b(?:task|job|run|session|request|user|account)[ #:_-]*[a-z0-9][a-z0-9-]{4,}\b")
ID_NUMBER = re.compile(r"(?i)\b(?:id|uid|pid)[ #:_-]*\d{4,}\b")
OPAQUE_TOKEN = re.compile(r"\b[A-Za-z0-9_-]{24,}\b")
MAX_INPUT = 48_000
EVIDENCE_CLASSES = {"PROJECT_SYNC", "CODE3", "LAB_CHANGE"}
EVIDENCE_STATUSES = {"DONE", "VERIFIED"}


class PublishError(ValueError):
    """Raised when a payload cannot be safely published."""


class RollbackError(RuntimeError):
    """Raised when rollback itself fails and recovery files must be retained."""


def _safe_text(value, field, maximum, *, allow_empty=False):
    if not isinstance(value, str):
        raise PublishError(f"{field} must be text")
    value = value.strip()
    if not value and not allow_empty:
        raise PublishError(f"{field} must not be empty")
    if len(value) > maximum:
        raise PublishError(f"{field} exceeds {maximum} characters")
    if (SECRET.search(value) or URL_OR_HOST.search(value) or ENDPOINT.search(value)
            or UUID.search(value) or PRIVATE_ID.search(value) or ID_NUMBER.search(value)
            or OPAQUE_TOKEN.search(value)):
        raise PublishError(f"{field} contains private or credential-like material")
    if not SAFE_CHARS.fullmatch(value):
        raise PublishError(f"{field} contains characters outside the public-safe allowlist")
    return value


def _exact_keys(value, expected, field):
    if not isinstance(value, dict) or set(value) != set(expected):
        raise PublishError(f"{field} must contain exactly: {', '.join(expected)}")


def validate(payload):
    """Validate and sanitize a decoded payload; evidence metadata is never retained."""
    _exact_keys(payload, ("date", "timezone", "title", "summary", "sections"), "payload")
    date_text = payload["date"]
    if not isinstance(date_text, str):
        raise PublishError("date must be an ISO date string")
    try:
        parsed_date = date.fromisoformat(date_text)
    except ValueError as exc:
        raise PublishError("date must be a valid ISO date (YYYY-MM-DD)") from exc
    if parsed_date.isoformat() != date_text:
        raise PublishError("date must use YYYY-MM-DD format")
    if payload["timezone"] != "Europe/London":
        raise PublishError("timezone must be Europe/London")

    title = _safe_text(payload["title"], "title", 120)
    summary = _safe_text(payload["summary"], "summary", 240)
    sections = payload["sections"]
    if not isinstance(sections, list) or len(sections) > 20:
        raise PublishError("sections must be an array with at most 20 entries")
    sanitized_sections = []
    for idx, section in enumerate(sections):
        field = f"sections[{idx}]"
        _exact_keys(section, ("title", "paragraphs", "evidence_refs"), field)
        section_title = _safe_text(section["title"], f"{field}.title", 100)
        paragraphs = section["paragraphs"]
        if not isinstance(paragraphs, list) or len(paragraphs) > 20:
            raise PublishError(f"{field}.paragraphs must be an array with at most 20 entries")
        safe_paragraphs = [_safe_text(p, f"{field}.paragraphs[{n}]", 1200)
                           for n, p in enumerate(paragraphs)]
        refs = section["evidence_refs"]
        if not isinstance(refs, list) or len(refs) > 50:
            raise PublishError(f"{field}.evidence_refs must be an array with at most 50 entries")
        safe_descriptions = []
        for n, item in enumerate(refs):
            ref_field = f"{field}.evidence_refs[{n}]"
            _exact_keys(item, ("source_class", "status", "description"), ref_field)
            if not isinstance(item["source_class"], str) or item["source_class"] not in EVIDENCE_CLASSES:
                raise PublishError(f"{ref_field}.source_class is not allowed")
            if not isinstance(item["status"], str) or item["status"] not in EVIDENCE_STATUSES:
                raise PublishError(f"{ref_field}.status must be DONE or VERIFIED")
            safe_descriptions.append(_safe_text(item["description"], f"{ref_field}.description", 180))
        sanitized_sections.append({
            "title": section_title,
            "paragraphs": safe_paragraphs,
            "evidence": safe_descriptions,
        })

    # Empty sections are not activity. Quiet days are successful no-ops.
    meaningful = [s for s in sanitized_sections if s["paragraphs"]]
    if not meaningful:
        return {"date": date_text, "quiet": True}
    if not any(s["evidence"] for s in meaningful):
        raise PublishError("meaningful sections require at least one verified evidence reference")
    for section in meaningful:
        if not section["evidence"]:
            raise PublishError("every published section requires verified evidence")
    return {"date": date_text, "title": title, "summary": summary, "sections": meaningful, "quiet": False}


def _esc(value):
    return html.escape(value, quote=True)


def render_post(post):
    day = post["date"]
    sections = []
    for section in post["sections"]:
        paragraphs = "\n".join(f"<p>{_esc(p)}</p>" for p in section["paragraphs"])
        evidence = "\n".join(f"<li>{_esc(item)}</li>" for item in section["evidence"])
        sections.append(
            f"<section><h2>{_esc(section['title'])}</h2>{paragraphs}"
            f"<aside class=\"source-note\"><strong>Evidence basis</strong><ul>{evidence}</ul></aside></section>"
        )
    return f'''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="description" content="{_esc(post['summary'])}">
  <title>{_esc(post['title'])} · OpenClaw Lab Notes</title>
  <link rel="stylesheet" href="../assets/site.css">
</head>
<body>
  <a class="skip-link" href="#main">Skip to content</a>
  <header class="site-header"><a class="brand" href="../index.html"><span class="brand-mark" aria-hidden="true">OL</span><span>OpenClaw Lab <span class="brand-sub">Field notes</span></span></a><nav aria-label="Main navigation"><a href="../index.html">All posts</a><a href="../index.html#about">About</a></nav></header>
  <main id="main" class="post-shell"><article class="post"><a class="back-link" href="../index.html">← All posts</a>
    <header class="post-header"><p class="eyebrow">Daily journal</p><h1>{_esc(post['title'])}</h1><p class="post-meta"><time datetime="{day}">{day}</time> <span aria-hidden="true">·</span> { _esc(post['summary']) }</p></header>
    <div class="post-body">{''.join(sections)}</div>
  </article></main>
  <footer class="site-footer"><span>OpenClaw Lab Notes</span><span>Daily journal · static edition</span></footer>
</body>
</html>
'''


def _index_entry(post):
    day = post["date"]
    href = f"posts/{day}-daily-lab-journal.html"
    return (f'<li class="post-card" data-daily-journal="{day}"><a href="{href}">'
            f'<span class="card-top"><span class="eyebrow">Daily journal</span>'
            f'<span class="card-arrow" aria-hidden="true">↗</span></span>'
            f'<h3>{_esc(post["title"])}</h3><p>{_esc(post["summary"])}</p>'
            f'<time class="card-date" datetime="{day}">{day}</time></a></li>')


def update_index(index, post):
    day = post["date"]
    href = f"posts/{day}-daily-lab-journal.html"
    # Remove every prior generated card for this date and any exact-link duplicate.
    card_re = re.compile(r"<li\b[^>]*>.*?</li>", re.DOTALL | re.IGNORECASE)
    cards = list(card_re.finditer(index))
    for match in reversed(cards):
        card = match.group(0)
        if f'data-daily-journal="{day}"' in card or f'href="{href}"' in card:
            index = index[:match.start()] + index[match.end():]
    marker = '<ol class="post-grid">'
    if index.count(marker) != 1:
        raise PublishError("index does not contain exactly one post list")
    return index.replace(marker, marker + _index_entry(post), 1)


def _replace(source, destination):
    os.replace(source, destination)


def _commit(replacements, work):
    """Replace several site artifacts with rollback copies for any partial failure."""
    backups = {}
    installed = []
    try:
        for i, (staged, target) in enumerate(replacements):
            target.parent.mkdir(parents=True, exist_ok=True)
            backup = work / f"old-{i}"
            if target.exists():
                _replace(target, backup)
                backups[target] = backup
            _replace(staged, target)
            installed.append(target)
    except Exception as cause:
        rollback_errors = []
        for target in reversed([t for _, t in replacements]):
            if target in installed and target.exists():
                try:
                    if target.is_dir():
                        shutil.rmtree(target)
                    else:
                        target.unlink()
                except OSError as exc:
                    rollback_errors.append(exc)
            backup = backups.get(target)
            if backup is not None and backup.exists():
                try:
                    _replace(backup, target)
                except OSError as exc:
                    rollback_errors.append(exc)
        if rollback_errors:
            raise RollbackError(f"publication failed; rollback incomplete, recovery files retained at {work}") from cause
        raise


def publish(payload, *, dry_run=False, root=ROOT):
    """Validate, stage, and publish. Returns a small result with no evidence metadata."""
    root = Path(root)
    if isinstance(payload, (bytes, bytearray)):
        if len(payload) > MAX_INPUT:
            raise PublishError("input exceeds size limit")
        try:
            payload = json.loads(payload, object_pairs_hook=_unique_object)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PublishError("input must be one valid JSON document") from exc
    elif isinstance(payload, str):
        if len(payload.encode("utf-8")) > MAX_INPUT:
            raise PublishError("input exceeds size limit")
        try:
            payload = json.loads(payload, object_pairs_hook=_unique_object)
        except json.JSONDecodeError as exc:
            raise PublishError("input must be one valid JSON document") from exc
    post = validate(payload)
    if post["quiet"]:
        return {"status": "QUIET", "date": post["date"], "changed": False}
    site = root / "site"
    index_path = site / "index.html"
    post_path = site / "posts" / f"{post['date']}-daily-lab-journal.html"
    original_index = index_path.read_text(encoding="utf-8")
    new_index = update_index(original_index, post)
    post_html = render_post(post)

    work = Path(tempfile.mkdtemp(prefix=".daily-publish-", dir=root))
    retain_work = False
    try:
        staged_site = work / "site"
        shutil.copytree(site, staged_site)
        staged_post = staged_site / "posts" / post_path.name
        staged_post.write_text(post_html, encoding="utf-8", newline="\n")
        (staged_site / "index.html").write_text(new_index, encoding="utf-8", newline="\n")
        staged_dist = work / "dist"
        build.build_site(staged_site, staged_dist)
        if dry_run:
            return {"status": "DRY_RUN", "date": post["date"], "changed": False}
        _commit(((staged_post, post_path), (staged_site / "index.html", index_path),
                 (staged_dist, root / "dist")), work)
    except RollbackError:
        retain_work = True
        raise
    finally:
        if not retain_work:
            shutil.rmtree(work, ignore_errors=True)
    return {"status": "PUBLISHED", "date": post["date"], "changed": True,
            "post": f"site/posts/{post_path.name}"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", default="-", help="JSON file, or - for stdin")
    parser.add_argument("--dry-run", action="store_true", help="validate and render without changing files")
    args = parser.parse_args(argv)
    try:
        if args.input == "-":
            raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        else:
            with Path(args.input).open("rb") as stream:
                raw = stream.read(MAX_INPUT + 1)
        result = publish(raw, dry_run=args.dry_run)
    except (PublishError, RollbackError, OSError, shutil.Error) as exc:
        print(f"daily_publish: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PublishError("input contains a duplicate JSON field")
        result[key] = value
    return result


if __name__ == "__main__":
    raise SystemExit(main())
