"""Publish generated README sections and self-contained overview SVGs.

No Git operations or measurements are performed here. Only generated report
assets and delimited README sections are changed.
"""
from pathlib import Path
import re
import shutil


DATA_URL = 'https://github.com/pyutils/line_profiler_benchmarks_data/tree/main/reports'


def replace_section(path, name, body, before=None):
    """Replace one generated Markdown section, retaining all other prose."""
    begin = f'<!-- lpbench:{name}:begin -->'
    end = f'<!-- lpbench:{name}:end -->'
    original = path.read_text(encoding='utf8')
    block = f'{begin}\n\n{body.strip()}\n\n{end}'
    if begin in original or end in original:
        if original.count(begin) != 1 or original.count(end) != 1 or original.index(begin) > original.index(end):
            raise ValueError(f'invalid generated section markers in {path}')
        start, stop = original.index(begin), original.index(end) + len(end)
        updated = original[:start] + block + original[stop:]
    elif before and before in original:
        updated = original.replace(before, block + '\n\n' + before, 1)
    else:
        updated = original.rstrip() + '\n\n' + block + '\n'
    if updated != original:
        path.write_text(updated, encoding='utf8')


def choose_overview(reports, campaign=None):
    """Choose one campaign and policy, never pool campaigns or machines.

    Prefer a wide reference matrix (valid Python versions, then target
    revisions, then valid cells); use the default instrumentation policy
    when available. Explicit campaign selection overrides the ranking.
    """
    from .rollup import report_policies
    options = []
    for report, output in reports:
        if campaign and report['campaign_id'] != campaign:
            continue
        if 'tight_loop' in report.get('inconsistent_cases', []):
            continue
        for policy in report_policies(report):
            rows = [r for r in report['cases'] if r['case'] == 'tight_loop'
                    and r['status'] == 'ok' and r.get('added_ns_per_unit') is not None
                    and (r['requested_backend'], r['wrap'], r['tsc']) == policy]
            if not rows:
                continue
            score = (policy == ('auto', 'off', 'auto'),
                     len({r['python_index'] for r in rows}),
                     len({r['target_index'] for r in rows}), len(rows),
                     report['campaign_id'])
            options.append((score, report, output, policy))
    if not options:
        raise ValueError('no valid tight_loop measurements for README overview in selected campaigns')
    _, report, output, policy = max(options, key=lambda x: x[0])
    return report, output, policy


def publish_overview(root, data_root, headline, reports):
    from .rollup import report_policies, policy_suffix
    report, output, policy = headline
    suffix = policy_suffix(report_policies(report), policy)
    campaign = report['campaign_id']
    if not re.fullmatch(r'[0-9a-f]{32}', campaign):
        raise ValueError('invalid overview campaign ID')
    figures = root / 'docs' / 'figures'
    figures.mkdir(parents=True, exist_ok=True)
    tight = output / 'cases' / f'tight_loop-added-per-unit{suffix}.svg'
    if not tight.is_file():
        raise ValueError('missing generated tight_loop plot')
    shutil.copyfile(tight, figures / 'historical-tight-loop.svg')
    aggregate = output / f'slowdown{suffix}.svg'
    lines = ['## Historical profiling performance', '',
             '![Historical tight-loop overhead](docs/figures/historical-tight-loop.svg)', '',
             'Additional nanoseconds per loop iteration, subtracting the unprofiled '
             'control. Lower is better. Open markers denote legacy tracing; filled '
             'markers denote monitoring. Missing measurements are not interpolated.', '']
    if aggregate.is_file():
        shutil.copyfile(aggregate, figures / 'historical-slowdown.svg')
        lines.extend(['![Historical aggregate slowdown](docs/figures/historical-slowdown.svg)', '',
                      'Geometric mean of median paired runtime ratios over the fixed cohort: '
                      + ', '.join(f'`{n}`' for n in report['cohorts'][report['primary_cohort']]) + '.', ''])
    lines.extend([f'Machine: `{report["machine"]}`. Campaign: `{campaign}`. '
                  f'Policy: `{ " / ".join(policy) }`.', '',
                  f'Manifest SHA-256: `{report["manifest_sha256"]}`.', '',
                  f'[Full report, workload plots, and data]({DATA_URL}/{campaign}). '
                  'Historical measurements are descriptive, not controlled cross-version regression gates. '
                  'Regenerate with `python -m lpbench rollup --all --publish --update-readme`.'])
    replace_section(root / 'README.md', 'overview', '\n'.join(lines), before='## Quick start')
    # Refresh the data index from generated reports, retaining hand-written
    # text and listing already published reports that were not regenerated.
    import json
    index = ['## Generated campaign reports', '',
             '| Campaign | Machine | Workloads | Measured environments | Report |',
             '|---|---|---:|---:|---|']
    for path in sorted((data_root / 'reports').glob('*/summary.json')):
        if not re.fullmatch(r'[0-9a-f]{32}', path.parent.name):
            continue
        item = json.loads(path.read_text(encoding='utf8'))
        cid = item['campaign_id']
        if cid != path.parent.name:
            raise ValueError('report directory does not match campaign ID')
        machine = str(item['machine']).replace('|', r'\|').replace('\n', ' ')
        index.append(f'| `{cid}` | {machine} | {len(item["config"]["cases"])} | '
                     f'{item["cell_counts"].get("measured", 0)} | [Report](reports/{cid}/README.md) |')
    if (data_root/'reports'/'coverage'/'all'/'README.md').is_file():
        index.extend(['', '[Archive-wide case and machine coverage](reports/coverage/all/README.md).'])
    if (data_root/'reports'/'comparisons'/'README.md').is_file():
        index.extend(['', '[Matched cross-machine comparisons](reports/comparisons/README.md).'])
    replace_section(data_root / 'README.md', 'report-index', '\n'.join(index))
    print(f'Updated README figures from campaign {campaign}, policy {" / ".join(policy)}')
