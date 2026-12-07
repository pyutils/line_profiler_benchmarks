"""Small adapter for profiler APIs that predate sys.monitoring support."""
from __future__ import annotations

import importlib.metadata
import importlib.util


def capabilities():
    import line_profiler
    from line_profiler import _line_profiler as ext

    # 4.x and earlier have only the legacy backend and no wrap_trace option.
    # Do not catch an ImportError from an existing module: a broken install
    # must be reported, not mistaken for an old version.
    if importlib.util.find_spec('line_profiler._diagnostics') is None:
        legacy = True
        wrap = False
    else:
        from line_profiler import _diagnostics as diag
        legacy = bool(getattr(ext, 'USE_LEGACY_TRACE', diag.USE_LEGACY_TRACE))
        wrap = hasattr(line_profiler.LineProfiler, 'wrap_trace')
    return {'version': importlib.metadata.version('line-profiler'),
            'backend': 'legacy' if legacy else 'monitoring',
            'wrap_supported': wrap}


def make_profiler(wrap):
    from line_profiler import LineProfiler
    if hasattr(LineProfiler, 'wrap_trace'):
        return LineProfiler(wrap_trace=wrap)
    if wrap:
        raise ValueError('installed line_profiler does not support wrap_trace')
    return LineProfiler()
