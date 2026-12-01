#!/usr/bin/env python3
"""Run a repository's checks on one exact commit and keep a receipt. Never deploys.

A profile in the manifest names a repository, the files that define its checks
and the commands to run. merge-evidence refuses a checkout that is dirty, has
hidden index entries, points at another origin or is not ahead of its base. It
then runs each step with Git's repository selectors removed from the
environment and the Python you selected,
and writes receipt.json: the head and base commits, every command, each log's
SHA-256, and whether the checkout was still the same commit afterwards.

  python merge_evidence.py --list
  python merge_evidence.py --repo NAME --root /path/to/clean/checkout

Exit 0 only when every step passed and the checkout did not change. Standard
library only. Python 3.10+. Git must be on PATH.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
import uuid
from urllib.parse import urlparse

__version__ = '0.1.0'

# The manifest is read from beside this file unless --manifest names another.
# It lives with the launcher, outside the checkout under test, so a change
# under review cannot rewrite its own gate.
DEFAULT_MANIFEST = Path(__file__).resolve().parent / 'merge-evidence.json'
EVIDENCE_DIR = '.tmp/merge-evidence'
# Explicit interpreter handoff. A profile with "python_handoff": true gets the
# selected --python here; its entrypoint must execute that path and fail closed
# when it cannot. PATH order alone loses to an unrelated python3 when the
# selected venv has no python3 (a Windows venv).
PYTHON_HANDOFF = 'MERGE_EVIDENCE_PYTHON'
IDENTITY_PROBE = 'import json, sys; print(json.dumps({"executable": sys.executable, "prefix": sys.prefix}))'
# Pin the caller's Git before the selected Python directory changes child PATH.
GIT = shutil.which('git')
if GIT:
    GIT = str(Path(GIT).absolute())


def clean_environment():
    if not GIT:
        raise ValueError('required runtime missing: git')
    # Git exports repository selectors into hooks. A run started from a hook
    # must not let its children inherit them and act on the wrong repository.
    env = dict(os.environ)
    names = subprocess.check_output([GIT, 'rev-parse', '--local-env-vars'],
                                    text=True, env=env).splitlines()
    for name in names:
        env.pop(name, None)
    for name in list(env):
        if name.startswith('GIT_CONFIG_'):
            env.pop(name)
    for name in ('UV_PROJECT_ENVIRONMENT', 'UV_WORKING_DIRECTORY'):
        env.pop(name, None)
    env.update(PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    return env


def reserved_environment_names(env):
    """Names a profile may not set: they would undo the scrub or the handoff."""
    names = subprocess.check_output([GIT, 'rev-parse', '--local-env-vars'],
                                    text=True, env=env).split()
    # Uppercased: Windows environment names are case-insensitive, so Git and a
    # child Python read git_dir as GIT_DIR. Compare with name.upper().
    return {name.upper() for name in (*names, 'UV_PROJECT_ENVIRONMENT', 'UV_WORKING_DIRECTORY', PYTHON_HANDOFF)}


def git(root, env, *args):
    # surrogateescape: a tracked path need not be valid UTF-8, and a decode
    # error here would abort the after-state check and strand the receipt.
    return subprocess.check_output([GIT, '-C', str(root), *args], env=env, text=True, encoding='utf-8',
                                   errors='surrogateescape', stderr=subprocess.PIPE).strip()


def repository_identity(remote):
    if remote.startswith('git@github.com:'):
        path = remote.split(':', 1)[1]
    else:
        parsed = urlparse(remote)
        if parsed.hostname != 'github.com' or parsed.scheme not in ('https', 'ssh'):
            return None
        path = parsed.path.lstrip('/')
    return path.rstrip('/').removesuffix('.git').lower()


def expected_origin(profile):
    """The profile's "origin": the GitHub "owner/name" its checkout must point at."""
    origin = profile.get('origin')
    if not isinstance(origin, str) or not origin.strip('/') or origin.count('/') != 1:
        raise ValueError('profile needs "origin": "owner/name" (the GitHub repository it validates)')
    return origin.lower()


def step_names(profile):
    """Step names for the receipt, tolerant of a profile that has not been checked yet."""
    steps = profile.get('steps')
    return [s[0] for s in steps if isinstance(s, list) and s and isinstance(s[0], str)] \
        if isinstance(steps, list) else []


def checked_profile(profile):
    """Refuse a malformed profile with a plain reason before anything runs."""
    steps = profile.get('steps')
    if not isinstance(steps, list) or not steps:
        raise ValueError('profile needs "steps": a non-empty list')
    for step in steps:
        if (not isinstance(step, list) or len(step) < 2
                or not all(isinstance(part, str) and part for part in step)):
            raise ValueError('each step must be a list of strings: a name, then a command')
        # The name becomes a log file name.
        if not all(ch.isalnum() or ch in '._-' for ch in step[0]):
            raise ValueError('a step name may use only letters, digits, ".", "_" and "-"')
        if step[0].lower() == 'whitespace':
            raise ValueError('a step may not be named "whitespace": the launcher adds its own step by that name')
    if 'sources' not in profile:
        raise ValueError('profile needs "sources": the files that define its checks (may be empty)')
    for key in ('sources', 'absent', 'required_paths'):
        value = profile.get(key, [])
        if not isinstance(value, list) or not all(isinstance(name, str) and name for name in value):
            raise ValueError(f'profile "{key}" must be a list of paths')
    if not isinstance(profile.get('python_handoff', False), bool):
        raise ValueError('profile "python_handoff" must be true or false')
    if not isinstance(profile.get('branch'), str) or not profile['branch']:
        raise ValueError('profile needs "branch": the default base branch')
    marker = profile.get('python_identity_marker')
    if marker is not None and (not isinstance(marker, str) or not marker):
        raise ValueError('profile "python_identity_marker" must be a non-empty string')
    environment = profile.get('environment', {})
    if not isinstance(environment, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in environment.items()):
        raise ValueError('profile "environment" must map names to strings')
    return profile


def load_profiles(manifest):
    try:
        profiles = json.loads(manifest.read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise ValueError(f'manifest not found: {manifest.name}; pass --manifest') from None
    except (OSError, ValueError):
        raise ValueError(f'manifest is not readable JSON: {manifest.name}') from None
    if not isinstance(profiles, dict) or not profiles or not all(
            isinstance(profile, dict) for profile in profiles.values()):
        raise ValueError('manifest must be a JSON object of named profiles')
    return profiles



def hidden_index_paths(root, env):
    entries = git(root, env, 'ls-files', '-v', '-z').split('\0')
    return [entry[2:] for entry in entries if entry and
            (entry[0] == 'S' or entry[0].islower())]


def save(path, data):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    temp.replace(path)


def stop_owned(process):
    if os.name == 'nt':
        subprocess.run(['taskkill.exe', '/PID', str(process.pid), '/T', '/F'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait(timeout=15)


def runtimes(python):
    if os.name == 'nt':
        bash = Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'Git/bin/bash.exe'
        bash = bash if os.path.isfile(str(bash)) else shutil.which('bash')
    else:
        bash = shutil.which('bash')
    node = shutil.which('node')
    npm = shutil.which('npm')
    if os.name == 'nt' and npm:
        # Invoke the actual JS CLI without cmd.exe's quoting/expansion layer.
        cli = Path(npm).parent / 'node_modules/npm/bin/npm-cli.js'
        npm = [node, str(cli)] if node and cli.is_file() else None
    elif npm:
        npm = [npm]
    return {'python': [python], 'bash': [str(bash)] if bash else None,
            'node': [node] if node else None, 'npm': npm,
            'uv': [shutil.which('uv')] if shutil.which('uv') else None}


# A step must launch Python through {python}; a bare name would be resolved on the
# child PATH, where a Windows Store python3 shim can beat the selected venv.
BARE_PYTHON = {'python', 'python3', 'py', 'python.exe', 'python3.exe', 'py.exe'}


def expand(argv, values, programs):
    if argv and Path(argv[0]).name.lower() in BARE_PYTHON:
        raise ValueError(f'step launches {argv[0]} directly; use {{python}} so --python is honored')
    result = []
    for arg in argv:
        key = arg.removeprefix('{').removesuffix('}')
        if key in programs and arg == '{' + key + '}':
            if not programs[key] or not all(programs[key]):
                raise ValueError(f'required runtime missing: {key}')
            result.extend(programs[key])
        else:
            try:
                result.append(arg.format_map(values))
            except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                raise ValueError('step argument has an unknown placeholder or an unescaped brace; '
                                 'use {root}, {output}, {head} or {base}, and {{ }} for a literal brace') from None
    return result


def group_running(pgid):
    """Whether any member of the session-leader group start_new_session made remains. Its ID cannot be reused
    while a member exists, so a live group is still this step's."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def run_step(command, root, env, log, timeout):
    started = time.monotonic()
    result = {'command': command, 'log': log.name}
    process = None
    def terminate():
        result['cleanup_attempted'] = True
        # The outer wrapper cannot certify detached descendants; nested native
        # runners retain their own stronger ownership/cleanup receipts.
        result['cleanup_verified'] = False
        try:
            stop_owned(process)
        except Exception as error:
            result['cleanup_error'] = type(error).__name__
    try:
        options = ({'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt'
                   else {'start_new_session': True})
        with log.open('wb') as output:
            process = subprocess.Popen(command, cwd=root, env=env, stdout=output,
                                       stderr=subprocess.STDOUT, **options)
            try:
                code = process.wait(timeout=timeout)
                result['exit_code'] = code
                if os.name == 'nt':
                    # A Windows process group cannot be enumerated, and the root PID may be reused once it exits,
                    # so nothing is waited for or killed here.
                    result['descendants'] = 'unavailable'
                else:
                    # A background writer left in the launched group must finish before the after-state.
                    result['descendants'] = 'drained' if group_running(process.pid) else 'none'
                    while group_running(process.pid):
                        if time.monotonic() - started >= timeout:
                            raise subprocess.TimeoutExpired(command, timeout)
                        time.sleep(0.05)
                result.update(status='passed' if code == 0 else 'failed')
            except subprocess.TimeoutExpired:
                terminate()
                result.update(status='timeout', reason=f'exceeded {timeout}s' + (
                    ' with its process group still running after the command exited'
                    if 'exit_code' in result else ''))
            except KeyboardInterrupt:
                terminate()
                result.update(status='interrupted', reason='interrupted; owned-process stop attempted')
    except KeyboardInterrupt:
        if process is not None:
            terminate()
        result.update(status='interrupted', reason='interrupted; owned-process stop attempted')
    except OSError as error:
        result.update(status='setup_failed', reason=f'{type(error).__name__}: command could not start')
        if process is not None and process.poll() is None:
            terminate()
    except Exception as error:
        result.update(status='error', reason=f'{type(error).__name__}: command execution failed')
        if process is not None and process.poll() is None:
            terminate()
    result['seconds'] = round(time.monotonic() - started, 3)
    if log.exists():
        result['log_sha256'] = hashlib.sha256(log.read_bytes()).hexdigest()
    return result


def same_path(a, b):
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def observed_identities(log, marker):
    """Interpreter identities a step printed as `<marker>{"executable": ..., "prefix": ...}`."""
    found = []
    for line in log.read_text(encoding='utf-8', errors='replace').splitlines():
        if line.startswith(marker):
            try:
                identity = json.loads(line[len(marker):])
            except ValueError:
                identity = None
            found.append(identity if isinstance(identity, dict) else {'unparsed': line[:200]})
    return found


def handoff_problem(python_report):
    """Why a handoff run cannot count as validating the selected interpreter, or None."""
    observed = python_report.get('observed', [])
    if not observed:
        return 'the entrypoint did not report which Python it ran'
    want = python_report['selected_identity']['prefix']
    for identity in observed:
        prefix = identity.get('prefix')
        if not isinstance(prefix, str) or not same_path(prefix, want):
            return f'a step ran a different Python (prefix {prefix!r}, selected {want!r})'
    return None


def budget_seconds(profile):
    """Return (budget, problem) for the profile's step-time budget.

    The budget is advisory, so a malformed value is reported, never fatal: it
    yields (None, reason) and the run goes on without a budget check.
    """
    value = profile.get('budget_seconds')
    if value is None:
        return None, None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None, 'budget_seconds must be a positive integer; budget not checked'
    return value, None


def budget_report(budget, steps, run_seconds):
    """Compare a passed run's total step time with its budget. Advisory: never changes status.

    The budget covers the run's recorded steps: the profile's checks plus the
    launcher's quick whitespace check. Other launcher preflight and the
    after-state checks are excluded from the comparison. run_seconds records
    run() from receipt setup to the end, for reference.
    """
    spent = round(sum(step.get('seconds', 0) for step in steps), 3)
    slowest = sorted(steps, key=lambda step: step.get('seconds', 0), reverse=True)[:5]
    return {'budget_seconds': budget, 'step_seconds': spent, 'run_seconds': round(run_seconds, 3),
            'over': spent > budget,
            'slowest': [{'name': step['name'], 'seconds': step.get('seconds', 0)} for step in slowest],
            'note': 'advisory; compares step time only; compare only runs on an otherwise idle machine'}


def run(args, profiles):
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    started = datetime.now(timezone.utc)
    started_clock = time.monotonic()
    (output / 'README.txt').write_text(
        f'Owner: whoever ran merge-evidence. Step logs can hold private output; inspect before sharing.\n'
        f'Purpose: exact-commit local check receipt. Review retention by '
        f'{(started + timedelta(days=7)).date()}. Nothing here is deleted automatically.\n', encoding='utf-8')
    report = {'schema_version': 1, 'repository': args.repo, 'status': 'running',
              'started_at': started.isoformat(), 'steps': [],
              'not_run': ['whitespace', *step_names(profiles[args.repo])],
              'coverage': 'the profile steps only; a step that skips checks internally still reports passed, so read its log',
              'launcher_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              'launcher_manifest_sha256': hashlib.sha256(args.manifest.read_bytes()).hexdigest()}
    receipt = output / 'receipt.json'
    save(receipt, report)
    root = env = git_env = head = budget = None
    handoff = False
    try:
        profile = checked_profile(profiles[args.repo])
        budget, budget_problem = budget_seconds(profile)
        if budget_problem:
            report['budget'] = {'invalid': budget_problem}
        root = args.root.resolve(strict=True)
        # Two environments. git_env is the scrubbed caller environment and is the
        # only one the launcher's own Git calls ever see. env adds the profile's
        # variables and the PATH edits, and goes to the probe and the steps. A
        # profile that sets HOME or XDG_CONFIG_HOME could otherwise point the
        # launcher's Git at a config file the commit under test controls.
        git_env = clean_environment()
        env = dict(git_env)
        reserved = reserved_environment_names(git_env)
        for name in profile.get('environment', {}):
            if name.upper() in reserved or name.upper().startswith('GIT_CONFIG_'):
                raise ValueError(f'profile "environment" may not set {name}: the launcher controls it')
        env.update(profile.get('environment', {}))
        report['declared_environment_keys'] = sorted(profile.get('environment', {}))
        # Ensure --python also reaches scripts which probe Python on PATH.
        # A POSIX venv interpreter is normally a symlink. Resolving it would
        # bypass the adjacent pyvenv.cfg and silently select base site-packages.
        python_path = Path(args.python).absolute()
        if not python_path.is_file():
            raise ValueError('selected Python interpreter is missing')
        if os.name != 'nt' and not os.access(python_path, os.X_OK):
            raise ValueError('selected Python interpreter is not executable')
        python = str(python_path)
        native_bash = runtimes(python)['bash']
        if os.name == 'nt' and native_bash:
            env['PATH'] = str(Path(native_bash[0]).parent) + os.pathsep + env['PATH']
        env['PATH'] = str(Path(python).parent) + os.pathsep + env.get('PATH', '')
        # Never let a caller's stale handoff reach a profile that did not opt in.
        env.pop(PYTHON_HANDOFF, None)
        if Path(git(root, git_env, 'rev-parse', '--show-toplevel')).resolve() != root:
            raise ValueError('root must name the checkout root')
        if repository_identity(git(root, git_env, 'remote', 'get-url', 'origin')) != expected_origin(profile):
            raise ValueError('origin does not match the selected repository')
        head = git(root, git_env, 'rev-parse', '--verify', 'HEAD^{commit}')
        base_ref = args.base or 'origin/' + profile['branch']
        base = git(root, git_env, 'rev-parse', '--verify', '--end-of-options', base_ref + '^{commit}')
        report.update(head=head, base=base, base_ref=base_ref, root=str(root),
                      base_freshness='local ref snapshot; caller must fetch before running')
        if git(root, git_env, 'status', '--porcelain=v1', '--untracked-files=all'):
            raise ValueError('checkout must be clean, including untracked files')
        report['hidden_index_before'] = hidden_index_paths(root, git_env)
        if report['hidden_index_before']:
            raise ValueError('checkout has assume-unchanged or skip-worktree entries')
        subprocess.run([GIT, '-C', str(root), 'merge-base', '--is-ancestor', base, head],
                       env=git_env, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for name in profile.get('absent', []):
            if (root / name).exists():
                raise ValueError(f'merge-blocking file present: {name}')
        for name in profile.get('required_paths', []):
            if not (root / name).exists():
                raise ValueError(f'explicit dependency setup is missing: {name}')
        report['source_blobs'] = {}
        for name in profile['sources']:
            try:
                report['source_blobs'][name] = git(root, git_env, 'rev-parse', head + ':' + name)
            except subprocess.CalledProcessError:
                raise ValueError(f'source not found at the head commit: {name}') from None
        # The probe executes --python (and any .pth beside it), so it runs only after every
        # checkout check above: root, origin, clean tree, hidden index, ancestry and paths.
        handoff = bool(profile.get('python_handoff'))
        try:
            probe = subprocess.run([python, '-c', IDENTITY_PROBE], env=env, capture_output=True,
                                   text=True, encoding='utf-8', timeout=60)
        except (OSError, subprocess.SubprocessError):
            # Never substitute another interpreter: a selection that cannot start is refused.
            raise ValueError('selected Python interpreter is not runnable') from None
        if probe.returncode != 0:
            raise ValueError('selected Python interpreter failed its identity probe')
        try:
            identity = json.loads(probe.stdout)
        except ValueError:
            raise ValueError('selected Python interpreter printed no identity') from None
        report['python'] = {'selected': python, 'selected_identity': identity,
                            'handoff': PYTHON_HANDOFF if handoff else None}
        marker = profile.get('python_identity_marker')
        if handoff:
            if not marker:
                raise ValueError('python_handoff needs a python_identity_marker')
            env[PYTHON_HANDOFF] = python
            report['python']['observed'] = []
        values = {'root': str(root), 'output': str(output), 'head': head, 'base': base}
        programs = runtimes(python)
        commands = [(step[0], expand(step[1:], values, programs)) for step in profile['steps']]
        commands.insert(0, ('whitespace', [GIT, 'diff', '--check', base, head]))
        for index, (name, command) in enumerate(commands):
            report['not_run'] = [n for n, _ in commands[index+1:]]
            report['steps'].append({'name': name, 'command': command,
                                    'log': f'{index:02}-{name}.log', 'status': 'starting'})
            save(receipt, report)
            print(f'RUN {args.repo}: {name}', flush=True)
            # The whitespace step is the launcher's own Git call, so it gets
            # git_env like the rest. Only the profile's steps see the profile.
            step_env = git_env if index == 0 else env
            step = run_step(command, root, step_env, output / f'{index:02}-{name}.log', args.timeout)
            report['steps'][-1].update(step)
            if handoff and (output / f'{index:02}-{name}.log').is_file():
                report['python']['observed'] += observed_identities(
                    output / f'{index:02}-{name}.log', marker)
            save(receipt, report)
            if step['status'] != 'passed':
                # Fixed text only: the step's own reason, or its exit code.
                report.update(status=step['status'], reason=f'step {name}: ' + (
                    step.get('reason') or f'exited {step.get("exit_code")}'))
                break
        else:
            report['status'] = 'passed'
            problem = handoff_problem(report['python']) if handoff else None
            if problem:
                report.update(status='invalidated', reason='selected Python not honored: ' + problem)
    except KeyboardInterrupt:
        report.update(status='interrupted', reason='interrupted outside an active command')
        if report['steps'] and report['steps'][-1]['status'] == 'starting':
            report['steps'][-1]['status'] = 'interrupted'
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        # Git stderr and environment can contain private paths/credential-bearing
        # remote URLs. Keep raw diagnostics out of shared summary fields.
        report.update(status='setup_failed', reason=str(error) if isinstance(error, ValueError)
                      else f'{type(error).__name__}: preflight or receipt operation failed')
    except Exception as error:
        # Anything unforeseen still ends in a finished receipt, never one left at "running".
        report.update(status='error', reason=f'{type(error).__name__}: unexpected launcher error')
    finally:
        if root is not None and git_env is not None and head is not None:
            try:
                report['head_after'] = git(root, git_env, 'rev-parse', 'HEAD')
                report['status_after'] = git(root, git_env, 'status', '--porcelain=v1', '--untracked-files=all')
                report['hidden_index_after'] = hidden_index_paths(root, git_env)
                report['inputs_changed'] = bool(report['head_after'] != head or
                    report['status_after'] or report['hidden_index_after'])
                if report['inputs_changed'] and report['status'] == 'passed':
                    report.update(status='invalidated', reason='checkout changed during checks; nothing was reverted')
            except Exception:
                # An error here must not stop the receipt being finished below.
                # (An interrupt still can: the exit is non-zero either way.)
                report['after_state'] = 'unavailable'
                if report['status'] == 'passed':
                    report.update(status='invalidated', reason='after-state verification failed')
        if report['status'] == 'passed' and budget is not None:
            report['budget'] = budget_report(budget, report['steps'], time.monotonic() - started_clock)
        report['finished_at'] = datetime.now(timezone.utc).isoformat()
        save(receipt, report)
    if report.get('budget', {}).get('invalid'):
        print(f'BUDGET CONFIG WARNING {args.repo}: {report["budget"]["invalid"]}', flush=True)
    if report['status'] == 'passed' and report.get('budget', {}).get('over'):
        slow = ', '.join(f"{s['name']} {s['seconds']:.0f}s" for s in report['budget']['slowest'])
        print(f'BUDGET WARNING {args.repo}: {report["budget"]["step_seconds"]:.0f}s of checks against a '
              f'{report["budget"]["budget_seconds"]}s budget (slowest: {slow}). Advisory only.', flush=True)
    # Reasons are fixed text written by this file, never raw Git or child output.
    detail = f' ({report["reason"]})' if report.get('reason') else ''
    print(f'{args.repo}: {report["status"]}{detail}; receipt={receipt}', flush=True)
    return 0 if report['status'] == 'passed' else 130 if report['status'] == 'interrupted' else 1


def main(argv=None):
    locate = argparse.ArgumentParser(add_help=False)
    locate.add_argument('--manifest', type=Path, default=DEFAULT_MANIFEST)
    manifest = locate.parse_known_args(argv)[0].manifest.resolve()
    wants_help = any(arg in ('-h', '--help', '--version') for arg in (sys.argv[1:] if argv is None else argv))
    try:
        profiles = load_profiles(manifest)
    except ValueError as error:
        if not wants_help:
            print(f'merge-evidence: {error}', file=sys.stderr)
            return 1
        profiles = {}  # --help and --version must work before a manifest exists
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--manifest', type=Path, default=DEFAULT_MANIFEST,
                        help='profiles file; default merge-evidence.json beside this script')
    parser.add_argument('--version', action='version', version=f'merge-evidence {__version__}')
    parser.add_argument('--list', action='store_true', help='show supported profiles without running checks')
    parser.add_argument('--repo', choices=sorted(profiles) or None, help='profile name from the manifest')
    parser.add_argument('--root', type=Path, help='clean checkout to validate; never pulled or reset')
    parser.add_argument('--base', help='fetched base ref; defaults to origin/<profile branch>')
    parser.add_argument('--python', default=sys.executable, help='absolute path of the Python the checks must use')
    parser.add_argument('--output', type=Path,
                        help=f'new receipt directory; default <root>/{EVIDENCE_DIR}/<unique ID>')
    parser.add_argument('--timeout', type=int, default=7200,
                        help='seconds per step, including owned cleanup on timeout')
    args = parser.parse_args(argv)
    args.manifest = manifest
    if args.list:
        print(json.dumps(profiles, indent=2))
        return 0
    if not args.repo or not args.root:
        parser.error('--repo and --root are required unless --list is used')
    if not 1 <= args.timeout <= 86400:
        parser.error('--timeout must be between 1 and 86400 seconds')
    try:
        if args.output is None:
            # The launcher may live in a read-only installation. Evidence
            # belongs to the target, and a typo must not create a new target.
            try:
                target = args.root.resolve(strict=True)
            except OSError:
                raise ValueError('target root is missing or inaccessible; pass --output to retain setup-failure evidence') from None
            if not target.is_dir():
                raise ValueError('target root is not a directory; pass --output to retain setup-failure evidence')
            env = clean_environment()
            if Path(git(target, env, 'rev-parse', '--show-toplevel')).resolve() != target:
                raise ValueError('root must name the checkout root; pass --output to retain setup-failure evidence')
            if repository_identity(git(target, env, 'remote', 'get-url', 'origin')) != expected_origin(profiles[args.repo]):
                raise ValueError('origin does not match the selected repository; pass --output to retain setup-failure evidence')
            args.output = target / EVIDENCE_DIR / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
            # Check the evidence directory itself: run() writes README.txt and
            # step logs beside receipt.json, and Git cannot re-include a file
            # beneath an ignored directory, so an ignored directory covers all.
            subprocess.run([GIT, '-C', str(target), 'check-ignore', '-q', '--',
                            args.output.relative_to(target).as_posix() + '/'],
                           env=env, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return run(args, profiles)
    except ValueError as error:
        print(f'merge-evidence default output refused: {error}', file=sys.stderr)
        return 1
    except subprocess.SubprocessError:
        print(f'merge-evidence default output requires the selected checkout and an ignored {EVIDENCE_DIR}/ path; pass --output to retain setup-failure evidence', file=sys.stderr)
        return 1
    except OSError as error:
        print(f'merge-evidence could not retain its receipt: {type(error).__name__}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    def interrupted(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    raise SystemExit(main())
