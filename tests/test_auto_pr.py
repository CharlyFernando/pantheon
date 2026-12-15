"""Automatic forge delivery after the final checker."""

import fcntl
import json
import os
import stat
import unittest
from unittest import mock

from env import Env, git
from pantheon import board, elios, store


class AutoPR(Env):
    def setUp(self):
        super().setUp()
        with open(self.config, 'w', encoding='utf-8') as target:
            target.write('[forge]\nauto_pr = true\n')
        self.bin = os.path.join(self.tmp.name, 'bin')
        os.mkdir(self.bin)
        self.calls = os.path.join(self.tmp.name, 'calls')
        script = '''#!/usr/bin/env python3
import json, os, sys
with open(os.environ['FORGE_CALLS'], 'a', encoding='utf-8') as out:
    out.write(json.dumps(sys.argv[1:]) + '\\n')
if os.environ.get('FORGE_FAIL'):
    print('forge failed', file=sys.stderr)
    sys.exit(1)
if 'list' in sys.argv:
    print(os.environ.get('FORGE_LIST', '[]'))
elif sys.argv[0].endswith('gh'):
    print('https://github.com/me/beta/pull/42')
else:
    print('https://code.example.org/team/alpha/-/merge_requests/42')
'''
        for tool in ('gh', 'glab'):
            path = os.path.join(self.bin, tool)
            with open(path, 'w', encoding='utf-8') as target:
                target.write(script)
            os.chmod(path, stat.S_IRWXU)
        self.env_patch = mock.patch.dict(os.environ, {'PATH': self.bin + os.pathsep + os.environ['PATH'], 'FORGE_CALLS': self.calls})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.remote = os.path.join(self.tmp.name, 'remote.git')
        os.mkdir(self.remote)
        git(self.remote, 'init', '--bare', '-q')
        git(self.remote, 'symbolic-ref', 'HEAD', 'refs/heads/main')
        git(self.beta, 'remote', 'set-url', 'origin', self.remote)
        git(self.beta, 'push', '-q', 'origin', 'main')
        git(self.beta, 'symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/main')
        git(self.beta, 'checkout', '-q', '-b', 'feature')
        self.header = board.new_item('X', 'beta', 'Change', 3, forge='github', branch='feature', worktree=self.beta)
        self.header.update(next='qa', commit='abc', reviewer_commit='abc', reviewer_verdict='APPROVED')

    def queue(self):
        header, history = board.apply_post(self.header, '\n## note · human · 2026-01-01T00:00:00Z\n\nChange the behavior.\n', 'qa', None, 'passed', verdict='PASSED', model='qa-model')
        store.write('beta', 'X', header, history)
        return header

    def calls_of_forge(self):
        if not os.path.exists(self.calls):
            return []
        with open(self.calls, encoding='utf-8') as source:
            return [json.loads(line) for line in source]

    def test_final_verdict_creates_once_and_records_mr(self):
        self.assertEqual(self.queue().get('pending_pr'), '1')
        watcher = elios.Elios()
        watcher.open_pending_pr('beta', 'X')
        watcher.open_pending_pr('beta', 'X')
        header, history = store.read('beta', 'X')
        self.assertEqual(header['mr'], '42')
        self.assertIn('https://github.com/me/beta/pull/42', history)
        calls = self.calls_of_forge()
        self.assertEqual(len([c for c in calls if 'create' in c]), 1)
        self.assertIn('feature', calls[-1])
        self.assertIn('beta/X', calls[-1][calls[-1].index('--body') + 1])
        self.assertIn('Change the behavior.', calls[-1][calls[-1].index('--body') + 1])

    def test_summary_removes_local_paths_and_file_urls(self):
        self.queue()
        header, history = store.read('beta', 'X')
        history = history.replace('Change the behavior.', 'Ver /home/ana/code/x.py, ~/code/y y file:///home/ana/z y https://example.org/a/b.')
        store.write('beta', 'X', header, history)
        elios.Elios().open_pending_pr('beta', 'X')
        calls = self.calls_of_forge()
        body = calls[-1][calls[-1].index('--body') + 1]
        self.assertIn('Ver [ruta local], [ruta local] y [ruta local] y https://example.org/a/b.', body)
        self.assertNotIn('file://', body)
        self.assertNotIn('/home/ana', body)

    def test_failure_is_not_retried(self):
        self.queue()
        watcher = elios.Elios()
        with mock.patch.dict(os.environ, {'FORGE_FAIL': '1'}), mock.patch.object(elios, 'notify') as notify:
            watcher.open_pending_pr('beta', 'X')
            watcher.open_pending_pr('beta', 'X')
        notify.assert_called_once()
        header, history = store.read('beta', 'X')
        self.assertEqual(header['next'], 'human')
        self.assertIn('! gh pr list --head feature --state open --json number,url\n', history)
        self.assertEqual(len(self.calls_of_forge()), 1)

    def test_forge_runs_without_board_lock_and_pending_is_consumed(self):
        self.queue()

        def open_request(slug, item, header, history):
            with open(os.path.join(store.repo_dir(slug), '.lock'), 'a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertNotIn('pending_pr', store.read(slug, item)[0])
                fcntl.flock(lock, fcntl.LOCK_UN)
            with store.locked(slug):
                current, current_history = store.read(slug, item)
                current, current_history = board.apply_note(current, current_history, 'human', 'Concurrent note')
                store.write(slug, item, current, current_history)
            return '42', 'https://github.com/me/beta/pull/42'

        with mock.patch.object(elios.forge, 'open_request', side_effect=open_request):
            elios.Elios().open_pending_pr('beta', 'X')
        self.assertEqual(store.read('beta', 'X')[0]['mr'], '42')
        self.assertIn('Concurrent note', store.read('beta', 'X')[1])

    def test_disabled_does_not_call_forge(self):
        self.queue()
        with open(self.config, 'w', encoding='utf-8') as target:
            target.write('[forge]\nauto_pr = false\n')
        elios.Elios().open_pending_pr('beta', 'X')
        self.assertEqual(self.calls_of_forge(), [])

    def test_existing_request_is_reused(self):
        self.queue()
        with mock.patch.dict(os.environ, {'FORGE_LIST': '[{"number": 7, "url": "https://github.com/me/beta/pull/7"}]'}):
            elios.Elios().open_pending_pr('beta', 'X')
        self.assertEqual(store.read('beta', 'X')[0]['mr'], '7')
        self.assertEqual(len(self.calls_of_forge()), 1)

    def test_gitlab_and_reviewer_without_qa(self):
        self.header.update(forge='gitlab', flow='coder,reviewer', next='reviewer')
        header, history = board.apply_post(self.header, '', 'reviewer', None, 'approved', verdict='APPROVED', model='review-model')
        self.assertEqual(header.get('pending_pr'), '1')
        store.write('beta', 'X', header, history)
        elios.Elios().open_pending_pr('beta', 'X')
        self.assertEqual(store.read('beta', 'X')[0]['mr'], '42')
        calls = self.calls_of_forge()
        self.assertIn('--source-branch', calls[-1])
        self.assertIn('feature', calls[-1])
        self.assertEqual(len([c for c in calls if 'create' in c]), 1)

    def test_second_verdict_does_not_queue_after_attempt(self):
        header = self.queue()
        elios.Elios().open_pending_pr('beta', 'X')
        header, history = store.read('beta', 'X')
        header['next'] = 'qa'
        header, _ = board.apply_post(header, history, 'qa', None, 'passed again', verdict='PASSED', model='qa-model')
        self.assertNotIn('pending_pr', header)

    def test_attribution_in_body_blocks_creation(self):
        header = self.queue()
        header, history = store.read('beta', 'X')
        history = history.replace('Change the behavior.', 'Generated with Claude')
        store.write('beta', 'X', header, history)
        with mock.patch.object(elios, 'notify'):
            elios.Elios().open_pending_pr('beta', 'X')
        header, history = store.read('beta', 'X')
        self.assertEqual(header['next'], 'human')
        self.assertIn('atribución a agentes', history)
        self.assertFalse(any('create' in call for call in self.calls_of_forge()))

    def test_existing_mr_skips_the_forge(self):
        header = self.queue()
        header, history = store.read('beta', 'X')
        header['mr'] = '12'
        store.write('beta', 'X', header, history)
        elios.Elios().open_pending_pr('beta', 'X')
        self.assertEqual(self.calls_of_forge(), [])


if __name__ == '__main__':
    unittest.main()
