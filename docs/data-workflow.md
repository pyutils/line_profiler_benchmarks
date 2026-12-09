# Data repository workflow

The data submodule is a normal independent Git repository at
`submodules/line_profiler_benchmarks_data`. The parent gitlink is a snapshot,
not a requirement to work detached. The public `.gitmodules` URL and pinned
snapshot remain suitable for read-only recursive clones.

## Develop on main

Run once per clone (also after an explicit snapshot checkout):

```bash
python -m lpbench data init
python -m lpbench data sync
```

`init` attaches `main` at the existing checkout or safely fast-forwards its
local branch to a detached descendant. If the detached commit diverges from
local main it refuses to switch; save it with `git switch -c rescue-data` in
the data repository and reconcile it manually. It does not fetch. It sets
`submodule.line_profiler_benchmarks_data.update=none` and
`submodule.recurse=false` **in the parent checkout's local config** so ordinary
parent updates leave the working data branch alone. Inside the data checkout,
`pull.ff=only` and `push.default=simple` establish ordinary branch semantics.
`data sync` fetches `origin/main` and fast-forwards only; a local branch ahead
of origin stays ahead. Explicit `--merge` permits a normal merge on divergence.
No automatic conflict resolution, reset, rebase, or force-push. New remote
commits require a clean data worktree to integrate.

The commands `record`, archival `campaign`/`historical`, and published reports
attach a detached default data checkout when safe; they respect an explicitly
chosen non-main contribution branch. Reading the pinned snapshot has no Git
side effects. To return to an exact **index-pinned** snapshot intentionally
(after committing or stashing your work), use
`git submodule update --checkout -- submodules/line_profiler_benchmarks_data`.
That operation deliberately detaches HEAD; `data init` reattaches it. Do not
use `git checkout --recurse-submodules` for routine development.

## Commit and push

Use the same commands on all maintainer machines:

```bash
python -m lpbench data status       # cached origin/main, data HEAD, parent pin
python -m lpbench data size         # file counts, bytes, Git object storage
python -m lpbench data validate     # schema, IDs, manifest/run links
python -m lpbench data publish --merge --pin
```

`data commit` commits local raw files without networking. `data publish`
fetches, validates and commits selected raw files, integrates remote main,
validates again against it, then performs `git push origin main`. Pass
`--merge` to permit ordinary merge commits if both machines made progress.
If a push races another contributor, rerun the publish command; no force.
If a merge conflicts, resolve using Git (or `git merge --abort`) and validate
before publishing. Commit messages can be set with `-m`.

By default only `runs/` and `campaigns/` are committed. `--reports` explicitly
also includes `reports/` and the data README. Existing unrelated staged files
are not included in the generated commit. The command does push all already
committed local main history, so inspect `data status` before publishing.
`--pin` stages the parent gitlink only after a successful push to the canonical
remote, and refuses to move the pin backwards. It never commits or pushes the
parent. Do that in the normal Git workflow, including README and figures if
appropriate. If you work on a fork, omit `--pin` until your commits are merged
into the canonical repository. The tool does not rewrite remote URLs. If SSH
is desired, set the data remote's push URL or configure Git's URL rewrite.

Ordinary Git is supported too:

```bash
cd submodules/line_profiler_benchmarks_data
git status
git add runs campaigns
git commit -m "Record benchmark campaign"
git pull --ff-only
git push
```

For divergence, `git fetch origin && git merge origin/main` is equivalent to
an explicit normal merge; review conflicts and validate. Fork contributors
use a contribution branch and submit a data-only PR, not a parent gitlink.

## Merge and archive policy

- Prefer ordinary merge commits in the data repository, keeping original data
  commit identities reachable. Squash/rebase merging is not required and makes
  pre-merge submodule pins harder to reason about. Pin only published main.
- Protect main from force pushes and deletion. Allow trusted maintainers to
  append directly; use PR review for outside submissions. Requiring PRs for
  everyone is a separate governance decision, not necessary for local testing.
- Raw records are immutable. Retain incorrect, skipped, and failed benchmark
  observations with their status, and append replacement runs with new IDs.
  A campaign manifest may progress on resume; its definition and already
  measured or excluded cells may not be changed. One owner per campaign ID.
- `data validate --base origin/main` checks append-only history against a base
  Git revision. It detects duplicate run IDs, malformed measurements, mismatched
  manifest references, and edits/deletions of published raw data. It warns about
  unlinked campaign records (e.g. a crash between raw recording and checkpoint),
  without erasing evidence. This is structural validation, not an attestation
  that a contributor's hardware or timings are genuine. Review paths, diagnostics,
  private information, and run provenance before publication. Do not publish
  build artifacts, container images, binary dumps, or temporary files.
- Global reports are maintained by designated publishers, not ordinary data
  contributions. Sync first, publish raw data, then regenerate reports from
  the merged archive. If generated reports conflict, regenerate from the merged
  raw archive rather than merging individual SVG/CSV lines or choosing an old
  global index. Keep reference plots and selected campaign reports in Git; local
  exploratory rollups go under ignored `results/` (omit `--publish`).

CI can run the same check from a separate trusted benchmark checkout against
an already checked-out data PR merge tree:

```bash
python -m lpbench data validate --data-root /path/to/data --base BASE_SHA
```

The optional data repository CI policy runs this check against the base commit
of pull requests and before-SHA of ordinary main pushes. It does not execute
benchmark source, workloads or submitted data code. A passing check is useful
review evidence; repository rules must be configured separately to require it.

## Storage budget

At the December 2026 reference snapshot (99 runs), raw records occupy 2.68 MB,
campaign manifests 0.11 MB, and generated reports 3.35 MB. A full 62-case run
uses about 116 KB of JSON; a thousand such run records would use about 116 MB
uncompressed. Actual Git compression depends on the mix of runs and report
versions. Keep raw JSON readable and Git-trackable while this is convenient.
Use `data size` to monitor the object store including history. Avoid committing
every temporary rollup. Generate the full archive-wide reports on demand, and
publish at selected milestones. Revisit storage if checkout size or validation
latency becomes a real issue; preserve existing commit identities and raw data.
No automatic retention/deletion, history rewriting, LFS, or external storage
migration is introduced by this workflow.
