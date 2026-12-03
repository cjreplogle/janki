"""Anki's automatic (periodic) backup without its progress window.

Anki's backup timer runs the backup as a QueryOp with a progress window; when a backup is actually written
(~every 30 min, ~20 MB) the window flashes "Processing…" — often right as a deck's first card appears. The
automatic backup is the same call, made with QueryOp.with_progress turned into a no-op for its duration.
User-initiated backups (Help menu / Preferences) keep their progress window.
"""
from aqt import mw

from ..util.config import log


def install():
    try:
        orig = mw._create_backup_with_progress
    except AttributeError:
        return
    if getattr(orig, "_jk_quiet", False):
        return

    def quiet(user_initiated, *a, **k):
        if user_initiated:
            return orig(user_initiated, *a, **k)
        from aqt.operations import QueryOp
        wp = QueryOp.with_progress
        QueryOp.with_progress = lambda self, *a2, **k2: self
        try:
            return orig(user_initiated, *a, **k)
        finally:
            QueryOp.with_progress = wp
    quiet._jk_quiet = True
    mw._create_backup_with_progress = quiet
    log("quiet backup: on")
