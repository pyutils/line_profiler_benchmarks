"""Exercise branch safety and publication with real local Git repositories."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import uuid

from lpbench import data, results
from test_results import sample


def git(path, *args):
    return subprocess.run(['git', '-C', str(path), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def identity(path):
    git(path, 'config', 'user.name', 'Test')
    git(path, 'config', 'user.email', 'test@example.invalid')


class DataTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.remote = self.tmp / 'remote.git'
        self.remote.mkdir()
        git(self.remote, 'init', '--bare', '-b', 'main')
        seed = self.tmp / 'seed'
        git(self.tmp, 'clone', str(self.remote), str(seed))
        identity(seed)
        (seed / 'README.md').write_text('Data\n')
        self.original = self.add_run(seed)
        git(seed, 'add', '.')
        git(seed, 'commit', '-m', 'Initial data')
        git(seed, 'push', '-u', 'origin', 'main')
        self.root, self.repo = self.checkout('parent')

    def checkout(self, name):
        root = self.tmp / name
        root.mkdir()
        git(root, 'init', '-b', 'main')
        identity(root)
        # Use a real submodule, including the ordinary .git indirection.
        git(root, '-c', 'protocol.file.allow=always', 'submodule', 'add',
            '-b', 'main', '--name', data.NAME, str(self.remote), data.REL.as_posix())
        repo = root / data.REL
        identity(repo)
        git(root, 'commit', '-am', 'Pin data')
        return root, repo

    def add_run(self, repo, machine='host'):
        run = sample()
        run.update(run_id=uuid.uuid4().hex, machine=machine)
        return results.record(run, repo / 'runs')

    def test_detached_commit_recovered_and_no_default_detach(self):
        git(self.repo, 'switch', '--detach')
        self.add_run(self.repo)
        git(self.repo, 'add', 'runs')
        git(self.repo, 'commit', '-m', 'Detached new data')
        head = git(self.repo, 'rev-parse', 'HEAD')
        data.init(self.root)
        self.assertEqual(data.branch(self.repo), 'main')
        self.assertEqual(git(self.repo, 'rev-parse', 'main'), head)
        git(self.root, 'submodule', 'update')
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), head)
        self.assertEqual(data.branch(self.repo), 'main')
        self.assertEqual(git(self.root, 'config', 'submodule.recurse'), 'false')

    def test_detached_divergent_preserved(self):
        base = git(self.repo, 'rev-parse', 'HEAD')
        self.add_run(self.repo)
        git(self.repo, 'add', 'runs')
        git(self.repo, 'commit', '-m', 'main data')
        main = git(self.repo, 'rev-parse', 'main')
        git(self.repo, 'switch', '--detach', base)
        self.add_run(self.repo)
        git(self.repo, 'add', 'runs')
        git(self.repo, 'commit', '-m', 'Other data')
        detached = git(self.repo, 'rev-parse', 'HEAD')
        with self.assertRaisesRegex(ValueError, 'diverges'):
            data.init(self.root)
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), detached)
        self.assertEqual(git(self.repo, 'rev-parse', 'main'), main)

    def test_contribution_branch_not_switched(self):
        git(self.repo, 'switch', '-c', 'contribution')
        with self.assertRaisesRegex(ValueError, 'contribution'):
            data.init(self.root)
        self.assertEqual(data.branch(self.repo), 'contribution')

    def test_fast_forward_and_concurrent_publish(self):
        root2, repo2 = self.checkout('other')
        pin = git(self.root, 'rev-parse', f':{data.REL.as_posix()}')
        self.add_run(self.repo, 'machine1')
        data.publish(self.root)
        self.assertEqual(git(self.root, 'rev-parse', f':{data.REL.as_posix()}'), pin)
        data.sync(root2)
        self.assertEqual(git(repo2, 'rev-parse', 'HEAD'), git(self.repo, 'rev-parse', 'HEAD'))
        self.add_run(repo2, 'machine2')
        data.commit(root2)
        self.add_run(self.repo, 'machine1')
        data.publish(self.root)
        with self.assertRaisesRegex(ValueError, 'diverged'):
            data.publish(root2)
        data.publish(root2, merge=True)
        self.assertEqual(data.branch(repo2), 'main')
        self.assertEqual(data.validate(repo2), (4, 0, 0))
        self.assertEqual(git(self.remote, 'rev-parse', 'main'), git(repo2, 'rev-parse', 'HEAD'))

    def test_raw_only_commit_does_not_include_reports_or_unrelated_staging(self):
        self.add_run(self.repo)
        (self.repo / 'reports').mkdir()
        (self.repo / 'reports' / 'plot.svg').write_text('<svg/>')
        (self.repo / 'README.md').write_text('Modified\n')
        git(self.repo, 'add', 'README.md')
        data.commit(self.root)
        self.assertEqual(git(self.repo, 'diff', '--cached', '--name-only'), 'README.md')
        self.assertEqual(git(self.repo, 'ls-tree', '--name-only', 'HEAD', 'reports'), '')
        data.commit(self.root, reports=True)
        self.assertEqual(git(self.repo, 'ls-tree', '--name-only', 'HEAD', 'reports'), 'reports')
        self.assertFalse(data.dirty(self.repo))

    def test_reject_modified_raw_even_if_committed(self):
        path = next((self.repo / 'runs').glob('*/*.json'))
        value = results.read_run(path)
        value['cases'][0]['pairs'][0]['profiled_ns'] += 1
        path.write_text(json.dumps(value))
        with self.assertRaisesRegex(ValueError, 'immutable'):
            data.commit(self.root)
        git(self.repo, 'commit', '-am', 'Changed existing data')
        with self.assertRaisesRegex(ValueError, 'immutable'):
            data.publish(self.root)

    def test_invalid_manifest_and_duplicate_records(self):
        path = next((self.repo / 'runs').glob('*/*.json'))
        copy = path.with_name('duplicate.json')
        copy.write_bytes(path.read_bytes())
        with self.assertRaisesRegex(ValueError, 'duplicate run'):
            data.validate(self.repo)
        copy.unlink()
        cid = uuid.uuid4().hex
        manifest = self.repo / 'campaigns' / cid / 'manifest.json'
        manifest.parent.mkdir(parents=True)
        manifest.write_text(json.dumps(dict(kind='historical-campaign', schema_version=1, id=cid,
            cells=[dict(id='cell', status='measured', run_id='not-found', history_path='host/fake.json')])))
        with self.assertRaisesRegex(ValueError, 'missing, duplicated'):
            data.validate(self.repo)

    def test_manifest_only_forward_progress(self):
        old = dict(id='p', cells=[dict(id='c', status='running', target=0, python=0)])
        new = dict(id='p', cells=[dict(id='c', status='measured', target=0, python=0, run_id='r')])
        data.validate_manifest_update(old, new, 'manifest')
        with self.assertRaisesRegex(ValueError, 'completed'):
            data.validate_manifest_update(new, old, 'manifest')
        with self.assertRaisesRegex(ValueError, 'definition'):
            data.validate_manifest_update(old, dict(new, id='other'), 'manifest')

    def test_pin_requires_canonical_remote(self):
        pin = git(self.root, 'rev-parse', f':{data.REL.as_posix()}')
        self.add_run(self.repo)
        with self.assertRaisesRegex(ValueError, 'not the canonical'):
            data.publish(self.root, pin=True)
        self.assertEqual(git(self.root, 'rev-parse', f':{data.REL.as_posix()}'), pin)
        self.assertEqual(git(self.remote, 'rev-parse', 'main'), git(self.repo, 'rev-parse', 'main'))


if __name__ == '__main__':
    unittest.main()
