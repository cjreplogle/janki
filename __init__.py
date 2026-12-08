"""
Janki (deep / launcher edition)
====================================

True native transparency, only active when Anki is started via the
`AnkiGlass.command` wrapper (which sets QTWEBENGINE_CHROMIUM_FLAGS=--disable-gpu
so QtWebEngine composites through Qt's raster path instead of an opaque Metal
surface, and sets ANKI_GLASS=1). Launched normally from the app icon, this
add-on does nothing — that's the built-in undo.

Stack (back to front):
  1. NSWindow  -> non-opaque, clear background (ctypes/ObjC).
  2. NSVisualEffectView (blendingMode=behindWindow, state=active) inserted as the
     window's contentView, with Anki's original Qt view reparented on top of it.
     This is the OS's own live frosted-glass-of-the-desktop effect — GPU-cheap,
     no capture, no permission.
  3. QtWebEngine webviews -> transparent page background (works because software
     compositing honors it), html/body backgrounds stripped via CSS.
  4. Panels -> translucent tint + backdrop-filter, so they read as frosted glass
     over the native vibrancy behind them.

Everything native is wrapped so a failure can never crash Anki.
"""

from .src.util import boot_timing as _bt   # startup timing log (first, to time imports)
_bt.mark("janki import start")

import os
import sys
from ctypes import c_void_p, c_bool

try:
    from aqt import mw, gui_hooks
    from aqt.webview import AnkiWebView, WebContent
    from aqt.qt import (
        QAction, QCheckBox, QColor, QColorDialog, QDialog, QEvent, QHBoxLayout,
        QLabel, QMenu, QObject, QPushButton, QSlider, QSpinBox, Qt, QTimer,
        QVBoxLayout, QSystemTrayIcon,
    )
    from aqt.deckbrowser import DeckBrowser, DeckBrowserBottomBar
    from aqt.overview import Overview, OverviewBottomBar
    from aqt.reviewer import Reviewer, ReviewerBottomBar
    from aqt.toolbar import TopToolbar
except Exception as _e:
    log(f"import error: {_e}")
    raise

_bt.mark("imported aqt")
from .src.util.bridge import _bridge
from .src.util.config import log, ACTIVE, GLASS, _cfg, _cfg_raw
from .src.util import state
_bt.mark("imported util")
from .src.features import card_timer, focus, lockdown, pomodoro, intersperse, reword
try:
    from .src.features import coach as _coach   # registers the tour-deck leftover sweep
except Exception:
    pass
_bt.mark("imported features")
from .src.user import css, glass, hud
_bt.mark("imported css/glass/hud")
from .src.system import settings_dialog, tray
_bt.mark("imported settings/tray")
from .src.util import diagnostics, keytap
from .src.integrations import gamepad
from .src.integrations import amboss, mobilecards
from .src.system import stock_selfheal, updater

# macOS glass: patch now, while Anki's window and collection don't exist yet, so a fresh
# patch is picked up by re-running Anki in place — installing needs only the one restart
# Anki itself asks for. (_startup calls it again as the usual self-heal fallback.)
if sys.platform == "darwin" and not os.environ.get("ANKI_GLASS"):
    try:
        stock_selfheal.maybe_self_heal(early=True)
    except Exception as _early_sh_exc:
        log("early self-heal: %s" % _early_sh_exc)
_bt.mark("imported integrations/updater")

# Catch Anki's own progress window + hover tooltips from the very start — the launch
# sync's "Syncing…" window appears before main_window_did_init (_startup) runs.
try:
    glass.install_anki_dialog_glass()
    glass.install_glass_tooltips()
    from .src.util import compat as _rc_compat
    _rc_compat.install_recolor_window()   # ReColor: the window's own strip in its colour
    glass.expand_main_titlebar()           # top bar level with the traffic lights
except Exception as _gl_exc:
    log("early glass hooks: %s" % _gl_exc)

# The automatic sync when the profile opens runs without Anki's progress window.
try:
    from .src.system import bg_sync as _bg_sync
    _bg_sync.install()
except Exception as _bgs_exc:
    log("background sync: %s" % _bgs_exc)

# Calendar / lecture files and settings ride along with AnkiWeb sync (data_sync.py).
try:
    from .src.system import data_sync as _data_sync
    _data_sync.install()
except Exception as _ds_exc:
    log("data sync: %s" % _ds_exc)

# .jank / .qb / .rp opened from Finder (Open With → Anki) go to Janki's importers.
try:
    from .src.features import file_open as _file_open
    _file_open.install()
except Exception as _fo_exc:
    log("file open: %s" % _fo_exc)

# Statistics opens inside the main window (glassed) instead of its own window.
try:
    from .src.features import stats_embed as _stats_embed
    _stats_embed.install()
except Exception as _se_exc:
    log("stats embed: %s" % _se_exc)


# ---------------------------------------------------------------------------
# Startup
# ---------------------------------------------------------------------------

def _patch_tooltip():
    # The glass tooltip strips its shadow/background via the native Cocoa bridge;
    # on Windows the pill gets a DWM backdrop; elsewhere keep Anki's stock tooltip.
    if sys.platform != "darwin" and not sys.platform.startswith("win"):
        return
    import aqt.utils as _aqtu

    def _glass_tooltip(msg="", period=3000, parent=None, x_offset=0, y_offset=100, **_kw):
        # Same parameter names as aqt.utils.tooltip (Anki calls it with keywords, e.g.
        # tooltip(msg=..., parent=...)); unknown extras are ignored. Any failure falls
        # back to Anki's own tooltip so a toast can never raise into Anki.
        try:
            return _glass_tooltip_impl(msg, period, parent, y_offset, x_offset)
        except Exception:
            try:
                return _aqtu._janki_orig_tooltip(msg, period=period, parent=parent,
                                                 x_offset=x_offset, y_offset=y_offset)
            except Exception:
                return None

    def _glass_tooltip_impl(msg_text, period=3000, parent=None, y_offset=100, x_offset=0):
        from PyQt6.QtWidgets import QLabel, QWidget, QVBoxLayout
        from PyQt6.QtGui import QFont

        par = parent or (mw.app.activeWindow() if mw and mw.app else None) or mw

        # QWidget avoids the QDialog system-chrome border.
        win = QWidget(par,
                      Qt.WindowType.FramelessWindowHint |
                      Qt.WindowType.WindowStaysOnTopHint |
                      Qt.WindowType.Tool)
        win.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        win.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        win.setStyleSheet("background: transparent;")

        # Rounded glass pill behind the text (smooth, anti-aliased) — same look as
        # the hover tooltips and tray menu.
        class _Pill(QObject):
            def eventFilter(self, obj, ev):
                if ev.type() == QEvent.Type.Paint:
                    glass.paint_glass_pill(obj, 10.0)
                return False
        win._jk_pill = _Pill(win)
        win.installEventFilter(win._jk_pill)

        label = QLabel(msg_text, win)
        label.setWordWrap(True)
        # Match Anki's UI font (SF Pro / system font, same weight as the glass HUD)
        label.setFont(QFont(".AppleSystemUIFont", 13))
        label.setStyleSheet(
            "QLabel { color: rgba(255,255,255,0.92); background: transparent; "
            "padding: 7px 12px; }"
        )

        # A word-wrapped QLabel picks a narrow width and wraps early. Size it to the
        # text's natural one-line width (plus padding), capped at 560px — so most
        # messages fit on one line and only long ones wrap.
        try:
            import re as _re
            _plain = _re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", str(msg_text))
            _plain = _re.sub(r"<[^>]+>", "", _plain).replace("&nbsp;", " ")
            _fm = label.fontMetrics()
            _one_line = max((_fm.horizontalAdvance(ln) for ln in _plain.splitlines() or [""]),
                            default=0)
            label.setFixedWidth(min(_one_line + 24 + 6, 560))
        except Exception:
            label.setMinimumWidth(360)

        lay = QVBoxLayout(win)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(label)
        win.adjustSize()

        if par and hasattr(par, 'geometry'):
            geo = par.geometry()
            if (x_offset, y_offset) == (0, 100):
                # Anki's default lifts toasts 100px for its bottom bar; Janki's sits
                # flush, so put them in the window's real bottom-left corner
                win.move(geo.x() + 12, geo.y() + geo.height() - win.height() - 12)
            else:
                win.move(geo.x() + x_offset + 18,
                         geo.y() + geo.height() - win.height() - y_offset)

        # Fade in / out (it used to pop in and vanish)
        win.setWindowOpacity(0.0)
        win.show()
        try:
            glass._fade_window(win, 0.0, 1.0, 180)
        except Exception:
            win.setWindowOpacity(1.0)

        # Strip the macOS window shadow and force full transparency natively.
        def _native_clear():
            try:
                _msg, _cls = _bridge()
                ns_win = _msg(c_void_p, c_void_p(int(win.winId())), b"window")
                if ns_win:
                    _msg(c_void_p, ns_win, b"setOpaque:", (c_bool,), (False,))
                    _msg(c_void_p, ns_win, b"setHasShadow:", (c_bool,), (False,))
                    clear = _msg(c_void_p, _cls("NSColor"), b"clearColor")
                    _msg(c_void_p, ns_win, b"setBackgroundColor:",
                         (c_void_p,), (clear,))
            except Exception:
                pass
            if GLASS:
                glass.frost_popup_window(win, corner=10)   # rounded blur behind the pill
        QTimer.singleShot(0, _native_clear)

        def _alive():
            try:
                from aqt.qt import sip
                return not sip.isdeleted(win)
            except Exception:
                return True

        def _gone():
            if _alive():
                win.hide()
                win.deleteLater()

        def _fade_out():
            # The tooltip can already be gone (a newer one replaced it, or its parent
            # window closed) by the time this timer fires.
            if not _alive():
                return
            try:
                glass._fade_window(win, win.windowOpacity(), 0.0, 220, then=_gone)
            except Exception:
                try:
                    _gone()
                except RuntimeError:
                    pass
        QTimer.singleShot(max(0, period - 220), _fade_out)

    _orig = getattr(_aqtu, "_janki_orig_tooltip", None) or _aqtu.tooltip
    _aqtu._janki_orig_tooltip = _orig
    _aqtu.tooltip = _glass_tooltip

    # Modules that did `from aqt.utils import tooltip` (sync, browser, …) hold their own
    # reference to the ORIGINAL function, so patching aqt.utils alone missed e.g. the
    # "Collection sync complete." toast. Re-point every such reference — now and again
    # shortly after, for modules Anki imports lazily.
    def _repoint():
        for _name, _mod in list(sys.modules.items()):
            try:
                if _mod is None or _mod is _aqtu:
                    continue
                if getattr(_mod, "tooltip", None) is _orig:
                    setattr(_mod, "tooltip", _glass_tooltip)
            except Exception:
                pass
    _repoint()
    for _d in (2000, 8000, 30000):
        QTimer.singleShot(_d, _repoint)


def _warn_reduce_transparency():
    """macOS 'Reduce transparency' (Accessibility → Display) draws every see-through
    window solid, so the glass can't show however it's set up. Say so once per launch
    with it on, rather than looking broken."""
    try:
        from ctypes import c_bool, c_void_p
        msg, cls = _bridge()
        ws = msg(c_void_p, cls(b"NSWorkspace"), b"sharedWorkspace")
        if ws and msg(c_bool, ws, b"accessibilityDisplayShouldReduceTransparency"):
            from aqt.utils import tooltip
            tooltip("Janki: macOS “Reduce transparency” is on, so the glass shows as "
                    "solid. Turn it off in System Settings → Accessibility → Display.",
                    period=8000)
    except Exception as exc:
        log("reduce transparency check: %s" % exc)


def _warn_if_light_mode():
    """Janki's glass tint + text-contrast rescues assume a DARK background; in
    Light appearance mode some card/UI text renders poorly (near-invisible or
    washed out). Nudge the user to switch to Dark. One tooltip, silenceable via
    config "light_mode_warning". Also fires on live theme changes to Light."""
    try:
        if not _cfg().get("light_mode_warning", True):
            return
        from aqt.theme import theme_manager
        if getattr(theme_manager, "night_mode", True):
            return  # dark mode → glass looks correct
        from aqt.utils import tooltip
        tooltip(
            "Janki: Anki is in Light mode. The glass theme is built for Dark "
            "mode — some text may be hard to read. Switch appearance to Dark "
            "(Preferences ▸ Appearance) for correct contrast.",
            period=7000,
        )
    except Exception as exc:
        log("light-mode warn: %s" % exc)


def _force_dark_mode():
    """Janki's glass is built for Dark mode (light pages over the dark tint look
    wrong), so switch Anki's Theme to Dark at startup — the same setting as
    Preferences ▸ Appearance ▸ Theme. Picking Light later in a session isn't fought
    (the light-mode tooltip still explains why); it's re-applied next launch. Opt out
    with config "force_dark_mode": false."""
    try:
        if not _cfg().get("force_dark_mode", True):
            return
        from aqt.theme import theme_manager, Theme
        if getattr(theme_manager, "night_mode", True):
            return
        mw.set_theme(Theme.DARK)
        glass.on_theme_changed()          # keep the toolbar strip glass (no black bar)
        if state.first_run():
            return                        # first launch: switch silently, no extra note
        from aqt.utils import tooltip
        QTimer.singleShot(1200, lambda: tooltip(
            "Janki switched Anki to Dark mode — its glass theme is built for it.",
            period=4000))
    except Exception as exc:
        log("force dark mode: %s" % exc)


def _mark_onboarded():
    try:
        c = _cfg_raw()
        if not c.get("onboarded", False):
            c["onboarded"] = True
            mw.addonManager.writeConfig(__name__, c)
    except Exception:
        pass


def _warm_review_labels():
    """Anki builds its review shortcut labels (tr.actions_shortcut_key) when a review
    starts; the first lookup costs ~0.35 s. Do it once while idle."""
    try:
        from aqt.utils import tr
        tr.actions_shortcut_key(val="1")
    except Exception:
        pass


def _startup():
    _bt.mark("main window ready → _startup begins")
    _force_dark_mode()
    if state.first_run():
        # One guided "Welcome to Janki" setup instead of scattered prompts — after the
        # glass has loaded; if a glass restart is pending it waits for the next launch.
        def _welcome():
            try:
                if stock_selfheal.restart_pending:
                    return
                if state.claim_prompt("onboarding"):
                    from .src.features import onboarding
                    onboarding.show()
            except Exception as _ob_exc:
                log("onboarding: %s" % _ob_exc)
                _mark_onboarded()
        QTimer.singleShot(5500, _welcome)
    try:
        # Self-heal FIRST (runs even when the add-on is otherwise dormant): if an
        # Anki update reverted our stock .pyc glass patch, re-apply it + prompt a
        # restart. No-op on a source build, when already patched, or on an
        # unvalidated Anki version. See stock_selfheal.py. Wrapped so a self-heal
        # failure on a new Anki version can NEVER abort the rest of startup (which
        # would silently drop the tray/close-to-tray + every feature below).
        try:
            stock_selfheal.maybe_self_heal()
        except Exception as _sh_exc:
            log(f"self-heal: {_sh_exc}")

        _bt.mark("self-heal check")
        # Expose the bundled web assets (Lora font files) via Anki's media server
        # so the desktop webviews' @font-face can load them at
        # /_addons/janki/assets/fonts/… (see css.lora_face_css). Safe/no-op if the
        # API is missing.
        try:
            # (+ the sound files, so pages can play navigation sounds themselves — see
            # sfx.web_player)
            mw.addonManager.setWebExports(
                __name__, r"assets/(fonts/.*\.(ttf|otf)|sounds/.*\.wav)$")
        except Exception as _we_exc:
            log("web exports: %s" % _we_exc)

        # Native Qt menus (menu bar dropdowns, context menus) aren't webviews, so
        # the webview @font-face never reached them — on Windows/Linux they kept the
        # default UI font. Register the bundled Lora with Qt and apply the chosen UI
        # font to native menus so they match the rest of the chrome.
        try:
            css.apply_native_ui_font()
        except Exception as _nf_exc:
            log("native ui font: %s" % _nf_exc)

        _bt.mark("web exports + native UI font")
        settings = QAction("Janki: Settings…", mw)
        settings.triggered.connect(lambda: settings_dialog._open_settings())
        mw.form.menuTools.addAction(settings)
        if sys.platform == "win32":
            _uninst = QAction("Janki: Uninstall…", mw)
            _uninst.triggered.connect(lambda: uninstall_janki())
            mw.form.menuTools.addAction(_uninst)
        # Optional top-right gear → Settings (Appearance → Window). Deferred so the
        # toolbar webview has its final size.
        def _gear():
            try:
                from .src.features import settings_button
                settings_button.apply()
            except Exception as _gb_exc:
                log("settings button: %s" % _gb_exc)
        QTimer.singleShot(800, _gear)


        # Practice questions are bound to Tab+Q, handled by the global key tap
        # (src/util/keytap.py, keycode 12) so it rides the Tab modifier like the
        # other reviewer binds — each press asks the next related question for the
        # current card. Import + bank management live in Settings → Practice.
        # (Requires global keys / Accessibility permission to be enabled.)

        # Lockdown / kiosk focus mode (macOS) is a manual toggle reachable from the
        # menu-bar (tray) icon and Cmd+Ctrl+L — kept off the Tools menu so it isn't
        # a second "Janki:" entry next to Settings. Exit by holding Space.

        # Diagnostic helpers kept available programmatically, but off the menu.
        mw._glass_diagnose = diagnostics.glass_diagnose_live
        mw._amboss_diagnose = amboss._amboss_diagnose

        # TEMP: breadcrumb for the intermittent "lost focus" — logs window/app focus
        # changes + Focus-Mode toggles (with trigger) to ~/Library/Logs/janki-focus.log.
        try:
            diagnostics.install_focus_watch()
        except Exception as _fw:
            log("focus-watch install: %s" % _fw)

        _bt.mark("menu + focus watch")
        # Keep the Janki Practice note type's CSS/template current so styling fixes
        # reach already-converted decks on launch (no manual re-convert needed).
        # Deferred off the launch path (it can cost ~0.5s when the note type needs a
        # rewrite) — nothing needs the Practice template in the first seconds.
        def _deferred_practice_sync():
            try:
                from .src.integrations import qbank
                qbank.sync_practice_model_if_present()
            except Exception as _qb_exc:
                log("practice model sync: %s" % _qb_exc)
            try:
                qbank.clean_stored_tags()   # repair quote/bracket-damaged bank tags (no-op once clean)
            except Exception as _ct_exc:
                log("bank tag repair: %s" % _ct_exc)
            # Scanning every bank's questions is file reads only: off the main thread
            # (it froze the window ~0.3 s a few seconds after launch). Tagging, if
            # needed, still runs here.
            def _ct_done(fut):
                try:
                    if fut.result():               # first run / banks from an older Janki
                        qbank.assign_content_tags()
                except Exception as _cn_exc:
                    log("content tags: %s" % _cn_exc)
            try:
                mw.taskman.run_in_background(qbank.content_tags_missing, _ct_done,
                                             uses_collection=False)
            except Exception as _cn_exc:
                log("content tags: %s" % _cn_exc)
            # (The similar-card "borrow" index is built on first need during reviews —
            # qbank._ensure_borrow_index — not here: it held ~180 MB from launch.)
            try:
                mobilecards.refresh_if_stale()   # push card-script fixes to mobile themes
            except Exception as _mc_exc:
                log("mobile theme refresh: %s" % _mc_exc)
            try:
                qbank.install_bank_sync()   # deleting a bank's cards removes the bank
            except Exception as _bs_exc:
                log("bank sync install: %s" % _bs_exc)
        QTimer.singleShot(3000, _deferred_practice_sync)
        # after launch's background work (calendar matching, tray, sounds) settles,
        # give the freed memory back to macOS
        from .src.util import memory as _mem
        QTimer.singleShot(10000, lambda: _mem.relieve("launch"))

        _bt.mark("practice note type sync")
        # Intersperse practice questions into normal review sessions (wraps the
        # reviewer + registers its hooks; all behaviour gated behind the
        # intersperse_enabled config). Reset per-session tracking on each open.
        try:
            intersperse.install()
            intersperse.reset_session()
        except Exception as _int_exc:
            log("intersperse install: %s" % _int_exc)

        # Undo (Ctrl+Z) steps back through the Tab+R reword cycle; installed AFTER
        # intersperse so it wraps outermost and chains to the real undo.
        try:
            reword.install_undo_hook()
        except Exception as _rw_undo_exc:
            log("reword undo hook: %s" % _rw_undo_exc)

        # Bottom-left "Original/Reworded" toggle button posts a pycmd we handle here.
        try:
            gui_hooks.webview_did_receive_js_message.append(intersperse.on_js_message)
        except Exception as _pq_js_exc:
            log("practice button js hook: %s" % _pq_js_exc)
        try:
            gui_hooks.webview_did_receive_js_message.append(reword.on_js_message)
        except Exception as _rw_js_exc:
            log("reword js hook: %s" % _rw_js_exc)

        # Keep bank names in sync when a Practice deck is renamed in the main window.
        # Only reconcile on deck-affecting operations (not every card answer).
        try:
            if hasattr(gui_hooks, "operation_did_execute") and not getattr(
                    mw, "_janki_bank_reconcile_hooked", False):
                from .src.integrations import qbank as _qb_rec

                def _janki_reconcile_banks(changes, handler):
                    try:
                        if getattr(changes, "deck", False):
                            from .src.integrations.qbank import _defer_from_review
                            if _defer_from_review(_qb_rec.reconcile_names):
                                return    # answering a card: don't stall the next one
                            # (opening / closing subdecks is a deck change too: run it a
                            # moment later, once, not on the click)
                            _qb_rec._later(_qb_rec._reconcile_later_cb)
                    except Exception:
                        pass

                gui_hooks.operation_did_execute.append(_janki_reconcile_banks)
                mw._janki_bank_reconcile_hooked = True
        except Exception as _rec_exc:
            log("bank reconcile hook: %s" % _rec_exc)

        _bt.mark("intersperse + reword hooks + bank reconcile")
        # In-app updater: throttled once-a-day background check on launch (Janki
        # isn't on AnkiWeb, so this replaces manual GitHub reinstalls). The manual
        # "Check for updates now" trigger lives in Janki: Settings… → General.
        try:
            updater.maybe_auto_check()
        except Exception as _up_exc:
            log("updater: %s" % _up_exc)

        _bt.mark("updater check")
        # Tools ▸ "Janki: Mobile cards" — stamp OLED + animation + font into every
        # note type so it syncs to AnkiMobile (which can't run add-ons). EXPERIMENTAL
        # and off by default: it rewrites every note type's templates, so it only
        # appears once you deliberately set config "mobile_cards": true.
        try:
            if _cfg().get("mobile_cards", False):
                mobilecards.install_menu()
        except Exception as _mc_exc:
            log("mobilecards menu: %s" % _mc_exc)

        # Card zoom: Cmd+Plus / Cmd+Minus (Qt maps Ctrl→Cmd on macOS). Bind both
        # Cmd+= and Cmd+Shift+= for zoom-in (the '+' key needs Shift on most layouts)
        # and Cmd+- for zoom-out. ApplicationShortcut so it fires while the reviewer
        # webview has focus.
        from aqt.qt import QShortcut, QKeySequence
        _zscs = []
        for _seq, _d in (("Ctrl+=", 0.05), ("Ctrl++", 0.05), ("Ctrl+-", -0.05)):
            _sc = QShortcut(QKeySequence(_seq), mw)
            _sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
            _sc.activated.connect(lambda d=_d: focus._change_card_zoom(d))
            _zscs.append(_sc)
        mw._janki_zoom_scs = _zscs   # keep refs alive

        # Open Janki Settings: ⌘⌥S (Mac) / Ctrl+Alt+S (Windows); rebindable in Hotkeys.
        _set_sc = QShortcut(QKeySequence("Ctrl+Alt+S"), mw)
        _set_sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
        _set_sc.activated.connect(lambda: settings_dialog._open_settings())
        mw._janki_settings_sc = _set_sc
        # ⌘S / Ctrl+S also opens Janki Settings (main window only; Anki has no ⌘S there).
        _set_sc2 = QShortcut(QKeySequence("Ctrl+S"), mw)
        _set_sc2.setContext(Qt.ShortcutContext.WindowShortcut)
        _set_sc2.activated.connect(lambda: settings_dialog._open_settings())
        mw._janki_settings_sc2 = _set_sc2
        # ⌘O / Ctrl+O: study the last deck straight away (same as Tab+O).
        _open_sc = QShortcut(QKeySequence("Ctrl+O"), mw)
        _open_sc.setContext(Qt.ShortcutContext.WindowShortcut)
        _open_sc.activated.connect(lambda: focus._open_last_deck())
        mw._janki_open_last_sc = _open_sc
        # F: toggle Focus Mode (main window only, so typing F in other windows and
        # text fields is untouched). Create Filtered Deck moves to ⌘F in hotkeys.apply().
        _focus_sc = QShortcut(QKeySequence("F"), mw)
        _focus_sc.setContext(Qt.ShortcutContext.WindowShortcut)
        _focus_sc.activated.connect(lambda: focus._toggle_focus_mode())
        mw._janki_focus_sc = _focus_sc

        # ⌘B / Ctrl+B: back one step — Stats → close; review/overview → the deck list,
        # or the Practice view when studying a question bank; Practice view → Decks.
        _back_sc = QShortcut(QKeySequence("Ctrl+B"), mw)
        _back_sc.setContext(Qt.ShortcutContext.WindowShortcut)
        _back_sc.activated.connect(lambda: _go_back())
        mw._janki_back_sc = _back_sc
        # ⌘D / Ctrl+D: straight to the Decks list from anywhere in the main window
        # (Anki only uses ⌘D in the Add window / Browser).
        _decks_sc = QShortcut(QKeySequence("Ctrl+D"), mw)
        _decks_sc.setContext(Qt.ShortcutContext.WindowShortcut)
        _decks_sc.activated.connect(lambda: _go_decks())
        mw._janki_decks_sc = _decks_sc
        # ⌘G / Ctrl+G: open the Practice view.
        _prac_sc = QShortcut(QKeySequence("Ctrl+G"), mw)
        _prac_sc.setContext(Qt.ShortcutContext.WindowShortcut)
        _prac_sc.activated.connect(lambda: _go_practice())
        mw._janki_practice_sc = _prac_sc
        # ⌘L / Ctrl+L: the Load today's lectures wizard.
        _lec_sc = QShortcut(QKeySequence("Ctrl+L"), mw)
        _lec_sc.setContext(Qt.ShortcutContext.WindowShortcut)

        def _open_lectures():
            try:
                from .src.integrations import lectures as _lec
                _lec.run_today(interactive=True)
            except Exception as e:
                log("lectures shortcut: %s" % e)
        _lec_sc.activated.connect(_open_lectures)
        mw._janki_lectures_sc = _lec_sc

        # Lockdown toggle hotkey: Cmd+Ctrl+L (exit by holding Space). Also
        # create the manager now so its CGEventTap signal handlers are live —
        # the backtick+Delete chord can then engage lockdown before any manual
        # toggle (requires global keys / the key tap to be running).
        if sys.platform == "darwin" or sys.platform.startswith("win"):
            lockdown._get()
            _lock_sc = QShortcut(QKeySequence("Ctrl+Meta+L"), mw)
            _lock_sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
            _lock_sc.activated.connect(lambda: lockdown.toggle())
            mw._janki_lock_sc = _lock_sc   # keep ref alive

        # Apply the user's hotkey choices (Settings → Hotkeys) to the key tap tables
        # and the Qt shortcuts just created.
        try:
            from .src.util import hotkeys as _hotkeys
            _hotkeys.apply()
        except Exception as _hk_exc:
            log("hotkeys apply: %s" % _hk_exc)

        # Window size: restore whatever it was last closed at (saved on quit by
        # _save_size). On the FIRST launch (nothing saved yet) fall back to the
        # configured default (open_win_width/height, 600x400). Clamped to screen.
        def _restore_size():
            # Anki's own restoreGeometry brings the saved FULLSCREEN state back too —
            # open windowed instead (then apply the saved normal size below).
            try:
                # Anki's own restoreGeometry brings back FULLSCREEN *and* MAXIMIZED
                # (Windows' max button). Resizing a still-maximized window left it
                # half-maximized/confused — go normal first, re-maximize at the end.
                if mw.isFullScreen() or mw.isMaximized():
                    mw.showNormal()
            except Exception:
                pass
            try:
                c = _cfg()
                w = int(c.get("last_win_w", 0) or 0)
                h = int(c.get("last_win_h", 0) or 0)
                saved = (w > 0 and h > 0)
                scr = mw.screen() if hasattr(mw, "screen") else None
                avail = scr.availableGeometry() if scr else None
                resized_up = False
                # Closed in fullscreen: don't trust any saved/restored geometry —
                # coming back out of a restored fullscreen left the (frameless)
                # Windows window confused. Open at a sane default, centred.
                closed_fs = bool(c.get("last_win_fs")) and avail is not None
                if closed_fs:
                    w = int(avail.width() * 0.78)
                    h = int(avail.height() * 0.82)
                    resized_up = True
                elif sys.platform.startswith("win") and avail is not None:
                    # Windows' frameless glass chrome (caption buttons, toolbar pill)
                    # needs real room. Treat a saved size that's too small a FRACTION
                    # of the actual screen the same as "nothing saved" and re-default
                    # it — a size chosen on a smaller display (or a stale pre-2.1.6
                    # 600x400) shouldn't leave the chrome cramped forever just because
                    # it was saved once.
                    min_w, min_h = avail.width() * 0.55, avail.height() * 0.55
                    if not saved or w < min_w or h < min_h:
                        w = int(avail.width() * 0.78)
                        h = int(avail.height() * 0.82)
                        resized_up = True
                elif not saved:                             # first launch → default
                    w = int(c.get("open_win_width", 600) or 600)
                    h = int(c.get("open_win_height", 400) or 400)
                if avail is not None:
                    w = max(480, min(w, avail.width()))
                    h = max(300, min(h, avail.height()))
                mw.resize(w, h)
                # Restore the last position too (clamped so it can't land off-screen
                # if the display setup changed). Only when we have a saved geometry
                # AND we didn't just override the size — a position chosen for the
                # old, smaller window could leave most of a bigger one off-screen, so
                # that case centers instead (below).
                if saved and not resized_up and c.get("last_win_x") is not None \
                        and c.get("last_win_y") is not None:
                    x = int(c.get("last_win_x")); y = int(c.get("last_win_y"))
                    if avail is not None:
                        x = max(avail.x(), min(x, avail.x() + avail.width() - 120))
                        y = max(avail.y(), min(y, avail.y() + avail.height() - 80))
                    mw.move(x, y)
                elif resized_up and avail is not None:
                    mw.move(avail.x() + (avail.width() - w) // 2,
                             avail.y() + (avail.height() - h) // 2)
                # Re-apply fullscreen/maximized LAST, on top of the normal geometry
                # above (so exiting fullscreen returns to the saved windowed size).
                # Without this the window always reopened windowed even if it was
                # closed fullscreen/maximized.
                # Never reopen straight into fullscreen (it's easy to have quit from
                # fullscreen / lockdown); open windowed at the saved size instead.
                if c.get("last_win_max") and not c.get("last_win_fs"):
                    mw.showMaximized()
                if closed_fs:                       # forget it: next launch is normal
                    cur = mw.addonManager.getConfig(__name__) or {}
                    cur["last_win_fs"] = False
                    mw.addonManager.writeConfig(__name__, cur)
                if sys.platform.startswith("win"):
                    try:                            # caption buttons / chrome follow
                        from .src.platform.win import chrome as _wch
                        _wch.sync_fullscreen()
                        if _wch._lights is not None:
                            _wch._lights.place()
                    except Exception:
                        pass
            except Exception as _e:
                log("win geom restore: %s" % _e)
        QTimer.singleShot(300, _restore_size)

        def _unfullscreen_late():
            # macOS may finish entering the restored fullscreen after _restore_size.
            try:
                if mw.isFullScreen() and not getattr(mw, "_janki_user_fs", False):
                    mw.showNormal()
            except Exception:
                pass
        if sys.platform == "darwin":            # (a macOS restore quirk only)
            for _d in (1500, 3000):
                QTimer.singleShot(_d, _unfullscreen_late)

        def _save_size():
            # Remember the current window geometry + fullscreen/maximized state so
            # the next launch reopens exactly as left. Skipped while hidden (closed
            # to the tray) — the tray persists the true state before hiding, and a
            # hidden window reports neither fullscreen nor a useful size.
            try:
                if not mw.isVisible():
                    return
                fs = bool(mw.isFullScreen())
                mx = bool(mw.isMaximized())
                cur = mw.addonManager.getConfig(__name__) or {}
                cur["last_win_fs"] = fs
                cur["last_win_max"] = mx
                if not (fs or mx or mw.isMinimized()):     # keep last NORMAL geometry
                    cur["last_win_w"] = int(mw.width())
                    cur["last_win_h"] = int(mw.height())
                    p = mw.pos()
                    cur["last_win_x"] = int(p.x())
                    cur["last_win_y"] = int(p.y())
                mw.addonManager.writeConfig(__name__, cur)
            except Exception as _e:
                log("win geom save: %s" % _e)
        try:
            mw.app.aboutToQuit.connect(_save_size)
        except Exception:
            pass

        def _leave_fs_before_save():
            # Anki saves the main window's geometry (incl. FULLSCREEN) right after
            # profile_will_close, and restores it before Janki loads next launch —
            # the frameless Windows window came back confused from that. Record the
            # state, then drop to the normal window so Anki saves a normal geometry.
            try:
                from aqt.qt import Qt as _Qt
                st = mw.windowState()
                if mw.isVisible():
                    _save_size()                   # fs / max flags (+ keeps normal geom)
                elif st & (_Qt.WindowState.WindowFullScreen | _Qt.WindowState.WindowMaximized):
                    cur = mw.addonManager.getConfig(__name__) or {}   # quit from tray
                    cur["last_win_fs"] = bool(st & _Qt.WindowState.WindowFullScreen)
                    cur["last_win_max"] = bool(st & _Qt.WindowState.WindowMaximized)
                    mw.addonManager.writeConfig(__name__, cur)
                if st & _Qt.WindowState.WindowFullScreen:
                    mw._janki_user_fs = False
                    if mw.isVisible():
                        mw.showNormal()
                    else:                          # hidden: drop the state, don't show
                        mw.setWindowState(_Qt.WindowState.WindowNoState)
                    c = _cfg()
                    w, h = int(c.get("last_win_w", 0) or 0), int(c.get("last_win_h", 0) or 0)
                    if w > 0 and h > 0 and c.get("last_win_x") is not None:
                        mw.setGeometry(int(c["last_win_x"]), int(c["last_win_y"]), w, h)
            except Exception as _e:
                log("leave fs before save: %s" % _e)
        try:
            gui_hooks.profile_will_close.append(_leave_fs_before_save)
        except Exception:
            pass

        _bt.mark("shortcuts, lockdown, window geometry")
        try:
            if tray._tray_should_show():
                tray._apply_tray(True)
            tray.start_to_tray_if_wanted()   # "open to tray on login" → start hidden
            tray.install_ipc_watch()         # WorkMode hot corner → restore the window
        except Exception as _tray_exc:
            log("tray apply: %s" % _tray_exc)

        _bt.mark("tray")
        # Global Tab+Z/X/C/V/Space passthrough is always on (no longer a setting). The
        # key tap is macOS-only and needs Accessibility permission.
        keytap._apply_global_keys(True)
        _bt.mark("global keys")
        # Z/X/C/V as extra Again/Hard/Good/Easy keys in the reviewer (beside 1–4).
        try:
            from .src.features import zxcv
            zxcv.install()
            from .src.features import tag_export
            tag_export.install()
            # Practice "borrowed tags" index: build while idle after launch instead of
            # during the first reviews (it made the text scroll stutter there).
            from .src.integrations import qbank as _qb_pw
            QTimer.singleShot(3000, _qb_pw.prewarm_borrow_index)   # early: (usually) a quick load from disk
        except Exception as _zx_exc:
            log("zxcv: %s" % _zx_exc)
        # Windows: Decks <-> Calendar <-> Practice rewrite the page in place (no reload).
        # macOS: only the switch into Practice uses it (page_swap._swappable).
        try:
            from .src.platform.win import page_swap as _psw
            _psw.install()
        except Exception as _ps_exc:
            log("page swap: %s" % _ps_exc)
        if sys.platform.startswith("win"):
            # Anki on Windows doesn't write bytecode caches, so every launch compiled
            # all of Janki's source (~2.4 MB) before anything showed. Compile it once in
            # the background with Anki's own Python; later launches load the .pyc files
            # (only changed files are rebuilt, e.g. after an update).
            def _jk_compile():
                import threading

                def _run():
                    try:
                        import compileall
                        import os as _os
                        compileall.compile_dir(_os.path.dirname(_os.path.abspath(__file__)),
                                               quiet=1, rx=__import__("re").compile(
                                                   r"[\\/](user_files|tools|docs)[\\/]"))
                        _ok = "done"
                    except BaseException as _cc_exc:
                        _ok = "failed: %r" % (_cc_exc,)
                        log("bytecode compile: %s" % _cc_exc)
                    try:
                        from .src.util import perf_probe as _ppc
                        _ppc._w("bytecode compile %s (dont_write=%s prefix=%s)"
                                % (_ok, sys.dont_write_bytecode, sys.pycache_prefix))
                    except Exception:
                        pass
                threading.Thread(target=_run, name="janki-pyc", daemon=True).start()
            QTimer.singleShot(8000, _jk_compile)
            # Launch snapshot: at quit, save what the main window shows (deck list /
            # calendar) so next launch's instant stand-in window (pre-launch hook) can
            # show it until Anki's real window has drawn. Stays local in user_files.
            def _jk_dwm_applied():
                """The exact backdrop Janki applied to the main window (dwm.apply)."""
                try:
                    from .src.platform.win import dwm as _jdwm
                    rec = dict(_jdwm.applied.get(int(mw.winId())) or {})
                    # The live border colour / corners Windows draws for it now.
                    import ctypes as _ct
                    for _attr, _key in ((34, "border"), (33, "corner")):
                        _v = _ct.c_uint(0)
                        if _ct.windll.dwmapi.DwmGetWindowAttribute(
                                _ct.c_void_p(int(mw.winId())), _attr, _ct.byref(_v), 4) == 0:
                            rec[_key] = int(_v.value)
                    return rec
                except Exception:
                    return None

            def _jk_save_icon(uf):
                """Anki's icon for the stand-in's loading panel (premultiplied BGRA)."""
                try:
                    import os as _os
                    from aqt.qt import QImage, Qt as _Qt
                    n = int(round(64 * float(mw.devicePixelRatioF())))
                    im = mw.windowIcon().pixmap(n, n).toImage().scaled(
                        n, n, _Qt.AspectRatioMode.IgnoreAspectRatio,
                        _Qt.TransformationMode.SmoothTransformation).convertToFormat(
                        QImage.Format.Format_ARGB32_Premultiplied)
                    bits = im.constBits()
                    bits.setsize(im.sizeInBytes())
                    if im.bytesPerLine() != n * 4:
                        return 0
                    with open(_os.path.join(uf, "launch_icon.raw"), "wb") as _f:
                        _f.write(bytes(bits))
                    return n
                except Exception:
                    return 0

            def _jk_stall_ms():
                """When Anki started its browser engine this launch (ms after the process
                started): one long call that holds Python's lock, so the stand-in's star
                is timed to finish before it instead of freezing part-way."""
                try:
                    from .src.util import boot_timing as _bt3
                    marks = getattr(sys, "_janki_boot", None) or []
                    t = next(t for lbl, t in marks if lbl.startswith("AnkiQt.setupStyle"))
                    start = _bt3._wall_t0 - (_bt3._age_at_t0 or 0.0)
                    return int((t - start) * 1000)
                except Exception:
                    return None

            def _jk_launch_ms():
                """How long the last launch took to settle (paces the stand-in's bar)."""
                try:
                    from .src.util import boot_timing as _bt2
                    return int(_bt2.last_total_ms or 1900)
                except Exception:
                    return 1900

            def _jk_save_launch_snapshot():
                try:
                    import json as _json
                    import os as _os
                    if getattr(mw, "state", None) != "deckBrowser" or not mw.isVisible() \
                            or mw.isMinimized() or mw.isFullScreen() or mw.isMaximized():
                        return
                    uf = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "user_files")
                    # Render the window itself (a screen grab came back black where the
                    # see-through glass is), keeping its alpha: the stand-in window puts
                    # the same live blur behind it, so the see-through parts match.
                    from aqt.qt import QImage
                    shot = mw.grab()
                    if shot.isNull() or not mw.isActiveWindow():
                        return
                    img = shot.toImage().convertToFormat(
                        QImage.Format.Format_ARGB32_Premultiplied)
                    # Only the window's empty glass is kept (the most common pixel among
                    # samples away from the content): the stand-in shows that, and the
                    # real contents fade into it — no frozen picture of the deck list.
                    import collections as _co
                    W, H = img.width(), img.height()
                    pts = [(int(W * fx), int(H * fy)) for fx in (0.03, 0.25, 0.5, 0.75, 0.97)
                           for fy in (0.2, 0.5, 0.8, 0.96)]
                    bg = _co.Counter(img.pixel(x, y) for x, y in pts).most_common(1)[0][0]
                    # QImage.pixel() is straight alpha; Windows wants it premultiplied.
                    _a = (bg >> 24) & 255
                    bg = ((_a << 24) | (((bg >> 16) & 255) * _a // 255 << 16)
                          | (((bg >> 8) & 255) * _a // 255 << 8) | ((bg & 255) * _a // 255))
                    raw = _os.path.join(uf, "launch_snapshot.raw")
                    for _old in ("launch_snapshot.raw", "launch_snapshot.bmp"):
                        try:
                            _os.remove(_os.path.join(uf, _old))
                        except OSError:
                            pass
                    # Physical pixels (GetWindowRect): Qt's coordinates are scaled on a
                    # >100% monitor, which put the stand-in in the wrong place/size.
                    import ctypes as _ct
                    from ctypes import wintypes as _wt
                    _r = _wt.RECT()
                    _ct.windll.user32.GetWindowRect(_wt.HWND(int(mw.winId())), _ct.byref(_r))
                    with open(raw[:-4] + ".json", "w", encoding="utf-8") as _f:
                        _json.dump({"x": _r.left, "y": _r.top, "w": _r.right - _r.left,
                                    "h": _r.bottom - _r.top, "physical": True,
                                    "bg_argb": int(bg), "dwm": _jk_dwm_applied(),
                                    "scale": float(mw.devicePixelRatioF()),
                                    "icon": _jk_save_icon(uf), "launch_ms": _jk_launch_ms(),
                                    "trace_end_ms": _jk_stall_ms()}, _f)
                except Exception as _ss_exc:
                    log("launch snapshot: %s" % _ss_exc)
            def _jk_save_launch_geom(*_a):
                """Keep the stand-in's position = where Anki will reopen: refreshed when
                the window settles after a move/resize and at quit (the snapshot alone
                kept an old spot if the window moved after the deck list last drew)."""
                try:
                    import json as _json
                    import os as _os
                    import ctypes as _ct
                    from ctypes import wintypes as _wt
                    if not mw.isVisible() or mw.isMinimized():
                        return
                    p_ = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                                       "user_files", "launch_snapshot.json")
                    if not _os.path.isfile(p_):
                        return
                    with open(p_, encoding="utf-8") as _f:
                        d = _json.load(_f)
                    _r = _wt.RECT()
                    _ct.windll.user32.GetWindowRect(_wt.HWND(int(mw.winId())), _ct.byref(_r))
                    geo = {"x": _r.left, "y": _r.top, "w": _r.right - _r.left,
                           "h": _r.bottom - _r.top}
                    if all(d.get(k) == v for k, v in geo.items()):
                        return
                    d.update(geo)
                    with open(p_, "w", encoding="utf-8") as _f:
                        _json.dump(d, _f)
                except Exception as _sg_exc:
                    log("launch geom: %s" % _sg_exc)
            _jk_geom_timer = QTimer(mw)
            _jk_geom_timer.setSingleShot(True)
            _jk_geom_timer.setInterval(600)
            _jk_geom_timer.timeout.connect(_jk_save_launch_geom)

            class _JkGeomWatch(QObject):
                def eventFilter(self, obj, ev):
                    if ev.type() in (QEvent.Type.Move, QEvent.Type.Resize,
                                     QEvent.Type.WindowStateChange):
                        _jk_geom_timer.start()
                    return False
            mw._jk_geom_watch = _JkGeomWatch(mw)
            mw.installEventFilter(mw._jk_geom_watch)
            try:
                gui_hooks.profile_will_close.append(_jk_save_launch_geom)
            except Exception:
                pass
            # Taken a moment after the deck list / calendar draws (quit is too late:
            # the window is already leaving the page), so it's always current.
            _jk_snap_timer = QTimer(mw)
            _jk_snap_timer.setSingleShot(True)
            _jk_snap_timer.setInterval(2500)
            _jk_snap_timer.timeout.connect(_jk_save_launch_snapshot)
            try:
                gui_hooks.deck_browser_did_render.append(
                    lambda *_a: _jk_snap_timer.start())
            except Exception:
                pass
            # The pre-launch hook in every look (it used to be See-through only): the
            # instant stand-in window, deferred audio start-up and no menu-bar flash. Takes
            # effect next launch; skipped after a crash-guard failure.
            try:
                import os as _os2
                from .src.platform.win import preboot as _pbi
                _failed = _os2.path.join(_os2.path.dirname(_os2.path.abspath(__file__)),
                                         "user_files", "win_glass_failed")
                if not _os2.path.exists(_failed):
                    _pbi.install()
            except Exception as _pi_exc:
                log("launch hook install: %s" % _pi_exc)
            # Settings opens instantly: its window is built ahead of time while idle.
            try:
                settings_dialog.schedule_prebuild(2000)
            except Exception as _sp_exc:
                log("settings prebuild: %s" % _sp_exc)
                try:
                    from .src.util import perf_probe as _ppsp
                    _ppsp._w("settings: startup prebuild schedule failed %r" % (_sp_exc,))
                except Exception:
                    pass
        # Windows: register .jank / .qb / .rp with Anki once (per-user, no admin), so
        # double-clicking one in Explorer imports it — like Open With on the Mac.
        if sys.platform.startswith("win") and not _cfg().get("win_assoc_done", False):
            try:
                from .src.platform.win import shell as _wsh
                if _wsh.register_file_types():
                    _c = _cfg_raw(); _c["win_assoc_done"] = True
                    mw.addonManager.writeConfig(__name__, _c)
            except Exception as _fa_exc:
                log("file associations: %s" % _fa_exc)

        # macOS: double-clicking .jank / .qb / .rp opens Anki (once; only for types with
        # no default app, so a user's own choice stays).
        if sys.platform == "darwin" and not _cfg().get("mac_assoc_done", False):
            try:
                from .src.platform.mac import assoc as _massoc
                if _massoc.register_file_types():
                    _c = _cfg_raw(); _c["mac_assoc_done"] = True
                    mw.addonManager.writeConfig(__name__, _c)
            except Exception as _ma_exc:
                log("mac file associations: %s" % _ma_exc)

        # Gamepad poller DISABLED (GameController is focus-gated — can't read the
        # pad while Anki is backgrounded, so it only double-fires with Contanki).
        # _start_gamepad_poll()
        # Focus-INDEPENDENT controller via IOKit HID — the real path for driving
        # Anki from a controller in caption mode while another app is focused.
        # Opt-in (config hid_controller) + needs Input Monitoring permission.
        gamepad._start_hid_monitor()
        _bt.mark("gamepad HID monitor")

        # Pre-compile the reword helper + warm the on-device model in the background so the
        # first rephrase isn't slowed by the build + cold-start.
        try:
            reword.warm_up()
        except Exception:
            pass
        # the reword store + Anki's shortcut labels, ready before the first card
        QTimer.singleShot(5000, reword.preload_store)
        QTimer.singleShot(6000, _warm_review_labels)
        _bt.mark("reword warm-up")

        # Auto-hide the cursor after 10s idle while fullscreen.
        focus._start_cursor_hide()

        # Track frontmost-app focus so the key tap only reads a plain Space while
        # Anki is focused (Tab+Space overrides when unfocused).
        focus._track_app_focus()

        # Pre-warm the caption HUD (hidden) so its one-time non-activating-NSPanel
        # setup happens now, at launch while Anki is focused, instead of on the
        # first Tab+\ over a fullscreen app — where the setStyleMask frame-rebuild
        # stole that window's focus. Delayed slightly so it doesn't contend with
        # the startup webview reloads above.
        QTimer.singleShot(1500, hud._prewarm_coherence_hud)

        if _cfg().get("pomodoro", False):
            pomodoro._apply_pomodoro(True)

        _patch_tooltip()
        glass.install_glass_tooltips()     # hover tooltips get the rounded glass too

        # Warn once at launch (and on live theme changes) if Anki is in Light
        # appearance mode — the glass theme expects Dark. Delayed so it lands
        # after the window/tooltip machinery is ready.
        QTimer.singleShot(2500, _warn_if_light_mode)
        if hasattr(gui_hooks, "theme_did_change"):
            gui_hooks.theme_did_change.append(_warn_if_light_mode)
            gui_hooks.theme_did_change.append(glass.on_theme_changed)

        # Quit cleanly: tear down the floating coherence HUD / XP bar when the
        # main window closes, so closing Anki (red button) quits everything
        # instead of leaving those windows keeping the app alive.
        try:
            mw.app.aboutToQuit.connect(tray._teardown_glass_windows)
        except Exception:
            pass

        # Safety: never leave the Dock/menu bar hidden if Anki quits while locked.
        try:
            mw.app.aboutToQuit.connect(lockdown.unlock_if_locked)
        except Exception:
            pass

        _bt.mark("cursor/focus tracking, pomodoro, tooltip")
        # Keep coherence HUD in sync with reviewer state changes.
        # _remote_active gates the 8bitdo focus-bypass: on while a card is up.
        # Last question content hash we FADED underlines for — so a re-render of the
        # same card shows them instantly instead of re-fading (flicker).
        _QA_FADE_LAST = {"qh": None}
        # Inject the Focus-Mode trailing-trim INTO the card HTML (runs before first
        # paint) so trimming dead space doesn't visibly reflow the card after it shows.
        if hasattr(gui_hooks, 'card_will_show'):
            # Force the practice "Show original slide" button to the minimal reword-toggle look
            # LIVE (its JS/CSS lives in the note-type template, which can lag behind the add-on;
            # injecting here reaches every card render regardless). Harmless when no such button.
            _SLIDE_BTN_STYLE = (
                "<style>body .jp-slide-btn,button.jp-slide-btn{"
                "font-size:14.5px !important;"
                "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif !important;}"
                "</style>")

            # The reword control bar (#jk-rw-bar) arrives inside #qa, but Focus Mode moves
            # #qa with a CSS transform — and a position:fixed element inside a transformed
            # parent is pinned to THAT parent, so the bar rode up with the card and then
            # dropped to the bottom. Hoist it onto <body> (keeping #qa's zoom so its size is
            # unchanged) and drop any bar left over from the previous card — this runs for
            # every reviewer card, so cards without rephrasings clean up too.
            _RW_BAR_HOIST = (
                "<script>(function(){try{var qa=document.getElementById('qa');"
                "['jk-rw-bar','jk-pq-bar'].forEach(function(id){"
                "var bars=document.querySelectorAll('#'+id),fresh=null;"
                "for(var i=0;i<bars.length;i++){var b=bars[i];"
                "if(qa&&qa.contains(b))fresh=b;else b.remove();}"
                "if(fresh){var z=qa?(parseFloat(getComputedStyle(qa).zoom)||1):1;"
                "fresh.style.zoom=z;document.body.appendChild(fresh);}});"
                "}catch(e){}})();</script>")

            def _card_will_show(text, card, kind):
                try:
                    if isinstance(kind, str) and "review" in kind.lower():
                        # Reword is a DISPLAY-ONLY swap (same card data-space, no
                        # scheduler impact); no-op unless enabled + a variant exists.
                        text = reword.apply(text, card, kind)
                        try:
                            pq = intersperse.practice_button_html(card)
                        except Exception:
                            pq = ""
                        return (text + focus.FOCUS_TRIM_SCRIPT + _SLIDE_BTN_STYLE
                                + pq + _RW_BAR_HOIST)
                except Exception:
                    pass
                return text
            gui_hooks.card_will_show.append(_card_will_show)
        if hasattr(gui_hooks, 'reviewer_did_show_question'):
            def _on_show_question(_r):
                state._remote_active = True
                hud.caption_practice_gate()   # disable caption on practice cards
                hud._coherence_refresh()
                css._apply_text_contrast()    # rescue near-black text on dark/OLED bg
                css._sync_reviewer_fs()       # Edit/More only in fullscreen
                focus._apply_card_zoom()      # re-assert card zoom on the new card
                focus.reassert_chrome_hidden()  # Anki re-shows the toolbar per card
                focus._focus_position_card()  # centre the question (Focus Mode)
                amboss._start_amboss_size_watch()   # widen window while previews are up
                # Show term underlines (all modes). Fade them in on a genuinely new
                # question, but INSTANTLY when this is a re-render of the same card
                # (e.g. AMBOSS re-set the content to mark terms) so the underlined
                # words don't fade a second time (flicker). Dedup on the question's
                # content hash — a real new card differs; intervening cards reset it.
                _dup = False
                try:
                    _qh = hash(_r.card.question())
                    _dup = (_qh == _QA_FADE_LAST.get("qh"))
                    _QA_FADE_LAST["qh"] = _qh
                except Exception:
                    pass
                amboss._apply_amboss_underlines(front=not _dup)
                try:
                    from .src.integrations import qbank
                    qbank.apply_practice_prefs()   # click-to-flip + back show/hide defaults
                    qbank.sync_contanki_for_card() # suspend Contanki on remote practice cards
                    qbank.sync_practice_bottom()   # question side: restore native buttons
                    # a practice back holds #qa in place with a relative offset: drop it
                    # before every next question draws (wrapping _showQuestion once)
                    mw.reviewer.web.eval(
                        "(function(){function c(){var q=document.getElementById('qa');"
                        "if(q&&q.__jpHold){q.style.removeProperty('top');"
                        "q.style.removeProperty('position');q.__jpHold=0;}}"
                        "if(window._showQuestion&&!window._showQuestion.__jpc){"
                        "var o=window._showQuestion;window._showQuestion=function(){c();"
                        "return o.apply(this,arguments);};window._showQuestion.__jpc=1;}})()")
                    qbank.cleanup_slide_button_if_not_practice()  # drop stale slide btn
                    qbank.enforce_slide_btn_style()  # minimal reword-toggle look, live
                except Exception:
                    pass
                if pomodoro._pomo_instance:
                    pomodoro._pomo_instance.enter_review()
                try:
                    reword.prefetch_upcoming()   # background-generate rewords ahead of time
                except Exception:
                    pass
            gui_hooks.reviewer_did_show_question.append(_on_show_question)
        if hasattr(gui_hooks, 'reviewer_did_show_answer'):
            def _on_show_answer(_r):
                state._remote_active = True
                # The rest (~300ms: contrast scan, chrome, AMBOSS, practice buttons)
                # ran inside Anki's _showAnswer and held up the answer + the next key.
                # Defer one tick so the answer shows and Z/X/C/V are live first.
                QTimer.singleShot(0, _on_show_answer_late)

            def _on_show_answer_late():
                if getattr(getattr(mw, "reviewer", None), "state", None) != "answer":
                    return        # already rated past this answer
                try:
                    focus._apply_card_zoom()   # fit the back's photos (AnKing Extra…)
                except Exception:
                    pass
                hud.caption_practice_gate()   # keep caption off on the practice back
                hud._coherence_refresh()
                css._apply_text_contrast()    # rescue near-black text on dark/OLED bg
                css._sync_reviewer_fs()       # Edit/More only in fullscreen
                focus.reassert_chrome_hidden()  # Anki re-shows the toolbar per card
                focus._focus_position_card()  # anchor back to question top (Focus Mode)
                amboss._apply_amboss_underlines(front=False)  # back: no fade, instant
                try:
                    from .src.integrations import qbank
                    qbank.sync_contanki_for_card()  # keep Contanki suspended on the back
                    qbank.sync_practice_bottom()    # hide native ease buttons (binary grade)
                    qbank.cleanup_slide_button_if_not_practice()  # drop stale slide btn
                    qbank.enforce_slide_btn_style()  # minimal reword-toggle look, live
                except Exception:
                    pass
            gui_hooks.reviewer_did_show_answer.append(_on_show_answer)

        # Practice hub: a light-green "Practice" toolbar link (next to Sync) that opens
        # the question-bank deck list, and a filter that keeps those banks OUT of the
        # main deck list (they live under the Practice button instead).
        try:
            from .src.features import practice as _practice
            # (also registered at import — see _early_practice_hooks — so the FIRST
            # deck list, drawn before _startup, already hides the banks; no double add)
            if hasattr(gui_hooks, "top_toolbar_did_init_links") and \
                    _practice.install_practice_toolbar not in gui_hooks.top_toolbar_did_init_links._hooks:
                gui_hooks.top_toolbar_did_init_links.append(_practice.install_practice_toolbar)
            if hasattr(gui_hooks, "deck_browser_will_render_content") and \
                    _practice.hide_practice_rows not in gui_hooks.deck_browser_will_render_content._hooks:
                gui_hooks.deck_browser_will_render_content.append(_practice.hide_practice_rows)
            # The toolbar already drew during main-window init (before this hook
            # registered), so redraw it now to pick up the Practice link. Same for the
            # deck browser if it's the current screen.
            try:
                if getattr(mw, "toolbar", None):
                    mw.toolbar.draw()
            except Exception:
                pass
            try:
                if getattr(mw, "deckBrowser", None) and getattr(mw, "state", None) == "deckBrowser":
                    mw.deckBrowser.refresh()
            except Exception:
                pass
        except Exception:
            pass

        _bt.mark("reviewer hooks + practice toolbar/deck redraw")
        # Re-glass any mw.web page that skipped webview_will_set_content — notably
        # the deck-finished "Congratulations" page (loaded via load_sveltekit_page).
        try:
            mw.web.loadFinished.connect(css._ensure_congrats_glass)
            mw.web.loadFinished.connect(css._congrats_keys)
        except Exception:
            pass
        # ...and BEFORE its first paint too: loadFinished comes after the page has drawn
        # once with Anki's opaque background — a one-frame dark flash on opening a
        # finished deck.
        css.install_congrats_preglass()

        # XP bar: pause when leaving the reviewer.
        # Menu fade: fade when opening a deck (→ overview) or returning from study.
        if hasattr(gui_hooks, 'state_did_change'):
            def _on_state_change(new_state: str, old_state: str) -> None:
                state._remote_active = (new_state == 'review')
                if new_state == 'review':
                    focus.engage_on_review()        # Focus Mode armed elsewhere → on now
                    try:
                        from .src.integrations import qbank as _qbk
                        _qbk.contanki_for_state('review')   # Contanki back for studying
                    except Exception:
                        pass
                if new_state != 'review':
                    focus._focus_restore_for_nav()
                    amboss._stop_amboss_size_watch()
                    try:
                        from .src.integrations import qbank
                        qbank.resume_contanki()  # never leave Contanki suspended off-reviewer
                        qbank.contanki_for_state(new_state)   # …except for Janki's nav
                    except Exception:
                        pass
                    hud.caption_practice_gate()  # restore caption when leaving practice
                if pomodoro._pomo_instance and new_state != 'review':
                    pomodoro._pomo_instance.leave_review()
                if new_state == 'overview' or (
                        old_state == 'review' and new_state == 'deckBrowser'):
                    hud._arm_menu_fade()
                try:
                    glass.refresh_bg_blur()  # toggle text-only photo blur on/off review
                except Exception:
                    pass
            gui_hooks.state_did_change.append(_on_state_change)

        # NOTE: do NOT arm the fade at startup. The initial token (1) already
        # differs from the empty sessionStorage, so the first menu fades once on
        # its own. Bumping the token here would fire a *second* fade on the next
        # re-render of that same screen.

        _bt.mark("state hooks")
        # Canki: serve this collection to the web reviewer (cjre.pl/ogle/canki).
        # Local-only HTTP API; never uploads anything. Tools → Canki to pair a phone.
        try:
            from .src.integrations import canki_server
            canki_server.install()
        except Exception as _ck_exc:
            log("canki: %s" % _ck_exc)
        # GLASS = window transparency (glass edition only). In the safe edition
        # GLASS is False, so none of this runs and Anki is never touched.
        if GLASS:
            glass._unify_titlebar()
            glass._clear_existing_webviews()
            # Re-assert the native glass a few times — a cold Launch-Services start
            # can bring the window up opaque before our calls land, so we retry.
            for delay in (200, 500, 900, 1500, 2500, 4000):
                QTimer.singleShot(delay, glass._reapply_native)
            # reload ALL webviews (toolbar/main/bottom) so each re-injects the
            # transparency CSS — the cold launch can leave some opaque. Kept out of
            # the first ~1s so it doesn't read as a flicker. SKIP it if the user is
            # already reviewing by then: reloading mw.web re-renders the current card
            # and replays its typewriter reveal (a "double-load" of the first card).
            # The reviewer already injected its glass CSS on render, so it's not
            # needed there anyway.
            def _delayed_glass_reload():
                try:
                    if getattr(mw, "state", None) == "review":
                        return
                except Exception:
                    pass
                # Only if some page actually came up opaque: reloading every view on
                # every launch redrew the whole window ~2.6 s in (a visible hitch).
                views = [v for v in (getattr(mw, "toolbarWeb", None), getattr(mw, "web", None),
                                     getattr(mw, "bottomWeb", None)) if v is not None]
                left = [len(views)]
                opaque = [False]

                def got(bg):
                    if bg is not None and str(bg).replace(" ", "") not in (
                            "rgba(0,0,0,0)", "transparent"):
                        opaque[0] = True
                    left[0] -= 1
                    if left[0] == 0 and opaque[0]:
                        glass._reload_all_webviews()

                for v in views:
                    try:
                        v.evalWithCallback(
                            "document.body?getComputedStyle(document.body).backgroundColor:null", got)
                    except Exception:
                        got(None)
            QTimer.singleShot(2600, _delayed_glass_reload)
            QTimer.singleShot(1000, glass._sync_oled)  # in case we start full-screen
            # Crash-guard: we've reached the add-on, so aqt init + window creation
            # (where the injected glass setup runs) survived. Give the first paint
            # a moment, then clear the "pending" sentinel so the guard leaves glass
            # on. If a launch dies before this, the next start rolls glass back.
            if sys.platform.startswith("win"):
                from .src.util.config import confirm_win_glass
                from .src.platform.win import preboot as _pb
                def _diag():
                    try:
                        import os as _o, time as _t
                        from aqt.qt import QSurfaceFormat as _Q
                        d = _o.path.join(_o.environ.get("LOCALAPPDATA", ""), "Janki", "Logs")
                        _o.makedirs(d, exist_ok=True)
                        with open(_o.path.join(d, "janki-preboot.log"), "a", encoding="utf-8") as f:
                            f.write("%s add-on: hook_active=%s site=%s no_site=%s exe=%s "
                                    "alpha=%s translucent=%s frameless=%s flags=%r\n" % (
                                _t.strftime("%Y-%m-%d %H:%M:%S"), _pb.active(),
                                "site" in sys.modules, sys.flags.no_site, sys.executable,
                                _Q.defaultFormat().alphaBufferSize(),
                                mw.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground),
                                bool(mw.windowFlags() & Qt.WindowType.FramelessWindowHint),
                                _o.environ.get("QTWEBENGINE_CHROMIUM_FLAGS")))
                    except Exception as _e:
                        log("preboot diag: %s" % _e)
                QTimer.singleShot(1500, _diag)
                QTimer.singleShot(0, glass._apply_native_glass)
                QTimer.singleShot(4000, confirm_win_glass)
                mw.app.aboutToQuit.connect(confirm_win_glass)   # a clean quit isn't a crash
                # First run: install the pre-launch hook, then one restart turns the
                # see-through glass on (like the Mac self-heal's restart prompt).
                # (Re)install every launch: a new Janki may ship an updated hook, which
                # needs one restart to take effect.
                # Fast (GPU) mode needs no start-up hook — no extra restart after
                # installing. Only See-through needs it (installed here, one restart).
                _need_restart = False
                if _pb.render_mode() == "software":
                    _need_restart = _pb.install() and (
                        not _pb.active() or _pb.changed or _pb.running_mode() != "software")
                else:
                    if _pb.installed():
                        _pb.uninstall()            # leftover See-through hook
                    _need_restart = _pb.running_mode() == "software"   # leave software mode
                if _need_restart and state.claim_prompt("win-render"):
                    def _ask_restart():
                        from aqt.utils import askUser
                        if askUser("Restart Anki now to switch Janki's Windows rendering "
                                   "mode (see-through glass ↔ fast)?", title="Janki"):
                            from .src.platform.win import shell as _wsh
                            # The relaunched Anki inherits OUR environment, which predates
                            # the new user variables — hand them over explicitly.
                            import os as _os   # _startup has a later local `import os`
                            _os.environ.update(_pb._ENV)
                            _wsh.relaunch_after_exit()
                            mw.unloadProfileAndExit()
                    QTimer.singleShot(5000, _ask_restart)
            else:
                QTimer.singleShot(3000, _warn_reduce_transparency)
                QTimer.singleShot(4000, stock_selfheal.confirm_glass_ok)
                # a clean quit isn't a crash (quitting within the first few seconds —
                # e.g. relaunching quickly — used to trip the guard and drop glass)
                mw.app.aboutToQuit.connect(stock_selfheal.confirm_glass_ok)

        _bt.mark("glass setup")
        # ACTIVE = features (run in BOTH editions — safe edition has these without
        # any glass/patch). None of these require window transparency.
        if ACTIVE:
            # Fullscreen watcher keeps the overlays aligned (its glass re-assert +
            # OLED calls no-op when not GLASS).
            glass._install_fullscreen_watcher()
            tray._start_profile_autosave()
            # Per-card lingering-warning bar + red/green flares.
            if _cfg().get("card_timer", True):
                card_timer._apply_card_timer(True)
            if _cfg().get("amboss_frost", True):
                amboss._apply_amboss_frost(True)
            if _cfg().get("always_on_top", False):
                glass._apply_always_on_top(True)
        else:
            log("inactive (not started via AnkiGlass; no ANKI_GLASS).")
        _bt.mark("fullscreen watcher, card timer, AMBOSS frost → _startup done")
        try:
            css.launch_startup_done()     # launch fade waits for startup's redraws
        except Exception:
            pass
        _bt.startup_done()
    except Exception as exc:
        _bt.mark("startup error")
        _bt.startup_done()
        log(f"startup error: {exc}")
        # Always persist the full traceback (independent of JANKI_DEBUG) so a
        # startup abort — which also silently skips the glass/tray setup below the
        # failure point — can actually be diagnosed.
        try:
            import os, traceback, datetime
            p = os.path.expanduser("~/Library/Logs/janki-startup.log")
            with open(p, "a", encoding="utf-8") as f:
                f.write("\n=== %s ===\n%s\n"
                        % (datetime.datetime.now().isoformat(),
                           traceback.format_exc()))
        except Exception:
            pass


# Anki opens the profile BEFORE main_window_did_init (_startup), so a toast shown as
# the profile opens (e.g. the lectures' launch notice) came out as Anki's stock
# tooltip. Swap in the glass toast first thing on profile open; registered before the
# bundled lectures module's hook so it runs ahead of it. _startup's call is then a
# no-op re-point (_patch_tooltip is idempotent).
def _early_tooltip():
    try:
        _patch_tooltip()
    except Exception as _et_exc:
        log("early tooltip: %s" % _et_exc)


def _preset_onigiri_titlebar():
    # Onigiri's "hide macOS title bar" sets Qt's expanded-client-area flags once the
    # window is already on screen; Qt hides and re-shows a visible window to change
    # flags, which flashed a dark box at launch. Set them before the first show, so
    # Onigiri finds them already on and leaves the window alone.
    if sys.platform != "darwin" or mw is None or mw.isVisible():
        return
    # at load the flags didn't hold until the first show: set them as it happens
    if not getattr(mw, "_jk_tb_preset", False):
        mw._jk_tb_preset = True
        _orig_show = mw.show

        def _show(*a, **k):
            try:
                mw.show = _orig_show
            except Exception:
                pass
            _preset_onigiri_titlebar()
            r = _orig_show(*a, **k)
            geo = getattr(mw, "_jk_tb_geo", None)
            if geo is not None and mw.geometry() != geo:
                mw.setGeometry(geo)
            if GLASS:
                # the rebuilt window starts opaque; glass otherwise waits for _startup
                try:
                    # the same glass Janki re-asserts later (transparency, tint, corners,
                    # blur); _apply_native_glass would add a vibrancy layer the normal
                    # look doesn't have, and it stayed for the session
                    from .src.user import glass as _g
                    _g._reapply_native()
                except Exception as _ge:
                    log("early glass: %s" % _ge)
            return r
        mw.show = _show
        return
    try:
        from importlib import import_module
        from .src.util import compat
        if not compat.onigiri_on():
            return
        conf = import_module(compat.ONIGIRI_ID + ".core.config").get_config_readonly()
        if not conf.get("hideMacTitleBar", False):
            return
        wt = Qt.WindowType
        ex = getattr(wt, "ExpandedClientAreaHint", None)
        nb = getattr(wt, "NoTitleBarBackgroundHint", None)
        if ex is None or nb is None:
            return
        flags = mw.windowFlags()
        if (flags | ex | nb) != flags:
            # setWindowFlags drops the spot Anki just restored; the new window then opens
            # centred. Put it back before the show and, if Qt re-centres anyway, at once
            # after it (same event-loop turn, so nothing is drawn in between)
            saved, geo = mw.saveGeometry(), mw.geometry()
            mw.setWindowFlags(flags | ex | nb)
            mw.restoreGeometry(saved)
            mw._jk_tb_geo = geo
    except Exception as _pt_exc:
        log("onigiri titlebar preset: %s" % _pt_exc)


_preset_onigiri_titlebar()


gui_hooks.profile_did_open.append(_early_tooltip)

if hasattr(gui_hooks, "main_window_did_init"):
    gui_hooks.main_window_did_init.append(_startup)
elif hasattr(gui_hooks, "profile_did_open"):
    gui_hooks.profile_did_open.append(_startup)


# Lectures feature (formerly the separate "janki_lectures" add-on) is now bundled
# as a submodule. Importing it registers its own Tools menu entry ("Load today's
# lectures") and the once-a-day auto-prompt; its settings panes are hosted inside
# GlassSettings above.
try:
    from .src.integrations import lectures
except Exception as _lec_exc:
    log("lectures submodule failed to load: %s" % _lec_exc)

# Overlays sliding over Anki (e.g. WorkMode hot corners) must not reveal the hidden bars.
try:
    from .src.integrations import overlay_leave
    overlay_leave.install()
except Exception as _ol_exc:
    log("overlay_leave failed to install: %s" % _ol_exc)
_bt.mark("imported lectures → janki import done")


def _early_practice_hooks():
    """Keep the Practice banks / AMBOSS tile out of the deck list from the very first
    render. Anki draws the deck list BEFORE main_window_did_init (where _startup used
    to register this), so the first frame showed every bank, then hid them."""
    try:
        from .src.features import practice as _practice
        if hasattr(gui_hooks, "deck_browser_will_render_content"):
            gui_hooks.deck_browser_will_render_content.append(_practice.hide_practice_rows)
        if hasattr(gui_hooks, "top_toolbar_did_init_links"):
            gui_hooks.top_toolbar_did_init_links.append(_practice.install_practice_toolbar)
        _practice.keep_renames_in_practice()
    except Exception as _e:
        log(f"early practice hooks: {_e}")


_early_practice_hooks()
_bt.arm_first_render()


# Opt-in switch-timing probe (only when user_files/perf_probe exists).
try:
    from .src.util import perf_probe as _perf_probe
    if _perf_probe._ON and hasattr(gui_hooks, "profile_did_open"):
        from aqt.qt import QTimer as _PQT
        gui_hooks.profile_did_open.append(lambda: _PQT.singleShot(4000, _perf_probe.install))
        gui_hooks.profile_did_open.append(_perf_probe.install_key_routing_log)
        gui_hooks.profile_did_open.append(_perf_probe.install_quit_timeline)
except Exception:
    pass


# Keyboard deck navigation needs the deck list focused; after a toolbar click the
# focus stays in the toolbar web view, so arrows/Space went nowhere.
def _focus_deck_list(*_a):
    try:
        from aqt.qt import QApplication, QTimer
        def _go():
            fw = QApplication.focusWidget()
            # only within the main window, and never away from a native text field
            if QApplication.activeWindow() is not mw or \
                    getattr(mw, "state", None) not in ("deckBrowser", "overview"):
                return
            if fw is not None and (fw.inherits("QLineEdit") or fw.inherits("QTextEdit")
                                   or fw.inherits("QPlainTextEdit")):
                return
            mw.web.setFocus()
        QTimer.singleShot(0, _go)
    except Exception:
        pass


try:
    gui_hooks.deck_browser_did_render.append(_focus_deck_list)
    gui_hooks.overview_did_refresh.append(_focus_deck_list)
except Exception:
    pass


def _refocus_after_load(*_a):
    # The render hooks fire before the new page exists; a focus set then can be lost
    # when the page swaps in (keys then "sometimes" did nothing). Re-take it on load —
    # unless the keyboard is deliberately on the toolbar.
    try:
        if mw.toolbar.web.hasFocus() or mw.toolbar.web.focusProxy() and \
                mw.toolbar.web.focusProxy().hasFocus():
            return
    except Exception:
        pass
    _focus_deck_list()


def _hook_web_load():
    try:
        mw.web.loadFinished.connect(_refocus_after_load)
    except Exception:
        pass


try:
    gui_hooks.main_window_did_init.append(_hook_web_load)
except Exception:
    pass


try:
    gui_hooks.webview_did_receive_js_message.append(css.on_js_message)
    gui_hooks.webview_did_receive_js_message.append(focus.on_js_message)   # Focus thaw
except Exception:
    pass


def _sfx(name):
    try:
        from .src.features import sfx as _s
        _s.play(name)
    except Exception:
        pass


def _go_back():
    _sfx("back")
    try:
        from .src.features import practice as _pr, stats_embed as _se
        if _se.is_open():
            _se.fade_close()
            return
        st = getattr(mw, "state", None)
        if st in ("review", "overview"):
            try:
                did = int(mw.col.decks.get_current_id())
            except Exception:
                did = None
            in_bank = did is not None and (did in _pr._practice_dids()
                                           or did in _pr._amboss_dids())
            if st == "review":
                try:
                    focus._focus_restore_for_nav()
                except Exception:
                    pass
            mw.moveToState("deckBrowser")
            if in_bank:
                _pr.open_practice_hub()
            return
        if st == "deckBrowser" and _pr._practice_view:
            h = (getattr(mw.toolbar, "link_handlers", {}) or {}).get("decks")
            if h:
                h()
            else:
                _pr._practice_view = False
                mw.deckBrowser.refresh()
    except Exception as e:
        log("go back: %s" % e)


def _go_decks():
    _sfx("back")
    try:
        from .src.features import calendar_view as _cv
        _cv.close()
    except Exception:
        pass
    try:
        from .src.features import practice as _pr, stats_embed as _se
        if _se.is_open():
            _pr._practice_view = False
            _se.fade_close()
            return
        st = getattr(mw, "state", None)
        if st == "deckBrowser":
            if _pr._practice_view:
                h = (getattr(mw.toolbar, "link_handlers", {}) or {}).get("decks")
                if h:
                    h()
                else:
                    _pr._practice_view = False
                    mw.deckBrowser.refresh()
            return
        _pr._practice_view = False
        if st == "review":
            try:
                focus._focus_restore_for_nav()
            except Exception:
                pass
        # same dip as the toolbar switches: this page fades, the list rises in
        _se.animate_next_deck_render()
        _se.fade_then(lambda: mw.moveToState("deckBrowser"))
    except Exception as e:
        log("go decks: %s" % e)


def _go_practice():
    _sfx("select")
    try:
        from .src.features import practice as _pr
        st = getattr(mw, "state", None)
        if st == "deckBrowser" and _pr._practice_view:
            return
        if st == "review":
            try:
                focus._focus_restore_for_nav()
            except Exception:
                pass
        # open_practice_hub fades the current page and drops the Practice view in
        # (from Stats, the reviewer or the overview alike) — one render, no flash.
        _pr.open_practice_hub()
    except Exception as e:
        log("go practice: %s" % e)


try:
    from .src.features import practice_keys as _practice_keys
    _practice_keys.install()
except Exception:
    pass

# Hide decks from the deck list (right-click a deck); show again from Browse's sidebar
try:
    from .src.features import hidden_decks as _hidden_decks
    _hidden_decks.install()
except Exception as _hd_exc:
    log("hidden_decks: %s" % _hd_exc)

try:
    from .src.util import stall_watch as _stall_watch
    _stall_watch.install()
    from .src.util import fps_probe as _fps_probe     # ~/.janki_fps: frame-rate meter
    gui_hooks.profile_did_open.append(lambda: _fps_probe.install())
except Exception as _sw_exc:
    log("stall_watch: %s" % _sw_exc)

try:   # hide 0-px web views: under the uncapped frame rate they spin the compositor
    from .src.util import zero_views as _zero_views
    _zero_views.park_contanki_now()          # before start-up draws anything
    gui_hooks.profile_did_open.append(lambda: _zero_views.install())
except Exception as _zv_exc:
    log("zero_views: %s" % _zv_exc)

try:   # answer bar that never reaches the screen at launch → reopen Anki (bar_guard.py)
    from .src.util import bar_guard as _bar_guard
    gui_hooks.profile_did_open.append(lambda: _bar_guard.install())
except Exception as _bg_exc:
    log("bar_guard: %s" % _bg_exc)

try:   # a stuck add-on job can't keep a quit Anki alive (never during a sync; quit_guard.py)
    from .src.system import quit_guard as _quit_guard
    _quit_guard.install()
except Exception as _qg_exc:
    log("quit_guard: %s" % _qg_exc)

try:   # older image occlusion cards keep every other box covered (io_masks.py)
    from .src.features import io_masks as _io_masks
    _io_masks.install()
except Exception as _iom_exc:
    log("io_masks: %s" % _iom_exc)

try:   # auto-hidden top bar shows near the top, not only at the screen edge (top_reveal.py)
    from .src.features import top_reveal as _top_reveal
    _top_reveal.install()
except Exception as _tr_exc:
    log("top_reveal: %s" % _tr_exc)

try:   # no controller connected → nothing listens for one (battery; gamepad.py)
    from .src.integrations import gamepad as _gp_gate
    gui_hooks.profile_did_open.append(lambda: _gp_gate.start_controller_gate())

    def _pad_flag(web_content, _context):
        web_content.head = _gp_gate.pad_flag_js() + web_content.head
    gui_hooks.webview_will_set_content.append(_pad_flag)
except Exception as _gg_exc:
    log("controller gate: %s" % _gg_exc)

# Drag decks onto a row's top/bottom edge to reorder the deck list
try:
    from .src.features import deck_order as _deck_order
    from .src.util import compat as _compat
    if not _compat.onigiri_on():        # Onigiri has its own deck drag-and-drop
        _deck_order.install()
    else:
        # Kome's list drags with Janki's script (integrations/onigiri.py): only the drop
        # messages (nest / move) are needed, not Anki's table render or page script
        gui_hooks.webview_did_receive_js_message.append(_deck_order._on_js)
except Exception as _do_exc:
    log("deck_order: %s" % _do_exc)

# Remote on the review screen: d-pad to the top pills / answer bar (Onigiri)
try:
    from .src.integrations import review_nav as _review_nav
    from .src.util import compat as _compat2
    if _compat2.onigiri_on():
        _review_nav.install()
except Exception as _rn_exc:
    log("review_nav: %s" % _rn_exc)

# Onigiri: Janki's Calendar / Practice / Load Lectures / Settings in its sidebar
try:
    from .src.integrations import onigiri as _onigiri
    _onigiri.install()
except Exception as _oni_exc:
    log("onigiri: %s" % _oni_exc)

# Better Manki: toggleable restyle + smart new-card order for the Manki muscle cards
try:
    from .src.features import better_manki as _better_manki
    if hasattr(gui_hooks, "profile_did_open"):
        _better_manki.install()
except Exception as _bm_exc:
    log("better_manki: %s" % _bm_exc)

# What's new: once, on the first launch after an update (also in Settings → General)
try:
    from .src.features import whats_new as _whats_new
    if hasattr(gui_hooks, "profile_did_open"):
        gui_hooks.profile_did_open.append(_whats_new.check_after_update)
except Exception as _wn_exc:
    log("whats_new: %s" % _wn_exc)

try:
    from .src.features import anatomy3d as _anatomy3d
    _anatomy3d.install()
    try:
        from .src.features import quiet_backup as _qb
        _qb.install()
    except Exception as _qb_exc:
        log("quiet backup: %s" % _qb_exc)
except Exception as _a3_exc:
    log("anatomy3d: %s" % _a3_exc)

try:
    from .src.features import model3d as _model3d
    _model3d.install()
except Exception as _m3_exc:
    log("model3d: %s" % _m3_exc)

try:
    from .src.features import review_keys as _review_keys
    _review_keys.install()
except Exception:
    pass



# Contanki re-enables itself on profile open and could come back on while a menu is
# up; re-assert the pause whenever a menu screen draws (and just after profile open).
def _contanki_nav_enforce(*_a):
    try:
        from .src.integrations import qbank as _qb
        st = getattr(mw, "state", None)
        if st in ("deckBrowser", "overview"):
            _qb.contanki_for_state(st)
    except Exception:
        pass


try:
    from aqt.qt import QTimer as _CQT
    gui_hooks.deck_browser_did_render.append(_contanki_nav_enforce)
    gui_hooks.overview_did_refresh.append(_contanki_nav_enforce)
    gui_hooks.profile_did_open.append(lambda: _CQT.singleShot(500, _contanki_nav_enforce))
except Exception:
    pass


try:
    from .src.features import sfx as _sfx_mod
    _sfx_mod.install()
except Exception:
    pass



def _native_fullscreen():
    """macOS: is the NSWindow actually fullscreen (styleMask bit 14)? None if unknown."""
    if sys.platform != "darwin":
        return None
    try:
        from ctypes import c_void_p, c_ulong
        from .src.util.bridge import _bridge
        msg, _cls = _bridge()
        ns = msg(c_void_p, c_void_p(int(mw.winId())), b"window")
        if not ns:
            return None
        return bool(msg(c_ulong, ns, b"styleMask") & (1 << 14))
    except Exception:
        return None


def _restore_fullscreen_when_ready(tries=0):
    from aqt.qt import QTimer
    try:
        if not mw.isVisible() or mw.isMinimized():
            if tries < 20:                       # wait (up to ~10 s) for the window
                QTimer.singleShot(500, lambda: _restore_fullscreen_when_ready(tries + 1))
            return
        QTimer.singleShot(400, mw.showFullScreen)   # let the first show settle
        QTimer.singleShot(1800, _resync_fullscreen)
        _reglass_later((2600, 4000))
    except Exception as e:
        log("fs restore: %s" % e)


def _resync_fullscreen():
    """If Qt believes the window is fullscreen but macOS doesn't (a refused
    transition), put Qt back in step so nothing acts as if fullscreen."""
    try:
        nat = _native_fullscreen()
        if nat is False and mw.isFullScreen():
            log("fullscreen out of sync (Qt yes, macOS no) → showNormal")
            mw.showNormal()
            _reglass_later((300, 1000, 2000))       # titlebar glass after the change
    except Exception as e:
        log("fs resync: %s" % e)



def _reglass_later(delays):
    """Re-assert the window glass (transparent titlebar etc.) after a state change —
    a late fullscreen restore could leave the macOS titlebar as a solid band."""
    from aqt.qt import QTimer
    try:
        from .src.user import glass as _g
        for d in delays:
            QTimer.singleShot(d, _g._reapply_native)
    except Exception:
        pass



# Backup for when the global key tap isn't intercepting (e.g. no Accessibility): while
# Tab is held, Anki's single-letter shortcuts (F = create filtered deck, …) must not
# fire underneath a Janki Tab+key chord.
def _install_tab_chord_guard():
    try:
        from aqt.qt import QObject, QEvent, QApplication, Qt as _Q

        class _TabGuard(QObject):
            held = False

            def eventFilter(self, obj, ev):
                t = ev.type()
                if t in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease,
                         QEvent.Type.ShortcutOverride):
                    k = ev.key()
                    if k == _Q.Key.Key_Tab:
                        if t == QEvent.Type.KeyPress:
                            import time as _t
                            _TabGuard.held = _t.monotonic()
                        elif t == QEvent.Type.KeyRelease and not ev.isAutoRepeat():
                            _TabGuard.held = False
                        return False
                    import time as _t2
                    if _TabGuard.held and _t2.monotonic() - _TabGuard.held > 4.0:
                        _TabGuard.held = False       # a lost Tab release can't stick
                    if _TabGuard.held and _Q.Key.Key_A <= k <= _Q.Key.Key_Z \
                            and not (ev.modifiers() & (_Q.KeyboardModifier.ControlModifier
                                                       | _Q.KeyboardModifier.MetaModifier
                                                       | _Q.KeyboardModifier.AltModifier)):
                        if t == QEvent.Type.ShortcutOverride:
                            ev.accept()          # claim it → no Anki shortcut fires
                            return True
                        return True              # and don't type the letter
                return False
        g = _TabGuard(mw)
        QApplication.instance().installEventFilter(g)
        mw._janki_tab_guard = g
    except Exception as e:
        log("tab chord guard: %s" % e)


try:
    gui_hooks.main_window_did_init.append(_install_tab_chord_guard)
except Exception:
    pass



try:
    from .src.features import hotcorner as _hotcorner
    gui_hooks.profile_did_open.append(lambda: _hotcorner.reload())
    try:                                     # tray data cached + refreshed in background
        from .src.system import tray_nav as _tn
        _tn.install_data_cache()
    except Exception:
        pass
    gui_hooks.profile_will_close.append(_hotcorner.shutdown)
except Exception:
    pass



try:
    from .src.features import calendar_view as _calendar_view
    _calendar_view.install()
except Exception:
    pass


# Reopen the main page you were on (Decks / Practice / Calendar) at launch. The page is
# noted on every deck-list render; the first render after the profile opens restores it
# instead (and isn't recorded, so it can't overwrite the saved page with "decks").
_page_restore = {"pending": False}


def _current_main_page():
    try:
        from .src.features import calendar_view as _cv, practice as _pr
        if _cv._view:
            return "calendar"
        if _pr._practice_view:
            return "practice"
    except Exception:
        pass
    return "decks"


def _note_main_page(*_a):
    try:
        if _page_restore["pending"]:
            _page_restore["pending"] = False
            want = str(_cfg().get("last_main_page", "decks"))
            from aqt.qt import QTimer as _RT
            if want == "calendar":
                from .src.features import calendar_view as _cv
                # already in the Calendar (e.g. you went there while the launch sync
                # ran — profile_did_open only fires after it): leave it alone; calling
                # open_calendar from a class page would close that page
                if not _cv._view:
                    _RT.singleShot(0, lambda: _cv._view or _cv.open_calendar())
            elif want == "practice":
                from .src.features import practice as _pr
                _RT.singleShot(0, _pr.open_practice_hub)
            return
        page = _current_main_page()
        if page != _cfg().get("last_main_page", "decks"):
            c = _cfg_raw()
            c["last_main_page"] = page
            mw.addonManager.writeConfig(__name__, c)
    except Exception as e:
        log("main page memory: %s" % e)


def _arm_page_restore():
    _page_restore["pending"] = True


try:
    gui_hooks.profile_did_open.append(_arm_page_restore)
    gui_hooks.deck_browser_did_render.append(_note_main_page)
except Exception:
    pass



def _on_delete_addons(_dialog, ids):
    """Tools → Add-ons → Delete: take out what Janki put outside its own folder (the
    Windows pre-launch hook in Anki's Python folder), so the delete leaves Anki stock.
    Without this the hook kept running after the folder was gone."""
    try:
        if mw.addonManager.addonFromModule(__name__) not in ids:
            return
        if sys.platform == "win32":
            from .src.platform.win import preboot as _pb
            _pb.uninstall()
        log("add-on being deleted: pre-launch hook removed")
    except Exception as e:
        log("delete cleanup: %s" % e)


try:
    gui_hooks.addons_dialog_will_delete_addons.append(_on_delete_addons)
except Exception:
    pass


def uninstall_janki(parent=None):
    """One-click uninstall (Windows): remove the pre-launch hook from Anki's Python
    folder, delete the add-on folder, then close Anki so it next starts stock."""
    from aqt.utils import askUser, showInfo, showWarning
    if not askUser("Uninstall Janki?\n\nThis removes Janki and everything it added to "
                   "Anki, then closes Anki. Your cards and decks are not touched.",
                   parent=parent or mw, title="Uninstall Janki"):
        return
    try:
        if sys.platform == "win32":
            from .src.platform.win import preboot as _pb
            _pb.uninstall()
    except Exception as e:
        log("uninstall hook: %s" % e)
    module = mw.addonManager.addonFromModule(__name__)
    try:
        mw.addonManager.deleteAddon(module)
    except Exception as e:
        log("uninstall delete: %s" % e)
        # A file in use: switch Janki off so the next start is plain Anki, and the
        # delete in Tools → Add-ons then goes through.
        try:
            mw.addonManager.toggleEnabled(module, enable=False)
        except Exception:
            pass
        showWarning("Janki is switched off but some of its files were in use. Restart "
                    "Anki, then delete Janki in Tools → Add-ons.", parent=parent or mw,
                    title="Uninstall Janki")
        return
    showInfo("Janki is uninstalled. Anki will now close; open it again for plain Anki.",
             parent=parent or mw, title="Uninstall Janki")
    mw.unloadProfileAndExit()
