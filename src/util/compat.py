"""Compatibility with other add-ons that redraw Anki's main screens.

Onigiri (AnkiWeb 1011095603) replaces the deck list, the deck overview and the top bar
with its own dashboard. While it's enabled Janki keeps Onigiri's look on those screens:
Janki's deck-list/overview/toolbar styling stands down, its buttons go into Onigiri's
sidebar instead of the top bar, and the glass can optionally show through Onigiri's
panels (Settings → Appearance → Window → "Glass behind Onigiri"). The reviewer, hotkeys,
controller, tray, lockdown, Practice and the Calendar keep working as usual.
"""
from aqt import mw

ONIGIRI_ID = "1011095603"


def _installed_enabled(addon_id: str) -> bool:
    # isEnabled() is vacuously True for an add-on that was never installed (no meta),
    # so confirm it's installed first (same trap as css._redesign_on).
    try:
        am = mw.addonManager
        return addon_id in am.allAddons() and bool(am.isEnabled(addon_id))
    except Exception:
        return False


_onigiri_cache = None


def onigiri_on() -> bool:
    """True while Onigiri is installed and enabled. Cached for the session: enabling or
    disabling an add-on only takes effect after a restart anyway."""
    global _onigiri_cache
    if _onigiri_cache is None:
        _onigiri_cache = _installed_enabled(ONIGIRI_ID)
    return _onigiri_cache


def onigiri_own_page(context) -> bool:
    """True for a webview belonging to Onigiri itself (its settings window, dialogs,
    games…): Janki leaves those pages completely alone."""
    if not onigiri_on() or context is None:
        return False
    try:
        return type(context).__module__.split(".")[0] == ONIGIRI_ID
    except Exception:
        return False


def is_onigiri_content(web_content) -> bool:
    """A page whose scripts/styles come from Onigiri's web folder."""
    mark = "/_addons/%s/" % ONIGIRI_ID
    try:
        return any(ONIGIRI_ID in x for x in list(web_content.css) + list(web_content.js)) \
            or mark in (web_content.head or "") or mark in (web_content.body or "")
    except Exception:
        return False


def onigiri_theme() -> str:
    """Onigiri's home-screen theme: "kome" (Things), "shima", or "onigiri" (default)."""
    if not onigiri_on():
        return ""
    try:
        from importlib import import_module
        oni = import_module(ONIGIRI_ID)
        conf = import_module(ONIGIRI_ID + ".core.config").get_config_readonly()
        if oni._things_theme_selected(conf):
            return "kome"
        if oni._shima_theme_selected(conf):
            return "shima"
    except Exception:
        pass
    return "onigiri"


def janki_view() -> bool:
    """True while Janki's Calendar or Practice view owns the deck-list screen."""
    try:
        from ..features import calendar_view, practice
        return bool(calendar_view._view or practice._practice_view)
    except Exception:
        return False


def onigiri_screen(context) -> bool:
    """True for a webview context Onigiri draws (deck list, overview, top bar). The deck
    list doesn't count while Janki's Calendar/Practice is showing there: then Anki's own
    page is drawn (see integrations/onigiri.py) and Janki styles it as usual."""
    if not onigiri_on():
        return False
    try:
        from aqt.deckbrowser import DeckBrowser
        from aqt.overview import Overview
        from aqt.toolbar import TopToolbar
        if isinstance(context, DeckBrowser):
            # Kome draws Janki's views inside its own page (integrations/onigiri.py);
            # the default dashboard swaps to Anki's page for them.
            return True     # Janki's Calendar/Practice draw inside Onigiri's page

        return isinstance(context, (Overview, TopToolbar))
    except Exception:
        return False


GLASS_KEY = "janki_onigiri_glass"     # collection config: shared with Onigiri's settings


def onigiri_glass() -> bool:
    """"Glass behind Onigiri" on? Stored in the collection config so the toggle in
    Onigiri's own settings and the one in Janki's settings are the same switch; Janki's
    add-on config keeps a mirror for launch, before the collection is open."""
    try:
        if mw.col is not None:
            return bool(mw.col.get_config(GLASS_KEY, False))
    except Exception:
        pass
    try:
        from .config import _cfg
        return bool(_cfg().get("onigiri_glass", False))
    except Exception:
        return False


def set_onigiri_glass(on: bool) -> None:
    try:
        if mw.col is not None:
            mw.col.set_config(GLASS_KEY, bool(on))
    except Exception:
        pass
    try:
        from .config import _cfg_raw
        cfg = _cfg_raw()                    # stored settings only (no runtime overrides)
        cfg["onigiri_glass"] = bool(on)
        mw.addonManager.writeConfig(__name__, cfg)
    except Exception:
        pass


def onigiri_card_font():
    """(font-face CSS, font-family stack) for Onigiri's main "Text" font, so cards can
    match Onigiri's theming. Font files are loaded from Onigiri's own folder (nothing
    is copied into Janki). None when Onigiri isn't on or the font can't be resolved."""
    if not onigiri_on():
        return None
    try:
        import os
        from importlib import import_module
        cfg = import_module(ONIGIRI_ID + ".core.config")
        fonts = import_module(ONIGIRI_ID + ".ui_kit.fonts")
        oni_root = os.path.join(mw.addonManager.addonsFolder(), ONIGIRI_ID)
        key = cfg.get_collection_config("onigiri_font_main", "system") or "system"
        info = fonts.get_all_fonts(oni_root).get(key) or {}
        faces = fonts.poppins_font_face_css(ONIGIRI_ID)       # Onigiri's default face
        family = info.get("family") or "Poppins"
        if key == "system":
            stack = family if "," in family else "'%s', -apple-system, sans-serif" % family
        else:
            stack = ("'%s', -apple-system, BlinkMacSystemFont, \"Segoe UI\", Roboto, "
                     "Helvetica, Arial, sans-serif" % family)
        if info.get("file"):
            sub = "user_files/fonts" if info.get("user") else "system_files/fonts/system_fonts"
            faces += ("@font-face{font-family:'%s';src:url('/_addons/%s/%s/%s');"
                      "font-display:swap;}" % (family, ONIGIRI_ID, sub, info["file"]))
        return faces, stack
    except Exception:
        return None


# ---------------------------------------------------------------------------
# ReColor (AnkiWeb 688199788, AnKing): recolours Anki by setting its colour variables
# (--canvas, --fg, --state-new…) on every page's <body> and Qt's palette. Janki's look
# strips page backgrounds (glass) and sets some colours of its own after ReColor's
# styles, so ReColor seemed to do nothing. While it's installed, its colours win.
# ---------------------------------------------------------------------------
RECOLOR_ID = "688199788"
_recolor_cache = None


def recolor_on() -> bool:
    """True while ReColor is installed and enabled (AnkiWeb id, or a copy installed
    from GitHub whose manifest/package is "ReColor"). Cached for the session."""
    global _recolor_cache
    if _recolor_cache is None:
        on = _installed_enabled(RECOLOR_ID)
        if not on:
            try:
                am = mw.addonManager
                for d in am.allAddons():
                    meta = am.addonMeta(d) or {}
                    if am.isEnabled(d) and ("recolor" in (d.lower(), str(meta.get("name", "")).lower())):
                        on = True
                        break
            except Exception:
                pass
        _recolor_cache = on
    return _recolor_cache


def recolor_css() -> str:
    """ReColor's own colour variables, re-stated AFTER Janki's styles (and !important,
    so Janki's transparent backgrounds / fixed colours can't hide them), plus the page
    background ReColor's canvas colour sets. "" if ReColor isn't on or can't be read."""
    if not recolor_on():
        return ""
    try:
        import sys
        mod = next((m for n, m in list(sys.modules.items())
                    if n.endswith(".colors") and hasattr(m, "get_theme_css") and hasattr(m, "recolor_python")), None)
        if mod is None:
            return ""
        light, dark, _extra = mod.get_theme_css()
        imp = lambda css: "\n".join(l.rstrip().rstrip(";") + " !important;" for l in css.splitlines() if ":" in l)
        return ("<style id='jk-recolor'>"
                "html:root body { %s }\nhtml:root body.night_mode, html:root body.nightMode { %s }\n"
                "html:root, html:root body { background: var(--canvas) !important; background-color: var(--canvas) !important; }"
                "</style>" % (imp(light), imp(dark)))
    except Exception:
        return ""


def recolor_window() -> None:
    """ReColor on: paint the main window itself (the title-bar strip above the pages,
    which glass leaves see-through) in ReColor's background colour."""
    if not recolor_on():
        return
    try:
        import sys
        from aqt.qt import QColor, QPalette
        mod = next((m for n, m in list(sys.modules.items())
                    if n.endswith(".colors") and hasattr(m, "get_window_bg_color")), None)
        col = mod.get_window_bg_color() if mod else None
        if col is None or not QColor(col).isValid():
            return
        for w in (mw, mw.centralWidget()):
            if w is None:
                continue
            pal = w.palette()
            pal.setColor(QPalette.ColorRole.Window, col)
            w.setPalette(pal)
            w.setAutoFillBackground(True)
        try:   # the native glass layers (title-bar strip): solid ReColor colour
            from ..user import glass as _g
            from ..util.config import _cfg
            _g._apply_desat(float(_cfg().get("neutralize", 0.35)))
            _g._apply_window_tint()
        except Exception:
            pass
        rule = "QMainWindow { background-color: %s; }" % QColor(col).name()
        cur = mw.styleSheet() or ""
        if rule not in cur:
            mw.setStyleSheet(cur + "\n" + rule)
    except Exception:
        pass


def install_recolor_window() -> None:
    if not recolor_on():
        return
    from aqt import gui_hooks
    from aqt.qt import QTimer
    def go():
        for ms in (0, 500, 2000, 6000):   # glass re-applies its see-through setup at launch
            QTimer.singleShot(ms, recolor_window)
    gui_hooks.profile_did_open.append(go)
    gui_hooks.theme_did_change.append(go)


def recolor_rgb():
    """ReColor's window background as (r, g, b) 0–255, or None."""
    if not recolor_on():
        return None
    try:
        import sys
        mod = next((m for n, m in list(sys.modules.items())
                    if n.endswith(".colors") and hasattr(m, "get_window_bg_color")), None)
        c = mod.get_window_bg_color() if mod else None
        return (c.red(), c.green(), c.blue()) if c is not None and c.isValid() else None
    except Exception:
        return None
