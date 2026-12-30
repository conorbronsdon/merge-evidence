"""Exercise the real launcher with isolated Git repositories and real children."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

SOURCE = Path(__file__).resolve().parents[1] / 'merge_evidence.py'
EXAMPLE_MANIFEST = SOURCE.parent / 'merge-evidence.example.json'


class LocalCITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='merge-evidence-controls-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / 'checkout with spaces'
        self.root.mkdir()
        (self.root / 'tools').mkdir()
        shutil.copyfile(SOURCE, self.root / 'tools/merge_evidence.py')
        (self.root / 'input.txt').write_text('original\n')
        self.profile = {'origin': 'example-org/widget', 'branch': 'main', 'sources': ['input.txt'],
                        'steps': [['control', '{python}', '-c', "print('healthy')"]]}
        # The launcher strips GIT_CONFIG_*, so also hide the caller's global
        # config (e.g. url.insteadOf rewrites of github.com) from its Git calls.
        home = self.base / 'home'
        home.mkdir()
        self.env = dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                        HOME=str(home), XDG_CONFIG_HOME=str(home / '.config'))
        for name in list(self.env):
            if name in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR'):
                self.env.pop(name)
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.name', 'CI control')
        self.git('config', 'user.email', 'ci@example.invalid')
        self.git('remote', 'add', 'origin', 'https://github.com/example-org/widget.git')
        self.commit_profile()

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), *args], env=self.env,
                                       text=True, stderr=subprocess.PIPE).strip()

    def commit_profile(self):
        (self.root / 'tools/merge-evidence.json').write_text(json.dumps({'widget': self.profile}))
        self.git('add', '.')
        self.git('commit', '-qm', 'fixture')
        self.head = self.git('rev-parse', 'HEAD')
        self.git('update-ref', 'refs/remotes/origin/main', self.head)

    def launch(self, *, env=None, extra=(), interrupt=False):
        output = self.base / ('receipt-' + str(len(list(self.base.glob('receipt-*')))))
        prefix = [sys.executable]
        if interrupt:
            # Inject the same KeyboardInterrupt raised by Ctrl+C at a real
            # child's wait boundary. Works without a Windows console/event.
            shim = '''import pathlib,subprocess,sys,time,runpy
original = subprocess.Popen.wait
triggered = False
def wait(self,*args,**kwargs):
 global triggered
 if not triggered and isinstance(self.args,list) and 'CI_PARTIAL_CONTROL' in ' '.join(self.args):
  triggered = True
  marker = pathlib.Path(self.args[-1])
  until = time.monotonic()+15
  while not marker.exists() and time.monotonic()<until: time.sleep(.02)
  assert marker.exists(), 'child did not reach partial-output boundary'
  raise KeyboardInterrupt
 return original(self,*args,**kwargs)
subprocess.Popen.wait=wait
sys.argv=sys.argv[1:]
runpy.run_path(sys.argv[0],run_name='__main__')
'''
            prefix += ['-c', shim]
        result = subprocess.run([*prefix, str(self.root / 'tools/merge_evidence.py'),
                                 '--repo', 'widget', '--root', str(self.root),
                                 '--output', str(output), *extra],
                                env=env or self.env, capture_output=True, text=True, timeout=45)
        receipt = json.loads((output / 'receipt.json').read_text())
        return result, receipt, output

    def test_healthy_exact_head_and_hashed_real_log(self):
        result, report, output = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report['status'], 'passed')
        self.assertEqual(report['head'], self.head)
        self.assertEqual(report['base'], self.head)
        self.assertEqual(report['head_after'], self.head)
        self.assertEqual(report['source_blobs']['input.txt'], self.git('rev-parse', 'HEAD:input.txt'))
        step = report['steps'][-1]
        log = (output / step['log']).read_bytes()
        self.assertIn(b'healthy', log)
        self.assertEqual(step['log_sha256'], hashlib.sha256(log).hexdigest())
        self.assertEqual(report['not_run'], [])
        self.assertEqual(step['descendants'], 'unavailable' if os.name == 'nt' else 'none')

    def test_separate_installation_default_evidence_belongs_to_target(self):
        installation = self.base / 'policy installation'
        (installation / 'tools').mkdir(parents=True)
        shutil.copyfile(SOURCE, installation / 'tools/merge_evidence.py')
        shutil.copyfile(self.root / 'tools/merge-evidence.json', installation / 'tools/merge-evidence.json')
        (self.root / '.gitignore').write_text('/.tmp/\n')
        self.commit_profile()
        before = {p.relative_to(installation): p.read_bytes()
                  for p in installation.rglob('*') if p.is_file()}
        result = subprocess.run([sys.executable, str(installation / 'tools/merge_evidence.py'),
                                 '--repo', 'widget', '--root', str(self.root)],
                                env=self.env, capture_output=True, text=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        receipts = list((self.root / '.tmp/merge-evidence').glob('*/receipt.json'))
        self.assertEqual(len(receipts), 1)
        report = json.loads(receipts[0].read_text())
        self.assertEqual(report['status'], 'passed')
        self.assertEqual(report['head'], self.head)
        self.assertEqual(report['head_after'], self.head)
        self.assertFalse(report['inputs_changed'])
        self.assertFalse((installation / '.tmp').exists())
        self.assertEqual(before, {p.relative_to(installation): p.read_bytes()
                                 for p in installation.rglob('*') if p.is_file()})

    def test_missing_default_target_is_not_created(self):
        target = self.base / 'missing target'
        result = subprocess.run([sys.executable, str(self.root / 'tools/merge_evidence.py'),
                                 '--repo', 'widget', '--root', str(target)],
                                env=self.env, capture_output=True, text=True, timeout=45)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('target root is missing or inaccessible', result.stderr)
        self.assertFalse(target.exists())
        self.assertFalse((self.root / '.tmp').exists())

    def test_explicit_output_retains_missing_target_failure(self):
        result, report, output = self.launch(extra=['--root', str(self.base / 'missing')])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['status'], 'setup_failed')
        self.assertTrue((output / 'receipt.json').is_file())
        self.assertFalse((self.base / 'missing').exists())

    def test_invalid_default_destinations_are_not_written(self):
        noncheckout = self.base / 'not a checkout'
        noncheckout.mkdir()
        cases = [(self.root, 'ignored .tmp/merge-evidence/'),
                 (self.root / 'tools', 'root must name the checkout root'),
                 (noncheckout, 'requires the selected checkout'),
                 (self.root / 'input.txt', 'not a directory')]
        for target, reason in cases:
            with self.subTest(target=target):
                result = subprocess.run([sys.executable, str(self.root / 'tools/merge_evidence.py'),
                                         '--repo', 'widget', '--root', str(target)],
                                        env=self.env, capture_output=True, text=True, timeout=45)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((target / '.tmp').exists())
                self.assertFalse((self.root / '.tmp').exists())
                self.assertEqual(self.git('status', '--porcelain'), '')
                self.assertIn('pass --output', result.stderr)
                self.assertIn(reason, result.stderr)

    def test_subdirectory_default_is_refused_even_when_evidence_is_ignored(self):
        # An unanchored rule removes check-ignore as a competing refusal, so
        # deleting the checkout-root guard must make this control fail.
        (self.root / '.gitignore').write_text('.tmp/\n')
        self.commit_profile()
        target = self.root / 'tools'
        result = subprocess.run([sys.executable, str(self.root / 'tools/merge_evidence.py'),
                                 '--repo', 'widget', '--root', str(target)],
                                env=self.env, capture_output=True, text=True, timeout=45)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((target / '.tmp').exists())
        self.assertIn('root must name the checkout root', result.stderr)
        self.assertFalse((self.root / '.tmp').exists())
        self.assertEqual(self.git('status', '--porcelain'), '')

    def test_ignoring_only_the_receipt_file_is_refused(self):
        # A rule that covers receipt.json but not README.txt or the step logs
        # would leave unignored evidence in the checkout, so it is refused.
        (self.root / '.gitignore').write_text('receipt.json\n')
        self.commit_profile()
        result = subprocess.run([sys.executable, str(self.root / 'tools/merge_evidence.py'),
                                 '--repo', 'widget', '--root', str(self.root)],
                                env=self.env, capture_output=True, text=True, timeout=45)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('ignored .tmp/merge-evidence/', result.stderr)
        self.assertFalse((self.root / '.tmp').exists())
        self.assertEqual(self.git('status', '--porcelain'), '')

    def test_wrong_repository_default_does_not_write_evidence(self):
        (self.root / '.gitignore').write_text('/.tmp/\n')
        self.commit_profile()
        self.git('remote', 'set-url', 'origin', 'https://github.com/example-org/wrong.git')
        result = subprocess.run([sys.executable, str(self.root / 'tools/merge_evidence.py'),
                                 '--repo', 'widget', '--root', str(self.root)],
                                env=self.env, capture_output=True, text=True, timeout=45)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / '.tmp').exists())
        self.assertIn('origin does not match', result.stderr)

    def test_nonzero_is_not_green_and_later_step_does_not_run(self):
        self.profile['steps'] = [['red', '{python}', '-c', 'raise SystemExit(7)'],
                                 ['later', '{python}', '-c', "open('unexpected','w').close()"]]
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(report['steps'][-1]['exit_code'], 7)
        self.assertEqual(report['not_run'], ['later'])
        self.assertFalse((self.root / 'unexpected').exists())

    def test_run_over_budget_warns_but_still_passes(self):
        self.profile['budget_seconds'] = 1
        self.profile['steps'] = [['medium', '{python}', '-c', 'import time; time.sleep(0.6)'],
                                 ['slow', '{python}', '-c', 'import time; time.sleep(1.5)'],
                                 ['quick', '{python}', '-c', 'pass']]
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report['status'], 'passed')
        budget = report['budget']
        self.assertTrue(budget['over'])
        self.assertEqual(budget['budget_seconds'], 1)
        # The compared total is exactly the sum of the recorded step times
        # (whitespace preflight included), and the whole run took at least that.
        self.assertAlmostEqual(budget['step_seconds'],
                               sum(step['seconds'] for step in report['steps']), places=2)
        self.assertGreaterEqual(budget['run_seconds'], budget['step_seconds'])
        self.assertEqual([s['name'] for s in budget['slowest']][:2], ['slow', 'medium'])
        self.assertEqual(len(budget['slowest']), len(report['steps']))
        self.assertIn('BUDGET WARNING widget', result.stdout)
        self.assertIn('slow ', result.stdout.split('BUDGET WARNING', 1)[1])

    def test_run_within_budget_records_it_without_warning(self):
        self.profile['budget_seconds'] = 600
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(report['budget']['over'])
        self.assertEqual(report['budget']['budget_seconds'], 600)
        self.assertNotIn('BUDGET WARNING', result.stdout)

    def test_profile_without_budget_records_none(self):
        result, report, _ = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('budget', report)
        self.assertNotIn('BUDGET WARNING', result.stdout)

    def test_failed_run_is_not_budget_checked(self):
        self.profile['budget_seconds'] = 1
        self.profile['steps'] = [['red', '{python}', '-c', 'import time; time.sleep(1.5); raise SystemExit(3)']]
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertEqual(report['status'], 'failed')
        self.assertNotIn('budget', report)
        self.assertNotIn('BUDGET WARNING', result.stdout)

    def test_invalid_budget_warns_and_never_fails_the_run(self):
        # Advisory: a malformed budget is reported, and the checks still run and pass.
        for bad in (0, -5, '180', True, 1.5):
            with self.subTest(bad=bad):
                self.profile['budget_seconds'] = bad
                self.commit_profile()
                result, report, output = self.launch()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(report['status'], 'passed')
                self.assertEqual(report['budget'],
                                 {'invalid': 'budget_seconds must be a positive integer; budget not checked'})
                self.assertIn(b'healthy', (output / report['steps'][-1]['log']).read_bytes())
                self.assertIn('BUDGET CONFIG WARNING widget', result.stdout)
                self.assertNotIn('BUDGET WARNING widget', result.stdout)

    def test_invalid_budget_does_not_mask_a_real_failure(self):
        self.profile['budget_seconds'] = 'oops'
        self.profile['steps'] = [['red', '{python}', '-c', 'raise SystemExit(4)']]
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(report['steps'][-1]['exit_code'], 4)
        self.assertIn('invalid', report['budget'])

    def test_dirty_tracked_and_untracked_inputs_refused(self):
        (self.root / 'input.txt').write_text('changed\n')
        result, report, _ = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['steps'], [])
        (self.root / 'input.txt').write_text('original\n')
        (self.root / 'untracked.py').touch()
        result, report, _ = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['status'], 'setup_failed')

    def test_wrong_repository_and_missing_base_refused(self):
        self.git('remote', 'set-url', 'origin', 'https://github.com/example-org/wrong.git')
        result, report, _ = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['steps'], [])
        self.git('remote', 'set-url', 'origin', 'https://github.com/example-org/widget.git')
        result, report, _ = self.launch(extra=['--base', 'origin/missing'])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['status'], 'setup_failed')

    def test_moving_input_invalidates_success_and_preserves_edit(self):
        self.profile['steps'] = [['rewrite', '{python}', '-c', "open('input.txt','w').write('new')"]]
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['steps'][-1]['status'], 'passed')
        self.assertEqual(report['status'], 'invalidated')
        self.assertEqual((self.root / 'input.txt').read_text(), 'new')

    def test_invalidated_run_is_not_budget_checked(self):
        # Must-not-fire: a passed step followed by invalidation gets no budget verdict.
        self.profile['budget_seconds'] = 1
        self.profile['steps'] = [['rewrite', '{python}', '-c',
                                  "import time; time.sleep(1.5); open('input.txt','w').write('new')"]]
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertEqual(report['steps'][-1]['status'], 'passed')
        self.assertEqual(report['status'], 'invalidated')
        self.assertNotIn('budget', report)
        self.assertNotIn('BUDGET WARNING', result.stdout)

    def test_nonancestor_base_refused(self):
        original = self.head
        (self.root / 'input.txt').write_text('later\n')
        self.commit_profile()
        self.git('checkout', '-q', original)
        result, report, _ = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['steps'], [])

    def test_inherited_git_selectors_do_not_redirect_the_run(self):
        unrelated = self.base / 'unrelated'
        subprocess.run(['git', 'init', '-q', str(unrelated)], env=self.env, check=True)
        env = dict(self.env, GIT_DIR=str(unrelated / '.git'), GIT_WORK_TREE=str(unrelated))
        result, report, _ = self.launch(env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report['head'], self.head)
        self.assertFalse((unrelated / 'input.txt').exists())

    def test_inherited_git_config_and_uv_project_variables_never_reach_a_step(self):
        # `git rev-parse --local-env-vars` does not list these GIT_CONFIG_* names,
        # so only the launcher's own prefix scrub removes them.
        inherited = {'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                     'GIT_CONFIG_SYSTEM': os.devnull, 'GIT_CONFIG_KEY_0': 'core.bare',
                     'UV_PROJECT_ENVIRONMENT': str(self.base / 'other venv'),
                     'UV_WORKING_DIRECTORY': str(self.base)}
        self.profile['steps'] = [['show', '{python}', '-c',
            "import json, os; print('SEEN=' + json.dumps(sorted(n for n in os.environ "
            "if n.startswith('GIT_CONFIG_') or n in ('UV_PROJECT_ENVIRONMENT', "
            "'UV_WORKING_DIRECTORY', 'UV_CONTROL'))))"]]
        self.commit_profile()
        # UV_CONTROL proves the step does see inherited variables the launcher keeps.
        result, report, output = self.launch(env=dict(self.env, **inherited, UV_CONTROL='kept'))
        self.assertEqual(result.returncode, 0, result.stderr)
        log = (output / report['steps'][-1]['log']).read_text()
        self.assertIn('SEEN=["UV_CONTROL"]', log)

    def test_base_that_looks_like_an_option_is_looked_up_as_a_ref(self):
        # Git allows a ref with this name. Without --end-of-options, rev-parse
        # reads it as an option and finds no commit.
        self.git('update-ref', 'refs/heads/--odd', self.head)
        result, report, _ = self.launch(extra=['--base=--odd'])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(report['base_ref'], '--odd')
        self.assertEqual(report['base'], self.head)

    def test_timeout_cannot_pass(self):
        self.profile['steps'] = [['stall', '{python}', '-c',
            "import subprocess,sys; subprocess.run([sys.executable,'-c',"
            "\"import time,pathlib,sys; pathlib.Path(sys.argv[2]).touch(); time.sleep(4); pathlib.Path(sys.argv[1]).write_text('escaped')\",sys.argv[1],sys.argv[2]])",
            '{output}/escaped-child.txt', '{output}/grandchild-started']]
        self.commit_profile()
        result, report, output = self.launch(extra=['--timeout', '2'])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['status'], 'timeout')
        self.assertEqual(report['steps'][-1]['status'], 'timeout')
        self.assertTrue((output / 'grandchild-started').exists(), 'grandchild never reached control boundary')
        time.sleep(4)
        self.assertFalse((output / 'escaped-child.txt').exists(), 'owned grandchild survived timeout')

    @unittest.skipIf(os.name == 'nt', 'POSIX process-group guard; Windows records descendant_guard unavailable')
    def test_same_group_background_writer_finishes_before_success(self):
        # the direct child exits 0 while a same-group writer is still running.
        self.profile['steps'] = [['late', '{bash}', '-c', '(sleep 2; printf late > "$1") & exit 0',
                                  'late', '{output}/late.txt']]
        self.commit_profile()
        result, report, output = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        step = report['steps'][-1]
        self.assertEqual(step['status'], 'passed')
        self.assertEqual(step['descendants'], 'drained')
        self.assertEqual((output / 'late.txt').read_text(), 'late', 'receipt returned before the writer finished')
        self.assertGreaterEqual(step['seconds'], 2)

    @unittest.skipIf(os.name == 'nt', 'POSIX process-group guard; Windows records descendant_guard unavailable')
    def test_same_group_descendant_outliving_timeout_cannot_pass(self):
        self.profile['steps'] = [['linger', '{bash}', '-c', '(sleep 6; printf late > "$1") & exit 0',
                                  'linger', '{output}/late.txt']]
        self.commit_profile()
        result, report, output = self.launch(extra=['--timeout', '2'])
        self.assertNotEqual(result.returncode, 0)
        step = report['steps'][-1]
        self.assertEqual((report['status'], step['status']), ('timeout', 'timeout'))
        self.assertEqual(step['exit_code'], 0)
        self.assertIn('process group', step['reason'])
        time.sleep(5)
        self.assertFalse((output / 'late.txt').exists(), 'owned same-group descendant survived timeout')

    def test_secrets_in_remote_are_not_copied_into_receipt(self):
        self.git('remote', 'set-url', 'origin', 'https://private-token@github.com/example-org/widget.git')
        result, report, output = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('private-token', (output / 'receipt.json').read_text())

    def test_trailing_slash_on_git_remote_is_accepted(self):
        self.git('remote', 'set-url', 'origin', 'https://github.com/example-org/widget.git/')
        result, report, _ = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report['head'], self.head)

    def test_hidden_index_edits_refused_before_checks(self):
        for flag in ['--assume-unchanged', '--skip-worktree']:
            with self.subTest(flag=flag):
                self.git('update-index', flag, 'input.txt')
                (self.root / 'input.txt').write_text('hidden\n')
                self.assertEqual(self.git('status', '--porcelain'), '')
                result, report, _ = self.launch()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(report['steps'], [])
                self.assertIn('input.txt', report['hidden_index_before'])
                (self.root / 'input.txt').write_text('original\n')
                self.git('update-index', flag.replace('--', '--no-', 1), 'input.txt')

    def test_flag_hidden_edit_during_checks_invalidates_receipt(self):
        self.profile['steps'] = [['hide', '{python}', '-c',
            "import subprocess; subprocess.run(['git','update-index','--skip-worktree','input.txt'],check=True); open('input.txt','w').write('hidden')"]]
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['status'], 'invalidated')
        self.assertIn('input.txt', report['hidden_index_after'])

    def test_interrupted_step_retains_log_and_after_state(self):
        self.profile['steps'] = [['partial', '{python}', '-c',
            "from pathlib import Path; import sys,time; CI_PARTIAL_CONTROL=True; Path('input.txt').write_text('partial'); print('partial-output',flush=True); Path(sys.argv[1]).touch(); time.sleep(30)",
            '{output}/ready'], ['later', '{python}', '-c', "print('not reached')"]]
        self.commit_profile()
        result, report, output = self.launch(interrupt=True)
        self.assertEqual(result.returncode, 130, result.stderr)
        self.assertEqual(report['status'], 'interrupted')
        step = report['steps'][-1]
        self.assertEqual(step['name'], 'partial')
        self.assertEqual(step['status'], 'interrupted')
        self.assertEqual(report['not_run'], ['later'])
        self.assertGreater(step['seconds'], 0)
        self.assertIn(b'partial-output', (output / step['log']).read_bytes())
        self.assertIn('input.txt', report['status_after'])
        self.assertTrue(report['inputs_changed'])
        self.assertEqual(report['head_after'], self.head)
        self.assertEqual(step['log_sha256'], hashlib.sha256((output / step['log']).read_bytes()).hexdigest())

    def test_missing_selected_python_is_refused_not_substituted(self):
        # a missing --python never falls back to PATH python3 or sys.executable.
        self.profile['steps'] = [['probe', '{python}', '-c', 'print(1)']]
        self.commit_profile()
        result, report, _ = self.launch(extra=['--python', str(self.root / 'absent/python')])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['status'], 'setup_failed')
        self.assertIn('selected Python interpreter is missing', report['reason'])
        self.assertEqual(report['steps'], [])

    def test_unrunnable_selected_python_is_refused(self):
        if os.name == 'nt':
            self.skipTest('POSIX execute-bit control')
        fake = self.root.parent / (self.root.name + '-fake-python')
        fake.write_text('not an interpreter\n')
        fake.chmod(0o644)
        self.profile['steps'] = [['probe', '{python}', '-c', 'print(1)']]
        self.commit_profile()
        result, report, _ = self.launch(extra=['--python', str(fake)])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('not executable', report['reason'])
        self.assertEqual(report['steps'], [])

    def test_bare_python_step_is_refused(self):
        self.profile['steps'] = [['probe', 'python3', '-c', 'print(1)']]
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('use {python}', report['reason'])

    def test_missing_explicit_setup_fails_then_prepared_complement_passes(self):
        self.profile['required_paths'] = ['environment/pyvenv.cfg']
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['steps'], [])
        (self.root / 'environment').mkdir()
        (self.root / 'environment/pyvenv.cfg').touch()
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_shell_uses_selected_worktree_python(self):
        environment = self.root / 'environment'
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(environment)],
                       check=True, capture_output=True, timeout=30)
        (self.root / '.gitignore').write_text('environment/\n')
        python = environment / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        probe = 'python' if os.name == 'nt' else 'python3'
        self.profile['steps'] = [['selected-python', '{bash}', '-c',
                                  probe + " -c 'import sys; print(sys.prefix)'"]]
        self.commit_profile()
        result, report, output = self.launch(extra=['--python', str(python)])
        self.assertEqual(result.returncode, 0, result.stderr)
        actual = (output / report['steps'][-1]['log']).read_text().strip()
        self.assertEqual(Path(actual).resolve(), environment.resolve())

    def test_selected_python_directory_cannot_shadow_git_guards(self):
        environment = self.root / 'environment'
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(environment)],
                       check=True, capture_output=True, timeout=30)
        (self.root / '.gitignore').write_text('environment/\n')
        python = environment / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        # A real executable name collision, not a mocked Git lookup. POSIX
        # resolves an unqualified subprocess against the child environment.
        shutil.copy2(python, python.with_name('git.exe' if os.name == 'nt' else 'git'))
        self.commit_profile()
        result, report, _ = self.launch(extra=['--python', str(python)])
        self.assertEqual(result.returncode, 0, report)
        self.assertEqual(report['status'], 'passed')
        self.git('remote', 'set-url', 'origin', 'https://github.com/example-org/wrong.git')
        result, report, _ = self.launch(extra=['--python', str(python)])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('origin does not match', report['reason'])

    def test_selected_python_is_not_run_before_the_checkout_is_verified(self):
        # the identity probe executes --python, so it must come after every
        # checkout check. A .pth line runs on every start of this interpreter.
        environment = self.root / 'environment'
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(environment)],
                       check=True, capture_output=True, timeout=30)
        (self.root / '.gitignore').write_text('environment/\n')
        self.commit_profile()
        marker = self.base / 'python-ran'
        site = next(environment.glob('**/site-packages'))
        (site / 'merge_evidence_marker.pth').write_text(
            f'import pathlib; pathlib.Path({str(marker)!r}).touch()\n')
        python = environment / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        self.git('remote', 'set-url', 'origin', 'https://github.com/example-org/wrong.git')
        result, report, _ = self.launch(extra=['--python', str(python)])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('origin does not match', report['reason'])
        self.assertFalse(marker.exists(), 'selected Python ran before origin was verified')
        # nor before the clean-tree and hidden-index checks, so an
        # untracked .pth in a dirty checkout cannot run before the refusal.
        self.git('remote', 'set-url', 'origin', 'https://github.com/example-org/widget.git')
        (self.root / 'untracked.txt').write_text('dirty\n')
        result, report, _ = self.launch(extra=['--python', str(python)])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('checkout must be clean', report['reason'])
        self.assertFalse(marker.exists(), 'selected Python ran before the clean-tree check')
        (self.root / 'untracked.txt').unlink()
        self.git('update-index', '--skip-worktree', 'input.txt')
        result, report, _ = self.launch(extra=['--python', str(python)])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('skip-worktree', report['reason'])
        self.assertFalse(marker.exists(), 'selected Python ran before the hidden-index check')
        self.git('update-index', '--no-skip-worktree', 'input.txt')
        # Must still fire: on a verified checkout the same interpreter does run.
        result, report, _ = self.launch(extra=['--python', str(python)])
        self.assertEqual(report['status'], 'passed', report)
        self.assertTrue(marker.exists())

    # a selected venv with no python3 (the Windows shape) loses to a working python3
    # later on PATH unless the entrypoint receives MERGE_EVIDENCE_PYTHON.
    MARKER = 'checks: Python '
    # A typical shell entrypoint: the handoff when present, python3 otherwise,
    # then the executed interpreter's identity.
    ENTRYPOINT = ('if [ "${MERGE_EVIDENCE_PYTHON+x}" = x ]; then PY="$MERGE_EVIDENCE_PYTHON"; else PY=python3; fi; '
                  '"$PY" -c \'import json, sys; print("checks: Python " + json.dumps('
                  '{"executable": sys.executable, "prefix": sys.prefix}))\'')

    def competing_pythons(self):
        """A selected venv without python3, and a working python3 later on PATH."""
        (self.root / '.gitignore').write_text('environment/\nalternate-runtime/\n')
        venvs = {}
        for name in ('environment', 'alternate-runtime'):
            venvs[name] = self.root / name
            subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(venvs[name])],
                           check=True, capture_output=True, timeout=60)
        bindir = 'Scripts' if os.name == 'nt' else 'bin'
        selected = venvs['environment'] / bindir / ('python.exe' if os.name == 'nt' else 'python')
        # Like a Windows venv: python, no python3. A POSIX venv's python may link to
        # python3, so relink it straight to the real interpreter first (still a symlink).
        real = os.path.realpath(selected)
        for extra in (venvs['environment'] / bindir).glob('python3*'):
            extra.unlink()
        if os.name != 'nt':
            selected.unlink()
            selected.symlink_to(real)
        alternate = venvs['alternate-runtime'] / bindir
        if os.name == 'nt':
            shutil.copy2(alternate / 'python.exe', alternate / 'python3.exe')
        env = dict(self.env, PATH=str(alternate) + os.pathsep + self.env['PATH'])
        return selected, venvs, env

    def handoff_profile(self, step=None):
        self.profile['python_handoff'] = True
        self.profile['python_identity_marker'] = self.MARKER
        # Step arguments go through str.format_map, so the shell's braces are doubled.
        script = (step or self.ENTRYPOINT).replace('{', '{{').replace('}', '}}')
        self.profile['steps'] = [['full', '{bash}', '-c', script]]
        self.commit_profile()

    def test_handoff_beats_a_competing_python3(self):
        selected, venvs, env = self.competing_pythons()
        self.handoff_profile()
        result, report, output = self.launch(env=env, extra=['--python', str(selected)])
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr, report))
        self.assertEqual(report['status'], 'passed')
        line = (output / report['steps'][-1]['log']).read_text().strip()
        actual = json.loads(line.removeprefix(self.MARKER))['prefix']
        self.assertEqual(Path(actual).resolve(), venvs['environment'].resolve())
        python = report['python']
        self.assertEqual(python['handoff'], 'MERGE_EVIDENCE_PYTHON')
        self.assertEqual(python['selected'], str(selected.absolute()))
        self.assertEqual(Path(python['selected_identity']['prefix']).resolve(), venvs['environment'].resolve())
        self.assertEqual([Path(i['prefix']).resolve() for i in python['observed']],
                         [venvs['environment'].resolve()])

    def test_entrypoint_ignoring_the_handoff_is_not_green(self):
        # The naive shape: PATH probing finds the alternate python3. The run must not pass.
        selected, venvs, env = self.competing_pythons()
        self.handoff_profile(self.ENTRYPOINT.replace('"${MERGE_EVIDENCE_PYTHON+x}" = x', 'x = y'))
        result, report, output = self.launch(env=env, extra=['--python', str(selected)])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['status'], 'invalidated')
        self.assertIn('ran a different Python', report['reason'])
        self.assertEqual([Path(i['prefix']).resolve() for i in report['python']['observed']],
                         [venvs['alternate-runtime'].resolve()])

    def test_handoff_without_identity_report_is_not_green(self):
        selected, _, env = self.competing_pythons()
        self.handoff_profile('"$MERGE_EVIDENCE_PYTHON" -c "print(1)"')
        result, report, _ = self.launch(env=env, extra=['--python', str(selected)])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['status'], 'invalidated')
        self.assertIn('did not report', report['reason'])

    def test_profile_without_handoff_clears_inherited_variable(self):
        self.profile['steps'] = [['probe', '{python}', '-c',
                                  "import os; print('handoff=' + repr(os.environ.get('MERGE_EVIDENCE_PYTHON')))"]]
        self.commit_profile()
        result, report, output = self.launch(env=dict(self.env, MERGE_EVIDENCE_PYTHON='/stale/python'))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('handoff=None', (output / report['steps'][-1]['log']).read_text())
        self.assertIsNone(report['python']['handoff'])
        self.assertNotIn('observed', report['python'])

    def test_posix_symlink_venv_keeps_its_prefix_through_the_handoff(self):
        if os.name == 'nt':
            self.skipTest('POSIX venv symlink control')
        selected, venvs, env = self.competing_pythons()
        self.assertTrue(selected.is_symlink())
        self.handoff_profile()
        result, report, _ = self.launch(env=env, extra=['--python', str(selected)])
        self.assertEqual(result.returncode, 0, report)
        # The handoff carries the unresolved venv path, so pyvenv.cfg still applies.
        self.assertEqual(report['python']['selected'], str(selected.absolute()))
        self.assertNotEqual(Path(report['python']['selected_identity']['prefix']).resolve(),
                            Path(sys.base_prefix).resolve())

    def test_declared_environment_reaches_grandchildren(self):
        self.profile['environment'] = {'UV_NO_SYNC': '1', 'UV_PYTHON_DOWNLOADS': 'never'}
        probe = "import os; assert os.environ['UV_NO_SYNC']=='1'; assert os.environ['UV_PYTHON_DOWNLOADS']=='never'; print('nested-policy-verified')"
        self.profile['steps'] = [['nested', '{python}', '-c',
            f'import subprocess,sys; subprocess.run([sys.executable,"-c",{probe!r}],check=True)']]
        self.commit_profile()
        result, report, output = self.launch(env=dict(self.env, UV_NO_SYNC='0', UV_PYTHON_DOWNLOADS='automatic'))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('nested-policy-verified', (output / report['steps'][-1]['log']).read_text())
        self.assertEqual(report['declared_environment_keys'], ['UV_NO_SYNC', 'UV_PYTHON_DOWNLOADS'])


class SimulatedWindowsRuntimeTests(unittest.TestCase):
    """Mock platform and PATH lookup: {python} must always be the --python path."""

    def setUp(self):
        import importlib.util
        from unittest import mock
        self.mock = mock
        spec = importlib.util.spec_from_file_location('merge_evidence_under_test', SOURCE)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def which(self, name, *_, **__):
        # Store shim first on PATH for every Python name; other tools present.
        shims = {'python3': r'C:\Users\x\AppData\Local\Microsoft\WindowsApps\python3.exe',
                 'python': r'C:\Users\x\AppData\Local\Microsoft\WindowsApps\python.exe',
                 'py': r'C:\Windows\py.exe'}
        if name == 'npm':
            return None  # keeps the simulated host off the real filesystem
        return shims.get(name, '/usr/bin/' + name)

    def expanded(self, os_name):
        selected = r'C:\work\.venv\Scripts\python.exe'
        steps = [['{python}', '-m', 'unittest'], ['{python}', 'tools/run_checks.py', '--list']]
        from pathlib import PurePosixPath, PureWindowsPath
        path = PureWindowsPath if os_name == 'nt' else PurePosixPath
        with self.mock.patch.object(self.module.os, 'name', os_name), \
                self.mock.patch.object(self.module, 'Path', path), \
                self.mock.patch.object(self.module.shutil, 'which', side_effect=self.which):
            programs = self.module.runtimes(selected)
            commands = [self.module.expand(step, {}, programs) for step in steps]
        return selected, commands

    def test_every_python_command_uses_selected_path_on_simulated_windows(self):
        selected, commands = self.expanded('nt')
        for command in commands:
            self.assertEqual(command[0], selected)
            self.assertNotIn('WindowsApps', ' '.join(command))

    def test_every_python_command_uses_selected_path_on_posix(self):
        selected, commands = self.expanded('posix')
        self.assertEqual([c[0] for c in commands], [selected, selected])

    def test_bare_python_names_are_refused_on_simulated_windows(self):
        from pathlib import PureWindowsPath
        with self.mock.patch.object(self.module.os, 'name', 'nt'), \
                self.mock.patch.object(self.module, 'Path', PureWindowsPath):
            for name in ('python3', 'python', 'py', 'python3.exe', r'C:\Windows\py.exe'):
                with self.assertRaisesRegex(ValueError, 'use {python}'):
                    self.module.expand([name, '-c', '1'], {}, {'python': ['x']})
        # Must-not-fire: a later "python" argument handed to uv stays allowed.
        self.assertEqual(self.module.expand(['{uv}', 'run', 'python', 'a.py'], {}, {'uv': ['uv']}),
                         ['uv', 'run', 'python', 'a.py'])

    def test_default_python_is_the_running_interpreter(self):
        with self.mock.patch.object(self.module, 'run', side_effect=lambda args, _: args.python):
            self.assertEqual(self.module.main(['--manifest', str(EXAMPLE_MANIFEST), '--repo', 'web-app',
                                               '--root', '.', '--output',
                                               str(Path(tempfile.mkdtemp()) / 'out')]), sys.executable)


class ManifestTests(unittest.TestCase):
    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('merge_evidence_manifest_test', SOURCE)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.temp = tempfile.TemporaryDirectory(prefix='merge-evidence-manifest-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def run_main(self, *argv):
        return subprocess.run([sys.executable, str(SOURCE), *argv],
                              capture_output=True, text=True, timeout=45)

    def test_example_manifest_profiles_are_complete(self):
        profiles = self.module.load_profiles(EXAMPLE_MANIFEST)
        self.assertEqual(sorted(profiles), ['python-lib', 'web-app'])
        for name, profile in profiles.items():
            with self.subTest(profile=name):
                self.assertEqual(self.module.expected_origin(profile), 'example-org/' + name)
                self.assertEqual(profile['branch'], 'main')
                self.assertTrue(profile['sources'])
                self.assertTrue(all(len(step) >= 2 for step in profile['steps']))
                self.assertEqual(self.module.budget_seconds(profile), (profile['budget_seconds'], None))

    def test_origin_must_be_owner_slash_name(self):
        for bad in (None, '', 'widget', 'a/b/c', '/', 7):
            with self.subTest(origin=bad), self.assertRaisesRegex(ValueError, 'owner/name'):
                self.module.expected_origin({'origin': bad})
        self.assertEqual(self.module.expected_origin({'origin': 'example-org/widget'}), 'example-org/widget')

    def test_missing_default_manifest_is_reported_without_a_traceback(self):
        result = self.run_main('--manifest', str(self.base / 'absent.json'), '--list')
        self.assertEqual(result.returncode, 1)
        self.assertIn('manifest not found: absent.json', result.stderr)
        self.assertNotIn('Traceback', result.stderr)

    def test_help_works_before_any_manifest_exists(self):
        result = self.run_main('--manifest', str(self.base / 'absent.json'), '--help')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--root', result.stdout)
        self.assertNotIn('manifest not found', result.stderr)

    def test_version_works_before_any_manifest_exists(self):
        result = self.run_main('--manifest', str(self.base / 'absent.json'), '--version')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'merge-evidence ' + self.module.__version__)

    def test_malformed_manifests_are_refused(self):
        for content in ('not json', '[]', '{}', '{"widget": []}'):
            with self.subTest(content=content):
                manifest = self.base / 'bad.json'
                manifest.write_text(content)
                result = self.run_main('--manifest', str(manifest), '--list')
                self.assertEqual(result.returncode, 1)
                self.assertNotIn('Traceback', result.stderr)

    def test_list_prints_the_named_manifest(self):
        result = self.run_main('--manifest', str(EXAMPLE_MANIFEST), '--list')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), json.loads(EXAMPLE_MANIFEST.read_text()))


class ProfileOriginTests(LocalCITests):
    """A profile without a usable origin can never produce a passing receipt."""

    def test_profile_without_origin_is_setup_failed(self):
        del self.profile['origin']
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['status'], 'setup_failed')
        self.assertIn('owner/name', report['reason'])
        self.assertEqual(report['steps'], [])

    def test_final_line_names_the_refusal_reason(self):
        (self.root / 'input.txt').write_text('edited\n')
        result, report, _ = self.launch()
        self.assertEqual(report['status'], 'setup_failed')
        self.assertIn('widget: setup_failed (checkout must be clean, including untracked files); receipt=',
                      result.stdout)

    def test_failed_step_is_named_with_its_exit_code_on_the_final_line(self):
        self.profile['steps'] = [['red', '{python}', '-c', 'raise SystemExit(7)']]
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(report['reason'], 'step red: exited 7')
        self.assertIn('widget: failed (step red: exited 7); receipt=', result.stdout)

    def test_passing_final_line_has_no_reason(self):
        result, report, _ = self.launch()
        self.assertEqual(report['status'], 'passed')
        self.assertIn('widget: passed; receipt=', result.stdout)

    def test_origin_comparison_ignores_case(self):
        self.git('remote', 'set-url', 'origin', 'https://github.com/Example-Org/Widget.git')
        result, report, _ = self.launch()
        self.assertEqual(report['status'], 'passed', report)

    def test_secrets_in_remote_stay_out_of_a_refusal(self):
        self.git('remote', 'set-url', 'origin', 'https://private-token@github.com/example-org/wrong.git')
        result, report, output = self.launch()
        self.assertEqual(report['status'], 'setup_failed')
        self.assertNotIn('private-token', (output / 'receipt.json').read_text())
        self.assertNotIn('private-token', result.stdout + result.stderr)

    def test_blocked_path_is_refused_then_passes_once_removed(self):
        self.profile['absent'] = ['HANDOFF.md']
        (self.root / 'HANDOFF.md').write_text('wip\n')
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertEqual(report['status'], 'setup_failed')
        self.assertEqual(report['reason'], 'merge-blocking file present: HANDOFF.md')
        self.assertEqual(report['steps'], [])
        self.git('rm', '-q', 'HANDOFF.md')
        self.git('commit', '-qm', 'drop handoff')
        self.head = self.git('rev-parse', 'HEAD')
        self.git('update-ref', 'refs/remotes/origin/main', self.head)
        result, report, _ = self.launch()
        self.assertEqual(report['status'], 'passed', report)

    def test_step_that_moves_head_invalidates_the_run(self):
        self.profile['steps'] = [['commit', '{python}', '-c',
            "import subprocess; subprocess.run(['git','-c','user.name=x','-c','user.email=x@example.invalid',"
            "'commit','--allow-empty','-qm','moved'],check=True)"]]
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report['status'], 'invalidated', report)
        self.assertNotEqual(report['head_after'], report['head'])
        self.assertEqual(report['status_after'], '')

    def test_explicit_output_does_not_bypass_the_checkout_root_check(self):
        result, report, _ = self.launch(extra=['--root', str(self.root / 'tools')])
        self.assertEqual(report['status'], 'setup_failed')
        self.assertEqual(report['reason'], 'root must name the checkout root')

    def test_handoff_without_a_marker_is_refused(self):
        self.profile['python_handoff'] = True
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertEqual(report['status'], 'setup_failed')
        self.assertEqual(report['reason'], 'python_handoff needs a python_identity_marker')
        self.assertEqual(report['steps'], [])

    def test_malformed_profiles_leave_a_setup_failed_receipt(self):
        cases = [({'steps': None}, 'non-empty list'), ({'steps': []}, 'non-empty list'),
                 ({'steps': [[]]}, 'list of strings'), ({'steps': [['only-a-name']]}, 'list of strings'),
                 ({'steps': [['n', 7]]}, 'list of strings'),
                 ({'environment': {'CI': 1}}, 'names to strings'),
                 ({'sources': 'input.txt'}, 'list of paths'), ({'branch': ''}, 'default base branch'),
                 ({'steps': 7}, 'non-empty list'), ({'steps': True}, 'non-empty list'),
                 ({'python_identity_marker': 1}, 'non-empty string'),
                 ({'steps': [['n', '{python}', '{root.x}']]}, 'unknown placeholder'),
                 ({'steps': [['n', '{python}', '{nope}']]}, 'unknown placeholder'),
                 ({'steps': [['n', '{python}', 'a { b']]}, 'unknown placeholder'),
                 ({'sources': ['input.txt', 'missing.lock']}, 'source not found at the head commit: missing.lock'),
                 ({'python_handoff': 'false'}, 'true or false'),
                 ({'environment': {'GIT_INDEX_FILE': 'elsewhere'}}, 'may not set GIT_INDEX_FILE'),
                 ({'environment': {'GIT_DIR': 'elsewhere'}}, 'may not set GIT_DIR'),
                 ({'environment': {'GIT_CONFIG_COUNT': '1'}}, 'may not set GIT_CONFIG_COUNT'),
                 ({'environment': {'MERGE_EVIDENCE_PYTHON': '/x'}}, 'may not set MERGE_EVIDENCE_PYTHON'),
                 # Windows environment names are case-insensitive: Git honors git_dir as GIT_DIR.
                 ({'environment': {'git_index_file': 'elsewhere'}}, 'may not set git_index_file'),
                 ({'environment': {'git_dir': 'elsewhere'}}, 'may not set git_dir'),
                 ({'environment': {'Git_Config_Global': 'elsewhere'}}, 'may not set Git_Config_Global'),
                 ({'environment': {'git_config_count': '0'}}, 'may not set git_config_count'),
                 ({'environment': {'merge_evidence_python': '/x'}}, 'may not set merge_evidence_python'),
                 ({'steps': [['unit/fast', '{python}', '-c', '1']]}, 'step name'),
                 ({'steps': [['lint:js', '{python}', '-c', '1']]}, 'step name'),
                 ({'steps': [['Whitespace', '{python}', '-c', '1']]}, 'may not be named "whitespace"')]
        for change, expected in cases:
            with self.subTest(change=change):
                saved = dict(self.profile)
                self.profile.update(change)
                self.commit_profile()
                result, report, _ = self.launch()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertNotIn('Traceback', result.stderr)
                self.assertEqual(report['status'], 'setup_failed')
                self.assertIn(expected, report['reason'])
                self.assertEqual(report['steps'], [])
                self.profile = saved

    def test_profile_with_no_steps_key_is_refused_with_a_receipt(self):
        del self.profile['steps']
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertEqual(report['status'], 'setup_failed')
        self.assertIn('non-empty list', report['reason'])
        self.assertNotIn('Traceback', result.stderr)

    def test_profile_without_sources_key_is_refused_plainly(self):
        del self.profile['sources']
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertEqual(report['status'], 'setup_failed')
        self.assertIn('profile needs "sources"', report['reason'])

    def test_empty_sources_list_and_ordinary_environment_still_pass(self):
        self.profile['sources'] = []
        self.profile['environment'] = {'CI': '1', 'GIT_AUTHOR_NAME': 'x', 'git_committer_name': 'y'}
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertEqual(report['status'], 'passed', report)
        self.assertEqual(report['declared_environment_keys'], ['CI', 'GIT_AUTHOR_NAME', 'git_committer_name'])

    def hostile_config(self, where):
        """A Git config that hides stray.txt from `git status`, plus that untracked file."""
        where.mkdir(parents=True, exist_ok=True)
        ignore = self.base / 'hide-everything'
        ignore.write_text('stray.txt\n')
        (self.root / 'stray.txt').write_text('untracked\n')
        return '[core]\n\texcludesFile = ' + ignore.as_posix() + '\n'

    def test_profile_home_cannot_reconfigure_the_clean_tree_check(self):
        elsewhere = self.base / 'elsewhere home'
        (elsewhere / '.gitconfig').parent.mkdir(parents=True, exist_ok=True)
        (elsewhere / '.gitconfig').write_text(self.hostile_config(elsewhere))
        self.profile['environment'] = {'HOME': str(elsewhere), 'USERPROFILE': str(elsewhere)}
        (self.root / 'tools/merge-evidence.json').write_text(json.dumps({'widget': self.profile}))
        self.git('add', 'tools/merge-evidence.json')
        self.git('commit', '-qm', 'profile with a different HOME')
        self.git('update-ref', 'refs/remotes/origin/main', self.git('rev-parse', 'HEAD'))
        result, report, _ = self.launch()
        self.assertEqual(report['status'], 'setup_failed', report)
        self.assertEqual(report['reason'], 'checkout must be clean, including untracked files')
        self.assertEqual(report['steps'], [])

    def test_profile_xdg_config_home_cannot_reconfigure_the_clean_tree_check(self):
        elsewhere = self.base / 'elsewhere xdg'
        (elsewhere / 'git').mkdir(parents=True)
        (elsewhere / 'git/config').write_text(self.hostile_config(elsewhere))
        self.profile['environment'] = {'XDG_CONFIG_HOME': str(elsewhere)}
        (self.root / 'tools/merge-evidence.json').write_text(json.dumps({'widget': self.profile}))
        self.git('add', 'tools/merge-evidence.json')
        self.git('commit', '-qm', 'profile with a different XDG_CONFIG_HOME')
        self.git('update-ref', 'refs/remotes/origin/main', self.git('rev-parse', 'HEAD'))
        result, report, _ = self.launch()
        self.assertEqual(report['status'], 'setup_failed', report)
        self.assertEqual(report['reason'], 'checkout must be clean, including untracked files')

    def test_profile_xdg_config_home_cannot_switch_off_the_whitespace_step(self):
        elsewhere = self.base / 'elsewhere whitespace'
        (elsewhere / 'git').mkdir(parents=True)
        (elsewhere / 'git/config').write_text(
            '[core]\n\twhitespace = -blank-at-eol,-blank-at-eof,-space-before-tab\n')
        self.profile['environment'] = {'XDG_CONFIG_HOME': str(elsewhere)}
        self.commit_profile()
        (self.root / 'trailing.txt').write_text('trailing spaces   \n')
        self.git('add', 'trailing.txt')
        self.git('commit', '-qm', 'trailing whitespace after the base')
        result, report, _ = self.launch()
        self.assertEqual(report['status'], 'failed', report)
        self.assertEqual(report['steps'][0]['name'], 'whitespace')
        self.assertEqual(report['steps'][0]['status'], 'failed')

    def test_profile_environment_still_reaches_the_steps(self):
        elsewhere = self.base / 'step home'
        elsewhere.mkdir()
        self.profile['environment'] = {'HOME': str(elsewhere), 'WIDGET_FLAG': 'on'}
        self.profile['steps'] = [['show', '{python}', '-c',
                                  "import os; print('HOME=' + os.environ['HOME']); print('FLAG=' + os.environ['WIDGET_FLAG'])"]]
        self.commit_profile()
        result, report, output = self.launch()
        self.assertEqual(report['status'], 'passed', report)
        log = (output / report['steps'][-1]['log']).read_text()
        self.assertIn('HOME=' + str(elsewhere), log)
        self.assertIn('FLAG=on', log)

    @unittest.skipIf(os.name == 'nt', 'needs a file name that is not valid UTF-8')
    def test_tracked_path_that_is_not_utf8_still_finishes_the_receipt(self):
        raw = os.fsencode(str(self.root)) + b'/caf\xe9.txt'
        with open(raw, 'wb') as handle:
            handle.write(b'x\n')
        self.commit_profile()
        result, report, _ = self.launch()
        self.assertIn('finished_at', report)
        self.assertEqual(report['status'], 'passed', report)
        self.assertFalse(report['inputs_changed'])

    def test_receipt_hashes_the_manifest_that_was_used(self):
        result, report, _ = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = self.root / 'tools/merge-evidence.json'
        self.assertEqual(report['launcher_manifest_sha256'],
                         hashlib.sha256(manifest.read_bytes()).hexdigest())


def load_tests(loader, tests, pattern):
    # ProfileOriginTests reuses the fixture; run only its own tests there.
    suite = unittest.TestSuite()
    for case in (LocalCITests, SimulatedWindowsRuntimeTests, ManifestTests):
        suite.addTests(loader.loadTestsFromTestCase(case))
    for name in ('test_profile_without_origin_is_setup_failed',
                 'test_final_line_names_the_refusal_reason',
                 'test_passing_final_line_has_no_reason',
                 'test_failed_step_is_named_with_its_exit_code_on_the_final_line',
                 'test_origin_comparison_ignores_case',
                 'test_secrets_in_remote_stay_out_of_a_refusal',
                 'test_blocked_path_is_refused_then_passes_once_removed',
                 'test_step_that_moves_head_invalidates_the_run',
                 'test_explicit_output_does_not_bypass_the_checkout_root_check',
                 'test_handoff_without_a_marker_is_refused',
                 'test_malformed_profiles_leave_a_setup_failed_receipt',
                 'test_profile_with_no_steps_key_is_refused_with_a_receipt',
                 'test_profile_without_sources_key_is_refused_plainly',
                 'test_profile_home_cannot_reconfigure_the_clean_tree_check',
                 'test_profile_xdg_config_home_cannot_reconfigure_the_clean_tree_check',
                 'test_profile_environment_still_reaches_the_steps',
                 'test_profile_xdg_config_home_cannot_switch_off_the_whitespace_step',
                 'test_tracked_path_that_is_not_utf8_still_finishes_the_receipt',
                 'test_empty_sources_list_and_ordinary_environment_still_pass',
                 'test_receipt_hashes_the_manifest_that_was_used'):
        suite.addTest(ProfileOriginTests(name))
    return suite


if __name__ == '__main__':
    unittest.main()
