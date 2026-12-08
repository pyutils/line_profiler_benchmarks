"""Generate separate size-axis plots; never pool distinct workload sizes."""
from collections import defaultdict
import html
import math


def write_scaling(report, output, md):
    groups = defaultdict(list)
    for r in report['cases']:
        if r.get('status') == 'ok' and r.get('family') == 'scaling' and r.get('operation') and r.get('parameter') is not None:
            if r['case'] not in report.get('inconsistent_cases', []):
                groups[r['operation']].append(r)
    files = []
    if not groups:
        return files
    md.extend(['## Scaling curves', '', 'Each series is one revision, Python version and instrumentation policy. '
               'Fixed-size case definitions; gaps indicate unmeasured points. Ratio is median paired profiled/control time.', ''])
    esc = lambda v: html.escape(str(v), quote=True)
    colors = ('#1463a3','#c14819','#21805e','#8457a5','#a37c0b','#147d90','#b54173','#454545')
    for op, rows in sorted(groups.items()):
        if op not in ('registered', 'active', 'dense', 'sparse', 'selective'):
            continue
        sizes = (0,1,10,50,100) if op == 'selective' else (10,100,1000,10000)
        series = defaultdict(dict)
        for r in rows:
            key = (r['target_index'], r['python_index'], r['requested_backend'], r['wrap'], r['tsc'])
            if r['parameter'] in sizes:
                series[key][r['parameter']] = r['ratio']
        # Keep one plot per Python/policy, readable even for large histories.
        panels = defaultdict(list)
        for key, points in sorted(series.items()):
            panels[key[1:]].append((key[0], points))
        for index, (panel, curves) in enumerate(sorted(panels.items()), 1):
            pi, backend, wrap, tsc = panel
            title = f'{op} scaling / Python {report["pythons"][pi]["python"]} / {backend}/{wrap}/{tsc}'
            width, height = 840, 370 + 20 * math.ceil(len(curves)/3)
            l, r, top, bottom = 75, 785, 57, 290
            ymax = max([1., *[v for _, points in curves for v in points.values()]]) * 1.1
            x = lambda i: l+(r-l)*i/(len(sizes)-1)
            y = lambda v: bottom-(bottom-top)*v/ymax
            parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img">',
                     f'<title>{esc(title)}</title><rect width="100%" height="100%" fill="white"/><g font-family="sans-serif" fill="#1d2939">',
                     f'<text x="{l}" y="28" font-size="18">{esc(title)}</text>']
            for i in range(5):
                v = ymax*i/4; pos = y(v)
                parts.extend([f'<path d="M{l} {pos:.2f}H{r}" stroke="#ddd"/>',f'<text x="{l-8}" y="{pos+4:.2f}" text-anchor="end" font-size="12">{v:.2f}×</text>'])
            for i, size in enumerate(sizes):
                parts.append(f'<text x="{x(i):.2f}" y="310" font-size="12" text-anchor="middle">{size}{"%" if op=="selective" else ""}</text>')
            for j, (ti, points) in enumerate(curves):
                color = colors[j%len(colors)]; previous = None
                for i,size in enumerate(sizes):
                    if size not in points:
                        previous=None; continue
                    px,py=x(i),y(points[size])
                    if previous:
                        parts.append(f'<path d="M{previous[0]:.2f} {previous[1]:.2f}L{px:.2f} {py:.2f}" fill="none" stroke="{color}" stroke-width="2"/>')
                    parts.append(f'<circle cx="{px:.2f}" cy="{py:.2f}" r="4" fill="{color}"><title>{size}: {points[size]:.3f}×</title></circle>')
                    previous=px,py
                name=report['targets'][ti]['ref'][:18]
                lx,ly=l+(j%3)*240,342+(j//3)*20
                parts.append(f'<path d="M{lx} {ly-4}h18" stroke="{color}" stroke-width="3"/><text x="{lx+24}" y="{ly}" font-size="12">{esc(name)}</text>')
            parts.append('</g></svg>')
            filename=f'scaling/{op}-{index}.svg'; path=output/filename
            path.parent.mkdir(parents=True, exist_ok=True); path.write_text('\n'.join(parts)+'\n', encoding='utf8')
            files.append(filename); md.append(f'[{title}]({filename})')
        md.append('')
    return files
