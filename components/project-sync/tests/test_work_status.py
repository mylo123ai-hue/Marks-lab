import json
import os
import subprocess
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

import work_status as ws


class FakeRunner:
    def __init__(self, timeout=False, rc=0):
        self.calls = []
        self.timeout = timeout
        self.rc = rc
    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if self.timeout:
            raise subprocess.TimeoutExpired(argv, kwargs.get('timeout'))
        return subprocess.CompletedProcess(argv, self.rc, '', '')


class WorkStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / 'state'
        self.jobs = self.root / 'jobs'
        self.jobs.mkdir()
        self.plan = self.root / 'build_plan.json'
        self.go = self.state / 'go_work.json'
        self.ledger = self.state / 'work_status_delivery.json'
        self.runner = FakeRunner()
        self.patchers = [
            patch.object(ws, 'STATE', self.state), patch.object(ws, 'GO_FILE', self.go),
            patch.object(ws, 'LEDGER_FILE', self.ledger), patch.object(ws, 'CODE1_JOBS', self.jobs),
            patch.object(ws, 'BUILD_PLAN', self.plan), patch.object(ws, 'discord_config', lambda: ('user:fake', 'default')),
        ]
        for p in self.patchers: p.start()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(lambda: [p.stop() for p in self.patchers])

    def run_tick(self, t, process=lambda pid: True):
        ws.tick(t, runner=self.runner, process_check=process, go_path=self.go, ledger_path=self.ledger, code1_root=self.jobs, plan_path=self.plan)

    def messages(self):
        return [c[0][c[0].index('--message') + 1] for c in self.runner.calls]

    def write_plan(self, jobs):
        self.plan.write_text(json.dumps({'schema_version': 1, 'enabled': True, 'jobs': jobs}))

    def write_code(self, record, dirname='job'):
        d = self.jobs / dirname; d.mkdir(exist_ok=True)
        (d / 'job.json').write_text(json.dumps(record))

    def record(self, **kw):
        v = {'id': 'CODE1-0001', 'launch_id': 'work-status:abc', 'title': 'Safe title',
             'status': 'RUNNING', 'owner_pid': 987, 'discord_preference': False,
             'created_at': ws.stamp(1001)}
        v.update(kw); return v

    def activate(self, t=1000): self.run_tick(t)

    def start(self, t=1000, ident='go-1'):
        ws.mutate_go(Namespace(command='go-start', id=ident, title='Example task'), t, self.runner)

    def test_go_started_once_and_duplicate_ticks(self):
        self.start()
        self.run_tick(1001); self.run_tick(1002)
        self.assertEqual(self.messages().count('STARTED · Example task'), 1)
        self.assertTrue(all(c[0][1:4] == ['message', 'send', '--channel'] for c in self.runner.calls))

    def test_go_heartbeat_progress_only_after_activity(self):
        self.start()
        self.run_tick(1300)
        self.assertFalse(any(m.startswith('IN PROGRESS') for m in self.messages()))
        ws.mutate_go(Namespace(command='go-heartbeat', id='go-1'), 1301, self.runner)
        self.assertTrue(any(m.startswith('IN PROGRESS · Example task') for m in self.messages()))
        n = len(self.messages()); self.run_tick(1600)
        self.assertEqual(len(self.messages()), n)
        ws.mutate_go(Namespace(command='go-heartbeat', id='go-1'), 1601, self.runner)
        self.run_tick(1901)
        self.assertEqual(sum(m.startswith('IN PROGRESS') for m in self.messages()), 2)

    def test_go_expiry_once_then_silence(self):
        self.start(); self.run_tick(1420); self.run_tick(1500)
        self.assertEqual(sum(m.startswith('ACTION REQUIRED · Example task') for m in self.messages()), 1)

    def test_go_terminal_once(self):
        self.start()
        ws.mutate_go(Namespace(command='go-terminal', id='go-1', result='FINISHED', detail=None), 1001, self.runner)
        self.run_tick(1002)
        self.assertEqual(self.messages().count('FINISHED · Example task'), 1)

    def test_conflicting_go_fails_closed(self):
        self.start()
        with self.assertRaises(ValueError):
            ws.mutate_go(Namespace(command='go-start', id='go-2', title='Conflict'), 1001, self.runner)
        self.assertEqual(json.loads(self.go.read_text())['record']['id'], 'go-1')

    def test_live_code1_start_and_300_second_progress(self):
        self.activate()
        self.write_plan([]); self.write_code(self.record())
        self.run_tick(1002)
        self.assertTrue(any(m.startswith('STARTED · Safe title') for m in self.messages()))
        self.run_tick(1302)
        self.assertTrue(any(m.startswith('IN PROGRESS · Safe title') for m in self.messages()))

    def test_dead_missing_or_ambiguous_owner_action_once(self):
        self.activate(); self.write_plan([]); self.write_code(self.record(owner_pid=0))
        self.run_tick(1002); self.run_tick(1003)
        self.assertEqual(sum(m.startswith('ACTION REQUIRED · Safe title') for m in self.messages()), 1)
        self.assertNotIn('STARTED · Safe title', self.messages())

    def test_missing_and_dead_owner_process_action(self):
        self.activate(); self.write_plan([]); self.write_code(self.record())
        self.run_tick(1002, process=lambda pid: False); self.run_tick(1003, process=lambda pid: False)
        self.assertEqual(sum(m.startswith('ACTION REQUIRED · Safe title') for m in self.messages()), 1)

    def test_terminal_code1_mappings(self):
        self.activate(); self.write_plan([])
        for i, status in enumerate(('PASS', 'FAIL', 'NEEDS_REVIEW')):
            self.write_code(self.record(id=f'C{i}', launch_id=f'work-status:{i}', status=status, owner_pid=None), str(i))
        self.run_tick(1002)
        self.assertTrue(any(m.startswith('FINISHED · Safe title') for m in self.messages()))
        self.assertTrue(any(m.startswith('BLOCKED · Safe title') for m in self.messages()))
        self.assertTrue(any(m.startswith('ACTION REQUIRED · Safe title') for m in self.messages()))

    def test_waiting_queued_silence(self):
        self.activate(); self.write_plan([])
        for status in ('WAITING', 'QUEUED'):
            self.write_code(self.record(status=status, launch_id=f'work-status:{status}'), dirname=status)
        self.run_tick(1002)
        self.assertEqual(self.messages(), [])

    def test_discord_preference_suppresses(self):
        self.activate(); self.write_plan([]); self.write_code(self.record(status='PASS', discord_preference=True))
        self.run_tick(1002); self.assertEqual(self.messages(), [])

    def test_pre_activation_history_ignored(self):
        self.activate(1100); self.write_plan([]); self.write_code(self.record(created_at=ws.stamp(900)))
        self.run_tick(1101); self.assertEqual(self.messages(), [])

    def test_dispatching_launch_grace(self):
        self.activate()
        job = {'id':'BM-1', 'title':'Build title', 'state':'DISPATCHING', 'launch_id':'launch-1', 'updated_at':ws.stamp(1000)}
        self.write_plan([job]); self.run_tick(1089)
        self.assertEqual(self.messages(), [])
        self.run_tick(1090); self.run_tick(1100)
        self.assertEqual(sum(m.startswith('ACTION REQUIRED · Build title') for m in self.messages()), 1)

    def test_timeout_is_unconfirmed_and_never_retried(self):
        self.runner.timeout = True
        self.start(); self.runner.timeout = False
        self.run_tick(1001)
        ledger = json.loads(self.ledger.read_text())
        self.assertEqual(sum(e['status'] == 'UNCONFIRMED' for e in ledger['events']), 1)
        self.assertEqual(len(self.runner.calls), 1)

    def test_stale_sending_converts_without_resend(self):
        self.activate()
        l = json.loads(self.ledger.read_text())
        l['events'].append({'id':ws.event_id('go:crash:STARTED'), 'status':'SENDING', 'created_at':ws.stamp(1000), 'message':'STARTED · crash'})
        ws.atomic_json(self.ledger, l); before=len(self.runner.calls)
        self.run_tick(1001)
        l2=json.loads(self.ledger.read_text())
        self.assertEqual(next(e for e in l2['events'] if e['message']=='STARTED · crash')['status'], 'UNCONFIRMED')
        self.assertEqual(len(self.runner.calls), before)

    def test_delivery_ledger_bounded(self):
        self.activate()
        l=json.loads(self.ledger.read_text())
        for i in range(255):
            l['events'].append({'id':str(i), 'status':'SENT', 'created_at':ws.stamp(1000+i), 'message':'bounded'})
        ws.atomic_json(self.ledger, l)
        ws.mutate_go(Namespace(command='go-start', id='fresh', title='Fresh'), 2000, self.runner)
        self.assertLessEqual(len(json.loads(self.ledger.read_text())['events']), 256)

    def test_atomic_files_mode_0600_and_schema(self):
        from unittest.mock import patch as mock_patch
        real_replace = os.replace
        calls = []
        def track_replace(src, dst):
            calls.append((src, dst)); return real_replace(src, dst)
        with mock_patch.object(ws.os, 'replace', side_effect=track_replace):
            self.run_tick(1000)
        for p in (self.go, self.ledger):
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)
        self.assertFalse(list(self.state.glob('*.tmp')))
        self.assertGreaterEqual(len(calls), 2)

    def test_runner_only_openclaw_message_send(self):
        self.start()
        argv=self.runner.calls[0][0]
        self.assertEqual(argv[:5], [ws.OPENCLAW_BIN, 'message', 'send', '--channel', 'discord'])
        self.assertNotIn('agent', argv)
        self.assertNotIn('codex', ' '.join(argv).lower())

    def test_two_records_same_launch_ambiguous(self):
        self.activate()
        self.write_plan([{'id':'BM-1','title':'Build title','state':'RUNNING','launch_id':'launch-1','updated_at':ws.stamp(1000)}])
        self.write_code(self.record(id='C1', launch_id='launch-1'), 'one')
        self.write_code(self.record(id='C2', launch_id='launch-1'), 'two')
        self.run_tick(1002); self.run_tick(1003)
        self.assertEqual(sum(m.startswith('ACTION REQUIRED · Build title') for m in self.messages()), 1)

    def hal_sync_files(self, ident, objective='Bargain Hunter', result=None, status='BLOCKED'):
        root = self.state / 'hal-project-sync'; root.mkdir(parents=True, exist_ok=True)
        (root / f'{ident}.request.json').write_text(json.dumps({'objective': objective}))
        task = {'schema_version': 1, 'task_id': ident, 'phase': 'LGM', 'status': status,
                'finished_at': '2026-10-13T00:00:00Z', 'result': result}
        (root / f'{ident}.json').write_text(json.dumps(task))

    def test_hal_notice_status_mappings_and_source_details(self):
        expected = {
            'DONE': 'Bargain Hunter — Completed\nThree offers were verified. Next: review the verified shortlist',
            'FINISHED': 'Bargain Hunter — Completed\nThree offers were verified. Next: review the verified shortlist',
            'ACTION_REQUIRED': 'Bargain Hunter — Needs your decision\nVerification is complete; owner choice is needed. Next: choose an offer',
            'BLOCKED': "Bargain Hunter — Couldn't finish\nThe search could not be completed; cause unspecified.",
        }
        for status, message in expected.items():
            with self.subTest(status=status):
                summary, action = {
                    'DONE': ('Three offers were verified.', 'review the verified shortlist'),
                    'FINISHED': ('Three offers were verified.', 'review the verified shortlist'),
                    'ACTION_REQUIRED': ('Verification is complete; owner choice is needed.', 'choose an offer'),
                    'BLOCKED': ('The search could not be completed; cause unspecified.', None),
                }[status]
                self.assertEqual(ws.format_hal_task_notice(
                    'Bargain Hunter', status, summary, action), message)
        self.assertEqual(ws.format_hal_task_notice('Task', 'SURPRISE', 'Done'),
                         'Task — Status update\nDone')

    def test_hal_notice_missing_or_malformed_metadata_uses_honest_fallback(self):
        ident = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
        self.hal_sync_files(ident, objective=None, result={'summary': [], 'next_action': {'x': 1}})
        self.assertEqual(ws.hal_task_notice(ident, 'BLOCKED'),
                         "Project sync task — Couldn't finish\nDetails available at sync.")
        (self.state / 'hal-project-sync' / f'{ident}.request.json').write_text('{broken')
        (self.state / 'hal-project-sync' / f'{ident}.json').write_text('{broken')
        self.assertEqual(ws.hal_task_notice(ident, 'BLOCKED'),
                         "Project sync task — Couldn't finish\nDetails available at sync.")
        self.assertEqual(ws.format_hal_task_notice(None, 'DONE', None, ''),
                         'Project sync task — Completed\nDetails available at sync.')

    def test_hal_notice_rejects_raw_summary_with_invalid_structure_marker(self):
        ident = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
        raw = '{"task_status": "DONE", "summary": "SECRET RAW RESPONSE"}'
        normalized = {'summary': raw, 'verified': [], 'unknown': [
            'HAL response did not provide a valid structured terminal result.'],
            'recommendation': None, 'next_action': 'SECRET ACTION',
            'artifact_ref': f'artifacts/{ident}.json'}
        self.hal_sync_files(ident, result=normalized, status='BLOCKED')
        message = ws.hal_task_notice(ident, 'BLOCKED')
        self.assertEqual(message, "Bargain Hunter — Couldn't finish\nDetails available at sync.")
        self.assertNotIn('SECRET RAW RESPONSE', message)
        self.assertNotIn('SECRET ACTION', message)

    def test_hal_notice_rejects_status_mismatch_and_malformed_task_record(self):
        ident = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
        normalized = {'summary': 'Three offers were verified.', 'verified': ['offer A'],
                      'unknown': [], 'recommendation': None, 'next_action': 'choose an offer',
                      'artifact_ref': f'artifacts/{ident}.json'}
        self.hal_sync_files(ident, result=normalized, status='ACTION_REQUIRED')
        self.assertEqual(ws.hal_task_notice(ident, 'BLOCKED'),
                         "Bargain Hunter — Couldn't finish\nDetails available at sync.")
        task_path = self.state / 'hal-project-sync' / f'{ident}.json'
        task = json.loads(task_path.read_text())
        del task['finished_at']
        task_path.write_text(json.dumps(task))
        self.assertEqual(ws.hal_task_notice(ident, 'ACTION_REQUIRED'),
                         'Bargain Hunter — Needs your decision\nDetails available at sync.')

    def test_hal_notice_sanitizes_untrusted_content_and_caps_lengths(self):
        ident = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
        dangerous = ('@everyone @here <@123456> <@&654321> <#112233> **bold** `code` '
                     'api_key=supersecret AWS_SECRET_ACCESS_KEY=othersecret /opt/lab/private.txt '
                     'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa\nsecond line')
        message = ws.format_hal_task_notice(dangerous * 20, 'BLOCKED', dangerous * 20, dangerous * 20)
        self.assertLessEqual(len(message), 350)
        self.assertNotIn('@everyone', message)
        self.assertNotIn('@here', message)
        self.assertNotRegex(message, r'<[@#]')
        self.assertNotIn('supersecret', message)
        self.assertNotIn('othersecret', message)
        self.assertNotIn('/home/', message)
        self.assertNotIn('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', message)
        self.assertNotIn('\nsecond line', message)
        self.assertIn('\\*\\*bold\\*\\*', message)
        self.assertIn('\\`code\\`', message)

    def test_hal_terminal_reads_metadata_sends_once_and_keeps_ledger_semantics(self):
        ident = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
        self.hal_sync_files(ident, 'Bargain Hunter', {
            'summary': 'Verification is complete; owner choice is needed.', 'verified': ['offer A'],
            'unknown': [], 'recommendation': None, 'next_action': 'choose an offer',
            'artifact_ref': f'artifacts/{ident}.json'}, status='ACTION_REQUIRED')
        self.assertEqual(ws.hal_task_terminal(ident, 'ACTION_REQUIRED', ts=1000,
                                              runner=self.runner, ledger_path=self.ledger), 'SENT')
        self.assertEqual(ws.hal_task_terminal(ident, 'ACTION_REQUIRED', ts=1001,
                                              runner=self.runner, ledger_path=self.ledger), 'SENT')
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.messages(), [
            'Bargain Hunter — Needs your decision\nVerification is complete; owner choice is needed. Next: choose an offer'])
        self.assertNotIn(ident, self.messages()[0])
        self.assertNotRegex(self.messages()[0], r'@(?:everyone|here|!?\d+|&\d+)')
        argv = self.runner.calls[0][0]
        self.assertEqual(argv[argv.index('--target') + 1], 'user:fake')
        self.assertEqual(argv[argv.index('--account') + 1], 'default')
        ledger = json.loads(self.ledger.read_text())
        self.assertEqual(len(ledger['events']), 1)
        self.assertEqual(ledger['events'][0]['id'], ws.event_id(f'hal-task:{ident}'))
        self.assertNotIn(ident, ledger['events'][0]['message'])

    def test_hal_terminal_failure_and_timeout_are_recorded_without_retry(self):
        ident = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
        self.hal_sync_files(ident, result={'summary': 'The search could not be completed; cause unspecified.',
            'verified': [], 'unknown': [], 'recommendation': None, 'next_action': None,
            'artifact_ref': f'artifacts/{ident}.json'}, status='BLOCKED')
        self.runner.rc = 1
        self.assertEqual(ws.hal_task_terminal(ident, 'BLOCKED', ts=1000,
                                              runner=self.runner, ledger_path=self.ledger), 'FAILED')
        self.runner.rc = 0
        self.assertEqual(ws.hal_task_terminal(ident, 'BLOCKED', ts=1001,
                                              runner=self.runner, ledger_path=self.ledger), 'FAILED')
        self.assertEqual(len(self.runner.calls), 1)
        ledger = json.loads(self.ledger.read_text())
        self.assertEqual(ledger['events'][0]['status'], 'FAILED')

        timeout_id = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc'
        self.hal_sync_files(timeout_id, result={'summary': 'Three offers were verified.',
            'verified': ['offer A'], 'unknown': [], 'recommendation': None,
            'next_action': 'review the offers', 'artifact_ref': f'artifacts/{timeout_id}.json'}, status='DONE')
        self.runner.timeout = True
        self.assertEqual(ws.hal_task_terminal(timeout_id, 'FINISHED', ts=1002,
                                              runner=self.runner, ledger_path=self.ledger), 'UNCONFIRMED')
        self.runner.timeout = False
        self.assertEqual(ws.hal_task_terminal(timeout_id, 'FINISHED', ts=1003,
                                              runner=self.runner, ledger_path=self.ledger), 'UNCONFIRMED')
        self.assertEqual(len(self.runner.calls), 2)
        ledger = json.loads(self.ledger.read_text())
        self.assertEqual(sum(e['status'] == 'UNCONFIRMED' for e in ledger['events']), 1)
        sent_messages = [call[0][call[0].index('--message') + 1] for call in self.runner.calls]
        self.assertTrue(all(timeout_id not in message for message in sent_messages))


if __name__ == '__main__': unittest.main(verbosity=2)
