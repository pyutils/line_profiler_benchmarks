"""Branch-oriented data repository management, with append-only validation.

Git still owns the worktree, index and history. No resets, force pushes,
implicit rebases or commits to the superproject are performed here.
"""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path, PurePosixPath
import re
import subprocess

from . import results

NAME = 'line_profiler_benchmarks_data'
REL = Path('submodules') / NAME
BRANCH = 'main'
RAW = ('runs', 'campaigns')


def git(repo, *args, check=True, capture=True):
    result = subprocess.run(['git', '-C', str(repo), *args], check=False,
                            capture_output=capture, text=True)
    if check and result.returncode:
        detail = (result.stderr or '').strip()
        raise RuntimeError(f'git {args[0]} failed in {repo} (exit {result.returncode})'
                           + (f': {detail}' if detail else ''))
    return result


def out(repo, *args):
    return git(repo, *args).stdout.strip()


def exists(repo, ref):
    return git(repo, 'rev-parse', '--verify', '--quiet', ref, check=False).returncode == 0


def ancestor(repo, a, b):
    rc = git(repo, 'merge-base', '--is-ancestor', a, b, check=False).returncode
    if rc not in (0, 1):
        raise ValueError(f'cannot establish ancestry of {a} and {b}')
    return rc == 0


def branch(repo):
    return git(repo, 'symbolic-ref', '--quiet', '--short', 'HEAD', check=False).stdout.strip()


def dirty(repo):
    return bool(out(repo, 'status', '--porcelain', '--untracked-files=all'))


def require_repo(root):
    path = root / REL
    if not (path / '.git').exists():
        raise ValueError('data submodule not initialized; run lpbench data init')
    return path


def attach_main(repo):
    """Preserve detached commits, and never silently switch a contributor branch."""
    current = branch(repo)
    if current and current != BRANCH:
        raise ValueError(f'data is on branch {current!r}; switch to main explicitly (or use Git for your contribution branch)')
    if current == BRANCH:
        return
    head = out(repo, 'rev-parse', 'HEAD')
    if not exists(repo, 'refs/heads/main'):
        git(repo, 'switch', '-c', BRANCH, capture=False)
    elif ancestor(repo, 'main', head):
        # Fast-forward only. Detached work is retained on main, including when
        # its commit has not been pushed. Git refuses if main is used elsewhere.
        git(repo, 'branch', '-f', BRANCH, head, capture=False)
        git(repo, 'switch', BRANCH, capture=False)
    elif ancestor(repo, head, 'main'):
        if dirty(repo):
            raise ValueError('detached checkout is behind main with local changes; commit to a rescue branch or stash before switching')
        git(repo, 'switch', BRANCH, capture=False)
    else:
        raise ValueError(f'detached commit {head} diverges from local main; preserve it with git switch -c rescue-data, then reconcile manually')


def init(root):
    path = root / REL
    if not (path / '.git').exists():
        git(root, 'submodule', 'update', '--init', '--checkout', '--', REL.as_posix(), capture=False)
    path = require_repo(root)
    attach_main(path)
    # Developer mode is local only: fresh clones retain exact pinned checkout
    # semantics. Explicit --checkout overrides this setting for snapshot users.
    git(root, 'config', f'submodule.{NAME}.update', 'none')
    git(root, 'config', 'submodule.recurse', 'false')
    git(path, 'config', 'pull.ff', 'only')
    git(path, 'config', 'push.default', 'simple')
    if exists(path, 'refs/remotes/origin/main'):
        git(path, 'branch', '--set-upstream-to=origin/main', BRANCH)
    return path


def safe_path(root, relative):
    if not isinstance(relative, str) or '\\' in relative:
        raise ValueError(f'invalid relative path {relative!r}')
    posix = PurePosixPath(relative)
    if posix.is_absolute() or '..' in posix.parts or len(posix.parts) != 2:
        raise ValueError(f'invalid measurement path {relative!r}')
    path = root.joinpath(*posix.parts)
    if not path.resolve().is_relative_to(root.resolve()) or path.is_symlink() or path.parent.is_symlink():
        raise ValueError(f'unsafe measurement path {relative!r}')
    return path


def manifests(repo):
    for path in sorted((repo / 'campaigns').glob('*/manifest.json')):
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError(f'unsafe manifest path: {path}')
        plan = json.loads(path.read_text(encoding='utf8'))
        if (plan.get('kind') != 'historical-campaign' or plan.get('schema_version') != 1
                or not re.fullmatch(r'[0-9a-f]{32}', path.parent.name) or plan.get('id') != path.parent.name):
            raise ValueError(f'invalid manifest identity: {path}')
        yield path, plan


def validate_archive(repo):
    """Validate existing schema, IDs and measured-cell references, not performance.

    Failures, skips and partial campaigns are legitimate scientific data.
    """
    for folder in RAW:
        base = repo / folder
        if base.is_symlink():
            raise ValueError(f'unsafe data directory: {base}')
        for path in base.rglob('*'):
            rel = path.relative_to(base)
            if path.is_symlink() or (path.is_file() and (len(rel.parts) != 2 or
                    (path.suffix != '.json' if folder == 'runs' else path.name != 'manifest.json'))):
                raise ValueError(f'unexpected file in raw data directory: {path}')
    records = {}
    for path in sorted((repo / 'runs').glob('*/*.json')):
        rel = path.relative_to(repo / 'runs').as_posix()
        safe_path(repo / 'runs', rel)
        run = results.read_run(path)
        rid = run['run_id']
        if not isinstance(rid, str) or not re.fullmatch(r'[0-9a-f]{32}', rid):
            raise ValueError(f'invalid run ID: {path}')
        if rid in records:
            raise ValueError(f'duplicate run ID {rid}: {path}')
        if path.parent.name != results._safe(run['machine']):
            raise ValueError(f'machine directory does not match run: {path}')
        records[rid] = (rel, run)
    count = cells = 0
    linked = set()
    for path, plan in manifests(repo):
        count += 1
        ids = set()
        for cell in plan['cells']:
            cid = cell['id']
            if cid in ids:
                raise ValueError(f'duplicate cell {cid}: {path}')
            ids.add(cid)
            if cell['status'] not in ('pending', 'running', 'not-selected', 'failed', 'measured'):
                # See the planner for its allowed status vocabulary.
                raise ValueError(f'unknown cell status: {path}: {cell["status"]}')
            if cell['status'] != 'measured':
                continue
            cells += 1
            rid = cell['run_id']
            rel = cell['history_path']
            safe_path(repo / 'runs', rel)
            if rid in linked or rid not in records or records[rid][0] != rel:
                raise ValueError(f'missing, duplicated or mismatched measurement: {path}: {rid}')
            linked.add(rid)
            run = records[rid][1]
            target = plan['targets'][cell['target']]
            py = plan['pythons'][cell['python']]['environment']
            cfg = plan['config']
            if (run['target'].get('campaign_id') != plan['id'] or run['machine'] != plan['machine']
                    or run['suite_id'] != plan['suite_id'] or run['environment'] != py
                    or run['target']['revision'] != target['revision']
                    or run['target'].get('ref') != target['ref']
                    or run['config']['wrap'] != cell['wrap'] or run['config']['tsc'] != cell['tsc']
                    or (cell['backend'] != 'auto' and run['config']['backend'] != cell['backend'])
                    or any(run['config'][k] != cfg[k] for k in ('samples', 'warmups', 'scale'))
                    or {c['name'] for c in run['cases']} != set(cfg['cases'])
                    or {c['name']: c['case_id'] for c in run['cases'] if 'case_id' in c} != cfg.get('case_ids', {})):
                raise ValueError(f'measurement disagrees with manifest: {path}: {rid}')
            actual = Counter(c['status'] for c in run['cases'])
            if any(cell.get('counts', {}).get(s) != actual[s] for s in ('ok', 'invalid', 'error', 'skipped')):
                raise ValueError(f'case counts disagree with manifest: {path}: {rid}')
    # An interrupted recorder can leave an unreferenced immutable measurement.
    # Keep it, and surface the issue rather than delete it or count it as a cell.
    orphaned = [rid for rid, (_, run) in records.items()
                if run['target'].get('campaign_id') and rid not in linked]
    print(f'Validated {len(records)} raw records, {count} manifests, {cells} measured cells; '
          f'{len(orphaned)} unlinked campaign records.')
    for rid in orphaned:
        print(f'  Unlinked (resume campaign or investigate): {rid}')
    return len(records), count, cells


def validate_manifest_update(before, after, path):
    # An existing campaign may advance on resume; its definition and completed
    # cells may not change. Completed failures can be retried if not measured.
    if {k: v for k, v in before.items() if k != 'cells'} != {k: v for k, v in after.items() if k != 'cells'}:
        raise ValueError(f'campaign definition changed: {path}')
    old = {c['id']: c for c in before['cells']}
    new = {c['id']: c for c in after['cells']}
    if old.keys() != new.keys():
        raise ValueError(f'campaign cell identity changed: {path}')
    for cid, cell in old.items():
        other = new[cid]
        for k in ('id', 'target', 'python', 'backend', 'wrap', 'tsc', 'build_recipe'):
            if cell.get(k) != other.get(k):
                raise ValueError(f'campaign cell definition changed: {path}: {cid}')
        if cell['status'] in ('measured', 'not-selected') and cell != other:
            raise ValueError(f'completed or excluded cell changed: {path}: {cid}')


def validate_changes(repo, base):
    """Check worktree against an existing published tree (including staged changes)."""
    # Diff only paths changed relative to base: do not reread all history blobs.
    changes = git(repo, 'diff', '--name-status', '-z', '--no-renames', base, '--', *RAW).stdout.split('\0')
    for status, rel in zip(changes[0::2], changes[1::2]):
        if not status or status == 'A':
            continue
        path = repo / rel
        if rel.startswith('runs/'):
            raise ValueError(f'published raw measurement is immutable: {rel} ({status})')
        if status != 'M' or not rel.endswith('/manifest.json') or not path.is_file():
            raise ValueError(f'published campaign cannot be removed or replaced: {rel} ({status})')
        before = json.loads(git(repo, 'show', f'{base}:{rel}').stdout)
        after = json.loads(path.read_text(encoding='utf8'))
        validate_manifest_update(before, after, rel)


def validate(repo, base=None):
    try:
        summary = validate_archive(repo)
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError(f'malformed archive: {exc}') from exc
    if base:
        validate_changes(repo, base)
        print(f'Append-only policy verified against {base}.')
    return summary


def fetch(repo):
    git(repo, 'fetch', 'origin', 'refs/heads/main:refs/remotes/origin/main', capture=False)
    if not exists(repo, 'refs/remotes/origin/main'):
        raise ValueError('origin/main not available')
    git(repo, 'branch', '--set-upstream-to=origin/main', BRANCH)


def integrate(repo, merge=False):
    remote = 'origin/main'
    if ancestor(repo, remote, 'HEAD'):
        return
    if dirty(repo):
        raise ValueError('remote has new commits and data worktree is dirty; commit or stash local changes, then run data sync')
    if ancestor(repo, 'HEAD', remote):
        git(repo, 'merge', '--ff-only', remote, capture=False)
    elif merge:
        # Never resolve conflicts or overwrite measurements automatically.
        # Validate local branch against the common ancestor before merging.
        validate_changes(repo, out(repo, 'merge-base', 'HEAD', remote))
        git(repo, 'merge', '--no-ff', '--no-edit', remote, capture=False)
    else:
        raise ValueError('local and origin/main have diverged; review and run lpbench data sync --merge (no rebase or force push)')


def sync(root, merge=False):
    repo = init(root)
    fetch(repo)
    integrate(repo, merge)
    print('Data checkout is on main. Parent snapshot is unchanged.')
    return repo


def status(root):
    repo = require_repo(root)
    print(f'Data repository: {repo}')
    print(f'Parent pin (HEAD): {out(root, "rev-parse", f"HEAD:{REL.as_posix()}")}')
    print(f'Data HEAD: {out(repo, "rev-parse", "HEAD")} ({branch(repo) or "detached"})')
    print(out(repo, 'status', '--short', '--branch'))
    if exists(repo, 'origin/main'):
        print('Ahead/behind cached origin/main: ' + out(repo, 'rev-list', '--left-right', '--count', 'HEAD...origin/main'))
    print('Remote: ' + out(repo, 'remote', 'get-url', 'origin'))


def size(repo):
    rows = Counter(); sizes = Counter()
    for path in repo.rglob('*'):
        rel = path.relative_to(repo)
        if '.git' in rel.parts or not path.is_file() or path.is_symlink():
            continue
        rows[rel.parts[0]] += 1
        sizes[rel.parts[0]] += path.stat().st_size
    print(f'{"Category":<20} {"Files":>10} {"MiB":>12}')
    for k in sorted(rows):
        print(f'{k:<20} {rows[k]:10d} {sizes[k]/2**20:12.3f}')
    print(f'{"Total":<20} {sum(rows.values()):10d} {sum(sizes.values())/2**20:12.3f}')
    print('\nGit objects (includes history):\n' + out(repo, 'count-objects', '-vH'))


def commit(root, message=None, reports=False):
    repo = init(root)
    # Validate committed local changes too; a raw edit must not be published
    # simply because someone already committed it.
    base = out(repo, 'merge-base', 'HEAD', 'origin/main') if exists(repo, 'origin/main') else 'HEAD'
    validate(repo, base)
    paths = [p for p in (*RAW, *(('reports', 'README.md') if reports else ())) if (repo / p).exists()]
    if not paths:
        print('No data paths to commit.')
        return repo
    # Never include unrelated staged changes in the generated commit.
    git(repo, 'add', '--', *paths, capture=False)
    rc = git(repo, 'diff', '--cached', '--quiet', '--', *paths, check=False).returncode
    if rc not in (0, 1):
        raise ValueError('cannot inspect staged data')
    if rc == 0:
        print('No new selected data to commit.')
        return repo
    git(repo, 'commit', '--only', '-m', message or ('Publish benchmark reports' if reports else 'Record benchmark data'), '--', *paths, capture=False)
    return repo


def publish(root, message=None, reports=False, merge=False, pin=False):
    repo = init(root)
    # Fetch before committing, but validate local history against its fork point
    # until concurrent commits have been integrated.
    fetch(repo)
    commit(root, message, reports)
    integrate(repo, merge)
    # Full working-tree validation plus immutable changes against published main.
    # Ensure any raw changes not included in the commit cannot masquerade as
    # evidence for a manifest we are about to publish.
    if out(repo, 'status', '--porcelain', '--untracked-files=all', '--', *RAW):
        raise ValueError('raw/campaign changes remain uncommitted; review before pushing')
    validate(repo, 'origin/main')
    git(repo, 'push', 'origin', 'main', capture=False)
    if pin:
        # Do not pin a fork-only commit into the public benchmark repository.
        urls = [out(repo, 'remote', 'get-url', 'origin').rstrip('/'),
                out(repo, 'remote', 'get-url', '--push', 'origin').rstrip('/')]
        canonical = ('https://github.com/pyutils/' + NAME, 'git@github.com:pyutils/' + NAME,
                     'ssh://git@github.com/pyutils/' + NAME)
        if not all(any(url in (u, u + '.git') for u in canonical) for url in urls):
            raise ValueError('data pushed; parent pin not staged because origin is not the canonical data repository')
        pinned = out(root, 'rev-parse', f':{REL.as_posix()}')
        if not ancestor(repo, pinned, 'HEAD'):
            raise ValueError('data pushed; refusing to move the parent pin backwards or across divergent history')
        git(root, 'add', '--', REL.as_posix(), capture=False)
        print('Staged parent data pointer; commit it with your ordinary parent commit.')
    else:
        print('Data published; parent pointer unchanged. Use --pin to stage it after publishing to canonical origin.')
    return repo


def add_parser(sub):
    parser = sub.add_parser('data', help='manage the data submodule as a normal main-branch checkout')
    commands = parser.add_subparsers(dest='data_command', required=True)
    for name, help_text in [('init', 'initialize and attach main; configure local developer mode'),
                            ('status', 'show branch, parent pin and cached remote state'),
                            ('size', 'report working tree and Git object storage'),
                            ('validate', 'check raw records and manifest references')]:
        p = commands.add_parser(name, help=help_text)
        if name == 'validate':
            p.add_argument('--base', help='also enforce append-only changes against this Git ref')
            p.add_argument('--data-root', type=Path, help='validate a separate data checkout (e.g. PR CI)')
    p = commands.add_parser('sync', help='fetch and fast-forward local main')
    p.add_argument('--merge', action='store_true', help='allow a normal merge on divergent main; conflicts remain for review')
    for name in ('commit', 'publish'):
        p = commands.add_parser(name, help='commit raw records locally' if name == 'commit' else 'commit, sync and push data main')
        p.add_argument('-m', '--message', help='commit message')
        p.add_argument('--reports', action='store_true', help='also commit derived reports and data README')
        if name == 'publish':
            p.add_argument('--merge', action='store_true', help='allow a normal merge on divergent main')
            p.add_argument('--pin', action='store_true', help='stage parent data pointer after successful canonical push')


def dispatch(args, root):
    command = args.data_command
    if command == 'init':
        init(root)
        print('Data checkout is on main; local submodule update policy is none. Use data sync to update it.')
    elif command == 'sync':
        sync(root, args.merge)
    elif command == 'status':
        status(root)
    elif command == 'size':
        size(require_repo(root))
    elif command == 'validate':
        repo = args.data_root.resolve() if args.data_root else require_repo(root)
        if not (repo / '.git').exists():
            raise ValueError('validation root must be a Git data checkout')
        validate(repo, args.base)
    elif command == 'commit':
        commit(root, args.message, args.reports)
    elif command == 'publish':
        publish(root, args.message, args.reports, args.merge, args.pin)
    return 0
