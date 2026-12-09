#!/usr/bin/env python3
"""Deterministic, bounded lifecycle status watcher for GO and CODE1 work."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import stat
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

HOME = Path('/opt/lab')
TOOLS = HOME / '.openclaw/tools'
STATE = HOME / '.openclaw/state'
GO_FILE = STATE / 'go_work.json'
LEDGER_FILE = STATE / 'work_status_delivery.json'
CODE1_JOBS = HOME / '.openclaw/code1/jobs'
BUILD_PLAN = HOME / '.openclaw/code1/build_plan.json'
OPENCLAW_CONFIG = HOME / '.openclaw/openclaw.json'
OPENCLAW_BIN = '/opt/lab/.npm-global/bin/openclaw'
LEASE_SECONDS = 420
PROGRESS_SECONDS = 300
LAUNCH_GRACE_SECONDS = 90
LEDGER_LIMIT = 256
MAX_FILE_BYTES = 262144
HAL_SYNC_MAX_BYTES = 8192


def now_ts() -> float:
    return time.time()


def stamp(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace('+00:00', 'Z')


def parse_stamp(value: Any) -> float:
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError('invalid timestamp')
    return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()


def clean_text(value: Any, limit: int = 96) -> str:
    if not isinstance(value, str):
        raise ValueError('text must be a string')
    value = ''.join(ch if ch.isprintable() and ch not in '\r\n\t' else ' ' for ch in value)
    value = re.sub(r'\s+', ' ', value).strip()
    value = re.sub(r'(?i)(token|password|secret|authorization|api[_ -]?key)\s*[:=]\s*\S+', r'\1=[redacted]', value)
    value = re.sub(r'/(?:home|root)/\S+', '[path]', value)
    value = value[:limit]
    return value or 'work'


def atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + f'.{os.getpid()}.tmp')
    raw = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError('state exceeds size limit')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'wb', closefd=True) as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)
        dfd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def read_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    try:
        info = path.stat()
        if stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError('state file permissions must be 0600')
        if info.st_size > MAX_FILE_BYTES:
            raise ValueError('state exceeds size limit')
        value = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return default
    if not isinstance(value, dict):
        raise ValueError('state root must be an object')
    return value


def validate_go(s: dict[str, Any]) -> dict[str, Any]:
    if set(s) != {'schema_version', 'record'} or s['schema_version'] != 1:
        raise ValueError('invalid GO state schema')
    r = s['record']
    if r is not None:
        keys = {'id', 'title', 'state', 'started_at', 'lease_until', 'last_activity_at', 'last_message_at', 'progress_seq', 'terminal', 'detail'}
        if not isinstance(r, dict) or set(r) != keys:
            raise ValueError('invalid GO record')
        if not isinstance(r['id'], str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}', r['id']):
            raise ValueError('invalid GO id')
        if not isinstance(r['title'], str) or len(r['title']) > 96 or r['state'] not in {'ACTIVE', 'TERMINAL'}:
            raise ValueError('invalid GO title/state')
        for k in ('started_at', 'lease_until', 'last_activity_at', 'last_message_at'):
            if r[k] is not None and (type(r[k]) not in (int, float) or r[k] < 0):
                raise ValueError('invalid GO timestamp')
        if type(r['progress_seq']) is not int or r['progress_seq'] < 0 or r['terminal'] not in (None, 'FINISHED', 'BLOCKED', 'ACTION_REQUIRED'):
            raise ValueError('invalid GO lifecycle')
        if r['detail'] is not None and (not isinstance(r['detail'], str) or len(r['detail']) > 120):
            raise ValueError('invalid GO detail')
    return s


def validate_ledger(s: dict[str, Any]) -> dict[str, Any]:
    if set(s) != {'schema_version', 'activation_time', 'last_now', 'events'} or s['schema_version'] != 1:
        raise ValueError('invalid delivery ledger schema')
    if s['activation_time'] is not None:
        parse_stamp(s['activation_time'])
    if s['last_now'] is not None and (type(s['last_now']) not in (int, float) or s['last_now'] < 0):
        raise ValueError('invalid ledger clock')
    events = s['events']
    if not isinstance(events, list) or len(events) > LEDGER_LIMIT:
        raise ValueError('invalid delivery events')
    for e in events:
        if not isinstance(e, dict) or set(e) != {'id', 'status', 'created_at', 'message'}:
            raise ValueError('invalid delivery event')
        if not isinstance(e['id'], str) or len(e['id']) > 180 or e['status'] not in {'SENDING', 'SENT', 'FAILED', 'UNCONFIRMED'}:
            raise ValueError('invalid delivery event fields')
        if not isinstance(e['created_at'], str) or not isinstance(e['message'], str) or len(e['message']) > 360:
            raise ValueError('invalid delivery event content')
    return s


def fresh_go() -> dict[str, Any]:
    return {'schema_version': 1, 'record': None}


def fresh_ledger(ts: float) -> dict[str, Any]:
    return {'schema_version': 1, 'activation_time': stamp(ts), 'last_now': ts, 'events': []}


def event_id(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:40]


def _hal_notice_text(value: Any, limit: int) -> str:
    """Bound and neutralize untrusted text before placing it in a Discord notice."""
    if not isinstance(value, str):
        return ''
    text = ''.join(ch if ch.isprintable() and ch not in '\r\n\t' else ' ' for ch in value)
    text = re.sub(r'\s+', ' ', text).strip()
    text = re.sub(r'(?i)\b([\w.-]*(?:token|password|secret|authorization|api[_ -]?key|credential|private[_ -]?key|access[_ -]?key)[\w.-]*)\s*[:=]\s*[^\s,;]+', r'\1=[redacted]', text)
    text = re.sub(r'(?i)(?:/home/[^\s]+|/root/[^\s]+|/Users/[^\s]+|/private/[^\s]+|~/?[^\s]*)', '[path]', text)
    text = re.sub(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', '[id]', text, flags=re.I)
    # Discord mentions include both named broadcast mentions and numeric IDs.
    text = re.sub(r'<@!?\d+>|<@&\d+>|<#\d+>', '[mention]', text)
    text = text.replace('@', '@\u200b')
    text = re.sub(r'([\\`*_{}\[\]()<>#!|~])', r'\\\1', text)
    return text[:limit].strip()


def format_hal_task_notice(objective: Any, result: Any, summary: Any,
                           next_action: Any = None) -> str:
    """Pure formatter for a concise, safe PROJECT SYNC terminal notice."""
    status = {'DONE': 'Completed', 'FINISHED': 'Completed',
              'ACTION_REQUIRED': 'Needs your decision',
              'BLOCKED': "Couldn't finish"}.get(result, 'Status update')
    title_text = objective if isinstance(objective, str) else ''
    title_text = re.split(r'(?<=[.!?])\s+', title_text.strip(), maxsplit=1)[0]
    title = _hal_notice_text(title_text, 72) or 'Project sync task'
    detail = _hal_notice_text(summary, 180)
    if not detail:
        detail = 'Details available at sync.'
    action = _hal_notice_text(next_action, 90)
    message = f'{title} — {status}\n{detail}'
    if action:
        message += f' Next: {action}'
    return message[:350]


def hal_task_notice(task_id: str, result: str) -> str:
    """Read the just-committed result and still-present request packet, if valid."""
    root = STATE / 'hal-project-sync'

    def read_bounded(path: Path) -> dict[str, Any]:
        try:
            if path.stat().st_size > HAL_SYNC_MAX_BYTES:
                return {}
            value = json.loads(path.read_text(encoding='utf-8'))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError, UnicodeError):
            return {}

    task = read_bounded(root / f'{task_id}.json')
    request = read_bounded(root / f'{task_id}.request.json')
    objective = request.get('objective')
    task_result = task.get('result')

    # The task record and compact result are persisted data. Only expose their
    # details when they still match the terminal notification and the normalized
    # result contract; malformed/raw HAL payloads must use the neutral fallback.
    status = task.get('status')
    notice_status = result if isinstance(result, str) and result in {
        'DONE', 'FINISHED', 'ACTION_REQUIRED', 'BLOCKED'
    } else 'BLOCKED'
    status_matches = (
        (status == 'DONE' and notice_status in {'DONE', 'FINISHED'}) or
        (status == 'ACTION_REQUIRED' and notice_status == 'ACTION_REQUIRED') or
        (status == 'BLOCKED' and notice_status == 'BLOCKED')
    )
    task_valid = (
        type(task.get('schema_version')) is int and task.get('schema_version') == 1 and
        task.get('task_id') == task_id and isinstance(status, str) and
        status in {'DONE', 'ACTION_REQUIRED', 'BLOCKED'} and
        isinstance(task.get('phase'), str) and task.get('phase') in {'GO', 'LGM'} and
        isinstance(task.get('finished_at'), str)
    )
    result_fields = {'summary', 'verified', 'unknown', 'recommendation', 'next_action', 'artifact_ref'}
    result_valid = (
        isinstance(task_result, dict) and result_fields.issubset(task_result) and
        isinstance(task_result.get('summary'), str) and bool(task_result['summary'].strip()) and
        isinstance(task_result.get('verified'), list) and
        all(isinstance(item, str) for item in task_result['verified']) and
        isinstance(task_result.get('unknown'), list) and
        all(isinstance(item, str) for item in task_result['unknown']) and
        (task_result.get('recommendation') is None or isinstance(task_result.get('recommendation'), str)) and
        (task_result.get('next_action') is None or isinstance(task_result.get('next_action'), str)) and
        isinstance(task_result.get('artifact_ref'), str) and bool(task_result['artifact_ref'].strip()) and
        'HAL response did not provide a valid structured terminal result.' not in task_result.get('unknown', [])
    )
    if not (task_valid and status_matches and result_valid):
        summary = action = None
    else:
        summary = task_result['summary']
        action = task_result['next_action']
    return format_hal_task_notice(objective, notice_status, summary, action)


def discord_config() -> tuple[str | None, str]:
    target = os.environ.get('CODE1_DISCORD_TARGET')
    account = os.environ.get('CODE1_DISCORD_ACCOUNT', 'default')
    if not target:
        try:
            config = json.loads(OPENCLAW_CONFIG.read_text(encoding='utf-8'))
            entry = config.get('plugins', {}).get('entries', {}).get('developer-attention-notifier', {})
            settings = entry.get('config', {}) if isinstance(entry, dict) else {}
            target = settings.get('discordTarget')
            account = settings.get('accountId') or account
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    return (target if isinstance(target, str) and len(target) <= 128 else None,
            account if isinstance(account, str) and len(account) <= 64 else 'default')


def send_discord(message: str, runner: Callable[..., Any] = subprocess.run) -> str:
    target, account = discord_config()
    if not target:
        return 'FAILED'
    argv = [OPENCLAW_BIN, 'message', 'send', '--channel', 'discord', '--target', target,
            '--account', account, '--message', message, '--json']
    try:
        result = runner(argv, capture_output=True, text=True, timeout=180, check=False)
    except subprocess.TimeoutExpired:
        return 'UNCONFIRMED'
    return 'SENT' if getattr(result, 'returncode', 1) == 0 else 'FAILED'


def persist_event(ledger: dict[str, Any], eid: str, message: str, ts: float,
                  runner: Callable[..., Any]) -> str:
    existing = next((e for e in ledger['events'] if e['id'] == eid), None)
    if existing:
        return 'UNCONFIRMED' if existing['status'] == 'SENDING' else existing['status']
    entry = {'id': eid, 'status': 'SENDING', 'created_at': stamp(ts), 'message': message}
    ledger['events'].append(entry)
    ledger['events'] = ledger['events'][-LEDGER_LIMIT:]
    atomic_json(LEDGER_FILE, ledger)
    entry['status'] = send_discord(message, runner)
    atomic_json(LEDGER_FILE, ledger)
    return entry['status']


def hal_task_terminal(task_id: str, result: str, *, ts: float | None = None,
                      runner: Callable[..., Any] = subprocess.run,
                      ledger_path: Path = LEDGER_FILE) -> str:
    """Send one concise completion signal for a durable HAL task result.

    The existing delivery ledger reserves the event as SENDING before any
    external call. A repeated invocation observes the same event and does not
    send again, including after a failed or unconfirmed delivery.
    """
    if not re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', task_id):
        raise ValueError('invalid HAL task id')
    if result not in {'FINISHED', 'BLOCKED', 'ACTION_REQUIRED'}:
        raise ValueError('invalid HAL task result')
    ledger_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(ledger_path.parent, os.O_RDONLY)
    global LEDGER_FILE
    old_ledger = LEDGER_FILE
    LEDGER_FILE = ledger_path
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        current = now_ts() if ts is None else ts
        ledger = validate_ledger(read_json(ledger_path, fresh_ledger(current))) if ledger_path.exists() else fresh_ledger(current)
        eid = event_id(f'hal-task:{task_id}')
        message = hal_task_notice(task_id, result)
        delivery = persist_event(ledger, eid, message, current, runner)
    finally:
        LEDGER_FILE = old_ledger
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    return delivery


def sanitize_reason(value: str | None) -> str:
    return clean_text(value or 'attention required', 100)


def go_message(state: str, title: str, detail: str | None = None, elapsed: int | None = None) -> str:
    if state == 'IN PROGRESS':
        return f'IN PROGRESS · {title} · {max(0, elapsed or 0)}s'
    if state in {'BLOCKED', 'ACTION REQUIRED'}:
        return f'{state} · {title} · {sanitize_reason(detail)}'
    return f'{state} · {title}'


def code1_records(jobs_root: Path = CODE1_JOBS) -> list[dict[str, Any]]:
    rows = []
    if not jobs_root.is_dir():
        return rows
    for d in sorted(jobs_root.iterdir()):
        p = d / 'job.json'
        if not d.is_dir() or not p.is_file():
            continue
        if p.stat().st_size > 1048576:
            raise ValueError('CODE1 job record too large')
        value = json.loads(p.read_text(encoding='utf-8'))
        if not isinstance(value, dict):
            raise ValueError('malformed CODE1 record')
        rows.append(value)
    return rows


def build_jobs(plan_path: Path = BUILD_PLAN) -> list[dict[str, Any]]:
    try:
        plan = json.loads(plan_path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    if not isinstance(plan, dict) or not isinstance(plan.get('jobs'), list) or len(plan['jobs']) > 1000:
        raise ValueError('malformed Build Mode plan')
    return [j for j in plan['jobs'] if isinstance(j, dict) and j.get('state') in {'DISPATCHING', 'RUNNING'}]


def process_is_code1(pid: int) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    try:
        cmd = Path(f'/proc/{pid}/cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
    except OSError:
        return False
    return bool(cmd and ('/opt/lab/.openclaw/code1/code1.py' in cmd or '/opt/lab/.openclaw/code1/bin/code1' in cmd))


def emit_code1(ledger: dict[str, Any], record: dict[str, Any], title: str, state: str,
               ts: float, runner: Callable[..., Any], reason: str | None = None,
               seq: int | None = None, elapsed: int | None = None) -> None:
    jid = record.get('id')
    if not isinstance(jid, str) or len(jid) > 64:
        jid = 'CODE1'
    msg = f'{state} · {clean_text(title)}'
    if state == 'IN PROGRESS':
        msg += f' · {max(0, elapsed or 0)}s'
    if state in {'BLOCKED', 'ACTION REQUIRED'}:
        msg += f' · {sanitize_reason(reason)}'
    elif state == 'FINISHED':
        msg += f' · {clean_text(jid, 64)}/{clean_text(str(record.get("status", "PASS")), 32)}'
    suffix = f':{seq}' if seq is not None else ''
    persist_event(ledger, event_id(f'code1:{jid}:{state}{suffix}'), msg, ts, runner)


def tick_locked(ts: float, runner: Callable[..., Any] = subprocess.run,
                process_check: Callable[[int], bool] = process_is_code1,
                go_path: Path = GO_FILE, ledger_path: Path = LEDGER_FILE,
                code1_root: Path = CODE1_JOBS, plan_path: Path = BUILD_PLAN) -> None:
    global GO_FILE, LEDGER_FILE
    old_go, old_ledger = GO_FILE, LEDGER_FILE
    GO_FILE, LEDGER_FILE = go_path, ledger_path
    try:
        go = validate_go(read_json(go_path, fresh_go()))
        ledger = read_json(ledger_path, fresh_ledger(ts))
        if ledger_path.exists():
            validate_ledger(ledger)
        else:
            ledger = fresh_ledger(ts)
        if ledger['activation_time'] is None:
            ledger['activation_time'] = stamp(ts)
        if not go_path.exists():
            atomic_json(go_path, go)
        if not ledger_path.exists():
            atomic_json(ledger_path, ledger)
        if ledger['last_now'] is not None and ts < ledger['last_now']:
            raise ValueError('clock reversal; watcher fails closed')
        ledger['last_now'] = ts
        stale = False
        for e in ledger['events']:
            if e['status'] == 'SENDING':
                e['status'] = 'UNCONFIRMED'
                stale = True
        if stale:
            atomic_json(ledger_path, ledger)

        g = go['record']
        if g and g['state'] == 'TERMINAL' and g['terminal']:
            terminal_id = event_id(f'go:{g["id"]}:{g["terminal"]}')
            if not any(e['id'] == terminal_id for e in ledger['events']):
                persist_event(ledger, terminal_id, go_message(g['terminal'], g['title'], g['detail']), ts, runner)
        if g and g['state'] == 'ACTIVE':
            start_eid = event_id(f'go:{g["id"]}:STARTED')
            if not any(e['id'] == start_eid for e in ledger['events']):
                persist_event(ledger, start_eid, go_message('STARTED', g['title']), ts, runner)
                g['last_message_at'] = ts
            if ts >= g['lease_until']:
                g['state'] = 'TERMINAL'; g['terminal'] = 'ACTION_REQUIRED'; g['detail'] = 'liveness lease expired'
                eid = event_id(f'go:{g["id"]}:ACTION_REQUIRED')
                persist_event(ledger, eid, go_message('ACTION REQUIRED', g['title'], g['detail']), ts, runner)
                g['last_message_at'] = ts
            elif g['last_activity_at'] > (g['last_message_at'] or g['started_at']) and ts - (g['last_message_at'] or g['started_at']) >= PROGRESS_SECONDS:
                g['progress_seq'] += 1
                elapsed = int(ts - g['started_at'])
                persist_event(ledger, event_id(f'go:{g["id"]}:PROGRESS:{g["progress_seq"]}'), go_message('IN PROGRESS', g['title'], elapsed=elapsed), ts, runner)
                g['last_message_at'] = ts
            atomic_json(go_path, go)

        records = code1_records(code1_root)
        by_launch: dict[str, list[dict[str, Any]]] = {}
        for r in records:
            if isinstance(r.get('launch_id'), str):
                by_launch.setdefault(r['launch_id'], []).append(r)
        activation = parse_stamp(ledger['activation_time'])
        active_build = build_jobs(plan_path)
        managed: dict[str, dict[str, Any]] = {}
        for job in active_build:
            launch = job.get('launch_id')
            if isinstance(launch, str) and launch:
                managed[launch] = job
        candidates: list[tuple[str, dict[str, Any] | None, dict[str, Any], str]] = []
        for launch, job in managed.items():
            title = clean_text(job.get('title', 'Build Mode work'))
            matches = by_launch.get(launch, [])
            if len(matches) == 0:
                if job.get('state') == 'DISPATCHING':
                    try:
                        since = parse_stamp(job.get('updated_at'))
                    except (ValueError, TypeError):
                        since = ts
                    if ts - since >= LAUNCH_GRACE_SECONDS:
                        fake = {'id': 'BM-' + event_id(launch)[:20], 'status': 'ACTION_REQUIRED'}
                        emit_code1(ledger, fake, title, 'ACTION REQUIRED', ts, runner, 'CODE1 launch was not recorded')
                else:
                    fake = {'id': 'BM-' + event_id(launch)[:20], 'status': 'ACTION_REQUIRED'}
                    emit_code1(ledger, fake, title, 'ACTION REQUIRED', ts, runner, 'RUNNING job has no CODE1 record')
                continue
            if len(matches) != 1:
                fake = {'id': 'BM-' + event_id(launch)[:20], 'status': 'ACTION_REQUIRED'}
                emit_code1(ledger, fake, title, 'ACTION REQUIRED', ts, runner, 'launch evidence is ambiguous')
                continue
            candidates.append((launch, job, matches[0], title))
        supervised = sorted({r.get('launch_id') for r in records if isinstance(r.get('launch_id'), str) and r['launch_id'].startswith('work-status:') and r.get('launch_id') not in managed})
        for launch in supervised:
            matches = by_launch.get(launch, [])
            eligible = []
            for r in matches:
                try:
                    if parse_stamp(r.get('created_at', r.get('started'))) >= activation:
                        eligible.append(r)
                except (ValueError, TypeError):
                    continue
            if len(eligible) != 1:
                if eligible:
                    emit_code1(ledger, eligible[0], clean_text(eligible[0].get('title', 'CODE1 work')), 'ACTION REQUIRED', ts, runner, 'launch evidence is ambiguous')
                continue
            r = eligible[0]
            candidates.append((launch, None, r, clean_text(r.get('title', 'CODE1 work'))))
        for launch, job, r, title in candidates:
            try:
                if parse_stamp(r.get('created_at', r.get('started'))) < activation:
                    continue
            except (ValueError, TypeError):
                continue
            if r.get('discord_preference') is True:
                continue
            status = r.get('status')
            if status in {'WAITING', 'QUEUED'}:
                continue
            if status == 'PASS':
                emit_code1(ledger, r, title, 'FINISHED', ts, runner)
                continue
            if status in {'FAIL', 'FAILED', 'BLOCKED'}:
                emit_code1(ledger, r, title, 'BLOCKED', ts, runner, 'CODE1 reported failure')
                continue
            if status in {'NEEDS_REVIEW', 'INTERRUPTED'}:
                emit_code1(ledger, r, title, 'ACTION REQUIRED', ts, runner, 'CODE1 requires review')
                continue
            if status != 'RUNNING':
                emit_code1(ledger, r, title, 'ACTION REQUIRED', ts, runner, 'unknown CODE1 state')
                continue
            pid = r.get('owner_pid')
            if type(pid) is not int or pid <= 0 or not process_check(pid):
                emit_code1(ledger, r, title, 'ACTION REQUIRED', ts, runner, 'CODE1 owner is not verifiably live')
                continue
            jid = r.get('id', 'CODE1')
            start_id = event_id(f'code1:{jid}:STARTED')
            if not any(e['id'] == start_id for e in ledger['events']):
                emit_code1(ledger, r, title, 'STARTED', ts, runner)
                continue
            seq = 1
            related = []
            while True:
                candidate_id = event_id(f'code1:{jid}:PROGRESS:{seq}')
                found = next((e for e in ledger['events'] if e['id'] == candidate_id), None)
                if found is None:
                    break
                related.append(found)
                seq += 1
            start_event = next(e for e in ledger['events'] if e['id'] == start_id)
            last_event = related[-1] if related else start_event
            if ts - parse_stamp(last_event['created_at']) >= PROGRESS_SECONDS:
                try:
                    started_at = parse_stamp(r.get('started', r.get('created_at')))
                except (ValueError, TypeError):
                    started_at = ts
                emit_code1(ledger, r, title, 'IN PROGRESS', ts, runner, seq=seq, elapsed=int(ts - started_at))

        atomic_json(ledger_path, ledger)
    finally:
        GO_FILE, LEDGER_FILE = old_go, old_ledger


def tick(ts: float | None = None, **kwargs: Any) -> None:
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    # flock the state directory so atomic replacement cannot invalidate the lock inode.
    fd = os.open(STATE, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        tick_locked(now_ts() if ts is None else ts, **kwargs)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def mutate_go(args: argparse.Namespace, ts: float, runner: Callable[..., Any]) -> None:
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(STATE, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        go = validate_go(read_json(GO_FILE, fresh_go()))
        if LEDGER_FILE.exists():
            current_ledger = validate_ledger(read_json(LEDGER_FILE, fresh_ledger(ts)))
            if current_ledger['last_now'] is not None and ts < current_ledger['last_now']:
                raise ValueError('clock reversal')
        r = go['record']
        if args.command == 'go-start' and r and r['state'] == 'ACTIVE' and ts >= r['lease_until']:
            r['state'] = 'TERMINAL'; r['terminal'] = 'ACTION_REQUIRED'; r['detail'] = 'liveness lease expired'
            atomic_json(GO_FILE, go)
            expired_ledger = validate_ledger(read_json(LEDGER_FILE, fresh_ledger(ts))) if LEDGER_FILE.exists() else fresh_ledger(ts)
            persist_event(expired_ledger, event_id(f'go:{r["id"]}:ACTION_REQUIRED'), go_message('ACTION REQUIRED', r['title'], r['detail']), ts, runner)
        if args.command == 'go-start':
            ident = args.id
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}', ident):
                raise ValueError('invalid GO id')
            title = clean_text(args.title)
            if r and r['state'] == 'ACTIVE':
                if r['id'] != ident:
                    raise ValueError('conflicting active GO record; refusing replacement')
                tick_locked(ts, runner=runner, go_path=GO_FILE, ledger_path=LEDGER_FILE, code1_root=CODE1_JOBS, plan_path=BUILD_PLAN)
                return
            if r and r['id'] == ident:
                raise ValueError('terminal GO id cannot be reused')
            go['record'] = {'id': ident, 'title': title, 'state': 'ACTIVE', 'started_at': ts,
                            'lease_until': ts + LEASE_SECONDS, 'last_activity_at': ts,
                            'last_message_at': ts, 'progress_seq': 0, 'terminal': None, 'detail': None}
            atomic_json(GO_FILE, go)
            led = validate_ledger(read_json(LEDGER_FILE, fresh_ledger(ts))) if LEDGER_FILE.exists() else fresh_ledger(ts)
            persist_event(led, event_id(f'go:{ident}:STARTED'), go_message('STARTED', title), ts, runner)
            tick_locked(ts, runner=runner, go_path=GO_FILE, ledger_path=LEDGER_FILE, code1_root=CODE1_JOBS, plan_path=BUILD_PLAN)
        elif args.command == 'go-heartbeat':
            if not r or r['state'] != 'ACTIVE' or r['id'] != args.id:
                raise ValueError('no matching active GO record')
            if ts < r['last_activity_at']:
                raise ValueError('clock reversal')
            r['lease_until'] = ts + LEASE_SECONDS
            r['last_activity_at'] = ts
            atomic_json(GO_FILE, go)
            tick_locked(ts, runner=runner, go_path=GO_FILE, ledger_path=LEDGER_FILE, code1_root=CODE1_JOBS, plan_path=BUILD_PLAN)
        else:
            if not r or r['state'] != 'ACTIVE' or r['id'] != args.id:
                raise ValueError('no matching active GO record')
            if ts < r['last_activity_at']:
                raise ValueError('clock reversal')
            r['state'] = 'TERMINAL'; r['terminal'] = args.result
            r['detail'] = clean_text(args.detail, 120) if args.detail else None
            r['last_message_at'] = ts
            atomic_json(GO_FILE, go)
            led = validate_ledger(read_json(LEDGER_FILE, fresh_ledger(ts))) if LEDGER_FILE.exists() else fresh_ledger(ts)
            msg = go_message(args.result, r['title'], r['detail'])
            persist_event(led, event_id(f'go:{r["id"]}:{args.result}'), msg, ts, runner)
            tick_locked(ts, runner=runner, go_path=GO_FILE, ledger_path=LEDGER_FILE, code1_root=CODE1_JOBS, plan_path=BUILD_PLAN)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest='command', required=True)
    a = sub.add_parser('go-start'); a.add_argument('--id', required=True); a.add_argument('--title', required=True)
    a = sub.add_parser('go-heartbeat'); a.add_argument('--id', required=True)
    a = sub.add_parser('go-terminal'); a.add_argument('--id', required=True); a.add_argument('--result', required=True, choices=['FINISHED', 'BLOCKED', 'ACTION_REQUIRED']); a.add_argument('--detail')
    a = sub.add_parser('hal-task-terminal'); a.add_argument('--task-id', required=True); a.add_argument('--result', required=True, choices=['FINISHED', 'BLOCKED', 'ACTION_REQUIRED'])
    sub.add_parser('tick')
    args = p.parse_args(argv)
    try:
        if args.command == 'tick': tick()
        elif args.command == 'hal-task-terminal':
            delivery = hal_task_terminal(args.task_id, args.result)
            print(json.dumps({'notification_status': delivery}))
        else: mutate_go(args, now_ts(), subprocess.run)
    except (ValueError, OSError, json.JSONDecodeError) as e:
        print(f'work_status: {type(e).__name__}', file=sys.stderr)
        return 2
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
