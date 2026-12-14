"""CGEventTap keyboard capture, key forwarding, and global-key shortcuts."""

import os
from .. import platform as _plat
import sys
from ctypes import c_void_p, c_char_p, c_bool
from aqt import mw
from aqt.qt import QObject, QTimer

from .bridge import _bridge
from .config import log, _cfg, _cfg_raw
from . import state
from . import hotkeys as _hk
from ..features import focus
from ..user import hud

# ---------------------------------------------------------------------------
# Global hotkeys (Tab+Z/X/C/V/Space → Anki reviewer when not focused)
# Tab acts as the held modifier: press and hold Tab, then Z/X/C/V/Space.
# Tab alone (no combo) is passed through normally.
# Uses CGEventTap via ctypes; requires macOS Accessibility permission.
# ---------------------------------------------------------------------------
_key_tap_running = False
_key_tap_enabled = False
# Handles kept so the tap + its CFRunLoop can be torn down cleanly at app quit
# (otherwise the daemon thread's C callback can fire during Python finalization →
# SIGBUS in sip/Qt teardown).
_cg = None
_cf = None
_key_tap_port = None
_key_tap_runloop = None
_tab_held = False        # True while Tab is physically held down
_tab_used_combo = False  # True if Tab was used as a modifier this press
_swallow_space_until_up = False  # after a hold-Space break skip, eat Space until released
_swallow_space_t = 0.0           # …set at; expires after 3 s so a missed key-up can't
                                 # leave Space blocked everywhere


def swallow_space():
    global _swallow_space_until_up, _swallow_space_t
    import time as _t
    _swallow_space_until_up, _swallow_space_t = True, _t.monotonic()


def _swallowing_space():
    global _swallow_space_until_up
    import time as _t
    if _swallow_space_until_up and _t.monotonic() - _swallow_space_t > 3.0:
        _swallow_space_until_up = False
    return _swallow_space_until_up

# Lockdown backtick(`)+Delete chord: engage lockdown, and (while locked) hold the
# chord to contribute to the hold-to-exit alongside Space.
_lk_bt_held = False              # backtick (kVK_ANSI_Grave = 50) currently down
_lk_del_held = False             # Delete/Backspace (kVK_Delete = 51) currently down
_lk_ignore_until_release = False  # after the chord engages lockdown, ignore it for exit until both keys lift

# macOS virtual key codes to intercept when Tab is held
_GLOBAL_KC = {6, 7, 8, 9, 49, 53, 42, 3, 31, 12, 126, 125, 124, 123}  # Z X C V Space Escape Backslash F O Q ↑ ↓ → ←
if sys.platform.startswith("win"):
    # caption mode is macOS-only: no Tab+\ (toggle) or Tab+arrows (move the caption)
    _GLOBAL_KC -= {42, 126, 125, 124, 123}
# Shift+Tab + '='/'-' → grow/shrink the caption font (only while the caption HUD
# is up). Shift-gated so plain Tab+= / Tab+- stay free for anything else.
_CAP_FONT_KC = {24, 27}  # 24 = '='(+), 27 = '-'
_KC_TAB = 48

# NOTE: the 8bitdo Zero 2 is a GAMEPAD (handled by the GameController poller, not
# this tap). It emits no keyboard/media events, so there is deliberately NO
# keyboard interception of 1/2/3/4 here — doing so would swallow those keys while
# reviewing. kc 18-21 remain in the maps above only so the poller can drive
# ratings via _send_key_to_anki.

_GTAP_LOG = _plat.log_path("anki-glass-keytap.log")

# Thread-safe bridge: CGEventTap callback runs in a CFRunLoop thread, not the Qt
# main thread. QTimer.singleShot from that thread silently drops. Emitting a
# Qt signal is thread-safe and guaranteed to deliver on the main thread via
# Qt's queued-connection mechanism.
from PyQt6.QtCore import QObject, pyqtSignal as _pyqtSignal

class _KeyBridge(QObject):
    send_key    = _pyqtSignal(int)  # macOS keycode
    send_key_rf = _pyqtSignal(int)  # keycode, reveal-first (two-press gamepad flow)
    practice_or_rate = _pyqtSignal(int, bool)  # rating keycode + whether the focus gate would forward it
    pomo_space = _pyqtSignal(bool)  # True=press, False=release (Pomodoro bypass)
    lockdown_space = _pyqtSignal(bool)  # True=press, False=release (lockdown hold-to-exit)
    lockdown_chord = _pyqtSignal(bool)  # backtick+Delete chord held/released (hold-to-exit)
    lockdown_enter = _pyqtSignal(bool)  # backtick+Delete pressed while unlocked → engage lockdown
    lockdown_warn = _pyqtSignal(bool)   # during very-strict warning: True=skip (Space/Enter), False=cancel (Esc)
    toggle_window = _pyqtSignal()       # Cmd+Opt+A → show Anki, or hide it if it's frontmost
    card_zoom = _pyqtSignal(float)      # remote +/− → card zoom step
    page_key = _pyqtSignal(str)         # remote, Anki unfocused, not reviewing → a key in the page
    contanki_btn = _pyqtSignal(int)     # remote, Anki unfocused → the Contanki action bound to it
    reword_toggle = _pyqtSignal()       # Tab+R → toggle the reworded view of the current card

_key_bridge = _KeyBridge()
_key_bridge.send_key.connect(lambda kc: _send_key_to_anki(kc))
_key_bridge.send_key_rf.connect(lambda kc: _send_key_to_anki(kc, reveal_first=True))
_key_bridge.practice_or_rate.connect(lambda kc, fwd: _practice_or_rate(kc, fwd))


def _remote_zoom(d):
    try:                                   # 3D anatomy card: +/− zoom the model instead
        from ..features import anatomy3d as _a3
        if _a3.zoom(d):
            return
    except Exception:
        pass
    try:
        from ..features import focus
        focus._change_card_zoom(d)
    except Exception as e:
        _gtap_log(f"remote zoom: {e}")


_key_bridge.card_zoom.connect(_remote_zoom)
_key_bridge.page_key.connect(lambda k: _page_key(k))
_key_bridge.contanki_btn.connect(lambda i: _contanki_action(i))
_key_bridge.toggle_window.connect(lambda: _toggle_main_window())
_key_bridge.reword_toggle.connect(lambda: _reword_toggle())

def _lk_eval_chord() -> None:
    """Re-evaluate the backtick+Delete chord from the tap thread and emit the
    matching lockdown signal. Runs whenever either key changes state."""
    global _lk_ignore_until_release
    both = _lk_bt_held and _lk_del_held
    if both:
        if _lk_ignore_until_release:
            return
        if state._lockdown_on:
            _key_bridge.lockdown_chord.emit(True)      # feed the hold-to-exit
        else:
            _lk_ignore_until_release = True            # don't let this same chord immediately exit
            _key_bridge.lockdown_enter.emit(True)      # engage lockdown
    else:
        if not (_lk_bt_held or _lk_del_held):
            _lk_ignore_until_release = False           # both lifted — arm the next chord
        _key_bridge.lockdown_chord.emit(False)         # cancel any hold-to-exit in progress


def _gtap_log(msg: str) -> None:
    try:
        with open(_GTAP_LOG, "a") as f:
            import datetime
            f.write(f"{datetime.datetime.now().isoformat()} {msg}\n")
    except Exception:
        pass


# macOS keycode → key char (for pycmd/DOM fallback)
_KC_TO_KEY = {6: 'z', 7: 'x', 8: 'c', 9: 'v', 49: ' ', 53: 'Escape', 42: '\\',
              18: '1', 19: '2', 20: '3', 21: '4'}  # 1-4: 8bitdo rating keys
# ease: 1=Again 2=Hard 3=Good 4=Easy; None=not a rating key
_KC_TO_EASE = {6: 1, 7: 2, 8: 3, 9: 4, 49: None, 53: None, 42: None,
               18: 1, 19: 2, 20: 3, 21: 4}

_win_anim = None      # keep the fade animation alive for its duration


def _fade_window(mw, start: float, end: float, dur: int, on_done=None) -> None:
    """Animate the main window's opacity (NSWindow alpha) start→end, calling on_done at the
    finish. Falls back to setting the end value directly if the animation can't run."""
    global _win_anim
    try:
        from aqt.qt import QPropertyAnimation, QEasingCurve
        try:
            if _win_anim is not None:
                _win_anim.stop()
        except Exception:
            pass
        mw.setWindowOpacity(start)
        anim = QPropertyAnimation(mw, b"windowOpacity")
        anim.setDuration(dur)
        anim.setStartValue(start)
        anim.setEndValue(end)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        if on_done is not None:
            anim.finished.connect(on_done)
        _win_anim = anim
        anim.start()
    except Exception:
        try:
            mw.setWindowOpacity(end)
        except Exception:
            pass
        if on_done is not None:
            on_done()


def _toggle_main_window() -> None:
    """Cmd+Opt+A toggle: if Anki is the frontmost app, fade it out and hide it (macOS
    returns focus to the previously-active app); otherwise fade the main window in — first
    restoring it if it was hidden to the tray / minimized, and activating over other apps /
    Spaces. Runs on the Qt thread (via the toggle_window signal)."""
    try:
        import ctypes
        from aqt import mw
        from .bridge import _bridge
        msg, cls = _bridge()
        nsapp = msg(ctypes.c_void_p, cls("NSApplication"), b"sharedApplication")
        active = bool(msg(ctypes.c_bool, nsapp, b"isActive")) if nsapp else False
        if sys.platform.startswith('win'):
            active = bool(state._anki_focused and mw.isVisible() and not mw.isMinimized())
            if active:
                # Minimising hands focus back to the previous window, like macOS hide.
                _fade_window(mw, mw.windowOpacity(), 0.0, 130,
                             lambda: (mw.showMinimized(), mw.setWindowOpacity(1.0)))
                return

        if active:
            # Frontmost → fade out, then hide the app (AppKit reactivates the prior app).
            def _hidden():
                if nsapp:
                    # Suppress AppKit's own hide animation so it doesn't fight our fade
                    # (that double-animation is what flickered).
                    win = msg(ctypes.c_void_p, ctypes.c_void_p(int(mw.winId())), b"window")
                    if win:
                        msg(None, win, b"setAnimationBehavior:", (ctypes.c_long,), (2,))  # None
                    msg(None, nsapp, b"hide:", (ctypes.c_void_p,), (None,))
                # Reset opacity only AFTER the window is fully hidden, so the reset can't
                # flash it opaque mid-hide. Other reopen paths then aren't invisible.
                from aqt.qt import QTimer
                QTimer.singleShot(350, lambda: mw.setWindowOpacity(1.0))
            _fade_window(mw, mw.windowOpacity(), 0.0, 130, _hidden)
            return

        # Not frontmost → summon it (start transparent so it fades in, no flash).
        mw.setWindowOpacity(0.0)
        try:
            from ..system import tray
            tray.suppress_reopen(0.3)   # our own restore, not the reopen-hook's
            if not mw.isVisible() or mw.isMinimized():
                tray._restore_window()
        except Exception:
            if not mw.isVisible() or mw.isMinimized():
                mw.showNormal()
        mw.raise_()
        mw.activateWindow()
        try:
            from ..user import glass
            glass._wake_main_webviews()   # repaint the transparent window
        except Exception:
            pass
        if nsapp:
            msg(None, nsapp, b"activateIgnoringOtherApps:", (ctypes.c_bool,), (True,))
        if sys.platform.startswith('win'):
            try:
                from ..platform.win import shell
                shell.force_foreground(int(mw.winId()))
            except Exception:
                pass
        _fade_window(mw, 0.0, 1.0, 180)
    except Exception as e:
        log(f"toggle main window: {e}")
        try:
            mw.setWindowOpacity(1.0)
        except Exception:
            pass


_REWORD_CYCLE_CAP = 6      # how many rephrasings Tab+R will accumulate before wrapping


def _reword_toggle() -> None:
    """Tab+R: jump to the next version of the current card — original → reword 1 → reword 2 →
    … → original. When you step past the last stored reword (and we're under the cap), a NEW
    one is generated on-device and shown. Runs on the Qt thread (reword_toggle signal)."""
    try:
        from ..features import reword
        from aqt.utils import tooltip
        r = getattr(mw, "reviewer", None)
        if getattr(mw, "state", None) != "review" or not r or not getattr(r, "card", None):
            return
        card = r.card
        cid = card.id
        side = "a" if getattr(r, "state", None) == "answer" else "q"
        reword.set_peek(False)               # cycle takes over from any peek

        def _render():
            if getattr(mw, "state", None) == "review" and getattr(r, "card", None):
                try:
                    mw.web.eval("window.__jkNoType=1;")   # cycle → swap instantly, no anim
                except Exception:
                    pass
                if getattr(r, "state", None) == "answer":
                    r._showAnswer()
                else:
                    r._showQuestion()

        nvar = reword.variant_count(card, side)
        nxt = reword.get_cycle(cid) + 1
        if nxt <= nvar:                       # move to an already-stored version
            reword.set_cycle(cid, nxt)
            _render()
            tooltip("Reword %d/%d" % (nxt, nvar))
        elif nvar < _REWORD_CYCLE_CAP and reword.on_device_available():
            tooltip("Rephrasing…")            # past the last one → try to make a fresh one

            def _done(total, prev=nvar):
                newn = reword.variant_count(card, side)
                if newn > prev:               # got a new one → show it
                    reword.set_cycle(cid, newn)
                    _render()
                    tooltip("Reword %d/%d" % (newn, newn))
                else:                         # no new rephrase left → back to the original
                    reword.set_cycle(cid, 0)
                    _render()
                    tooltip("Original")
            reword.generate_more_async(card, _done)
        else:                                 # at the cap (or no on-device) → back to original
            reword.set_cycle(cid, 0)
            _render()
            tooltip("Original")
    except Exception as e:
        log(f"reword cycle: {e}")


def _contanki_action(index: int) -> None:
    """Anki isn't focused, so Contanki (it reads the pad through its page, which only gets
    pad input while focused) can't see this press: run the action the user bound to the
    button in Contanki's own profile, looked up the way Contanki does (screen → review →
    all). Undo / Redo / Bury / Flag… then work from the background too."""
    try:
        import importlib
        from ..integrations import review_nav
        inst = review_nav._find_contanki()
        prof = getattr(inst, "profile", None) if inst is not None else None
        base = (type(inst).__module__.rsplit(".", 1)[0] if inst is not None else "1898790263")
        if prof is None:
            # Contanki loads its profile only once its page has seen the pad (needs Anki
            # focused): load the user's own profile directly — the one named after a
            # Micro / the only one saved
            pm = importlib.import_module(base + ".profile")
            names = list(pm.get_profile_list(defaults=False))
            pick = next((n for n in names if "micro" in n.lower()), names[0] if len(names) == 1 else None)
            prof = pm.get_profile(pick) if pick else None
            if prof is None:
                return
        st = getattr(mw, "state", None)
        if st == "review":
            st = getattr(getattr(mw, "reviewer", None), "state", None) or "review"
        name = prof.get(st, index)
        if not name:
            return
        acts = importlib.import_module(base + ".actions")
        fn = acts.button_actions.get(name)
        if fn is not None:
            fn()
            _gtap_log(f"contanki action {name!r} (button {index}, {st}, background)")
    except Exception as e:
        _gtap_log(f"contanki action: {e}")


def _page_key(k: str) -> None:
    """The remote while Anki isn't focused and no card is up (deck list, deck preview,
    Calendar, Practice — Onigiri's or Janki's): its d-pad / face button become arrow /
    Enter keys inside the page, so it navigates from the background. The pages' own
    pad readers only act while focused, so nothing fires twice."""
    import json
    try:
        mw.web.eval("(function(k){var t=document.activeElement||document.body||document;"
                    "t.dispatchEvent(new KeyboardEvent('keydown',{key:k,code:k,bubbles:true,"
                    "cancelable:true}));t.dispatchEvent(new KeyboardEvent('keyup',{key:k,code:k,"
                    "bubbles:true,cancelable:true}));})(%s)" % json.dumps(k))
        _gtap_log(f"page key {k} (background)")
    except Exception as e:
        _gtap_log(f"page key: {e}")


def _send_key_to_anki(kc: int, reveal_first: bool = False) -> None:
    """Drive Anki's reviewer directly via Python API — no OS event needed.

    reveal_first: on the question side, only reveal the answer (don't auto-rate).
    Used by the gamepad so a press flips the card and you can read it before the
    next press rates — a natural two-press flow. Tab-combos leave it False (their
    single press shows-and-rates)."""
    # Arrow keys — nudge the caption HUD around a 3x3 screen grid (up→top row,
    # down→bottom row, left→left column, right→right column).
    _arrow_delta = {126: (-1, 0), 125: (1, 0), 123: (0, -1), 124: (0, 1)}
    if kc in _arrow_delta:
        hud._nudge_coherence(*_arrow_delta[kc])
        return

    if kc in _CAP_FONT_KC:  # Shift+Tab + '='/'-' — resize the caption font
        _adjust_caption_font(2 if kc == 24 else -2)
        return

    if kc == 3:  # F — toggle Focus Mode
        _gtap_log("F hit → _toggle_focus_mode")
        focus._toggle_focus_mode()
        return

    if kc == 31:  # O — open the last-studied deck
        _gtap_log("O hit → _open_last_deck")
        focus._open_last_deck()
        return

    if kc == 12:  # Q — inline practice question (review mode) for the current card
        _gtap_log("Q hit → intersperse.practice_now")
        try:
            from ..features import intersperse
            intersperse.practice_now()
        except Exception as e:
            _gtap_log(f"practice open error: {e}")
        return

    if kc == 36:  # Return — the remote's face button on the deck preview: Study Now
        if getattr(mw, "state", None) == "overview":
            try:
                mw.web.eval("(function(){var s=document.getElementById('study');"
                            "if(s)s.click();})()")
                _gtap_log("Return → Study Now clicked")
            except Exception as e:
                _gtap_log(f"study now: {e}")
        return

    key  = _KC_TO_KEY.get(kc)
    ease = _KC_TO_EASE.get(kc)
    if key is None:
        return
    _gtap_log(f"_send_key_to_anki kc={kc} key={key!r} ease={ease}")
    try:
        r   = getattr(mw, 'reviewer', None)
        web = getattr(r, 'web', None) or mw.web
        state = getattr(r, 'state', None) if r else None

        if kc == 42:  # Backslash — toggle coherence HUD
            _gtap_log("backslash hit → _toggle_coherence")
            hud._toggle_coherence()
            return

        elif kc == 53:  # Escape — undo last rating
            for m in ('undo', '_undo'):
                fn = getattr(mw, m, None)
                if fn:
                    fn()
                    _gtap_log(f"called mw.{m}()")
                    return

        elif kc == 49:  # Space — show answer or rate Good on answer side
            if r and getattr(r, 'card', None):
                if state == 'question':
                    for m in ('_showAnswer', 'show_answer', 'onEnterKey'):
                        fn = getattr(r, m, None)
                        if fn:
                            fn(); _gtap_log(f"called r.{m}()"); return
                elif state == 'answer':
                    for m in ('_answerCard', 'answer_card'):
                        fn = getattr(r, m, None)
                        if fn:
                            ease_val = getattr(r, '_defaultEase', lambda: 3)()
                            fn(ease_val); _gtap_log(f"called r.{m}({ease_val})"); return
            web.eval("if(typeof pycmd!=='undefined')pycmd('key: ');")

        elif ease is not None:  # Z/X/C/V — rate Again/Hard/Good/Easy
            if r and getattr(r, 'card', None) and state == 'answer':
                for m in ('_answerCard', 'answer_card'):
                    fn = getattr(r, m, None)
                    if fn:
                        fn(ease); _gtap_log(f"called r.{m}({ease})"); return
            # Card not yet revealed.
            elif r and getattr(r, 'card', None) and state == 'question':
                for m in ('_showAnswer', 'show_answer'):
                    fn = getattr(r, m, None)
                    if fn:
                        fn()
                        if reveal_first:
                            # Just flip the card; the next press rates.
                            _gtap_log("showed answer (reveal-first)"); return
                        QTimer.singleShot(50, lambda e=ease: _send_key_to_anki(
                            next(k for k, v in _KC_TO_EASE.items() if v == e)))
                        _gtap_log(f"showed answer, queued ease={ease}"); return

    except Exception as e:
        _gtap_log(f"_send_key_to_anki error: {e}")


def _practice_remote_pick(kc: int) -> bool:
    """If the current card is a Janki Practice question and remote mode is live, use
    face button kc (18/19/20/21 = A/B/C/D) to pick the matching answer choice in the
    webview — instead of grading. Returns True if it handled the press. Runs on the
    main thread, so it works while Anki is focused (unlike the normal forward gate)."""
    try:
        # (always on now: a face button on a Practice question picks an answer — the
        # highlighted one, or by position A/B/C/D. practice_remote_mode still gates
        # grading the back side with the face buttons.)
        r = getattr(mw, "reviewer", None)
        card = getattr(r, "card", None) if r else None
        if card is None or getattr(r, "state", None) != "question":
            return False
        nt = card.note_type() or {}
        if nt.get("name") != "Janki Practice":
            return False
        n = kc - 18                       # 18->0 (A) .. 21->3 (D)
        if n < 0 or n > 3:
            return False
        web = getattr(r, "web", None) or mw.web
        # A choice highlighted with the d-pad → any face button presses THAT one (like
        # Enter); with nothing highlighted, A/B/C/D pick by position as before.
        # the n-th answer showing on THIS card (jankiPickVisible exists only in remote
        # mode, and can be left over from an earlier card)
        web.eval("if(!(window.jankiPickHighlighted&&window.jankiPickHighlighted())){"
                 "if(!document.querySelector('.jp-answered')){"
                 "var v=[].filter.call(document.querySelectorAll('.jp-choice'),function(e){"
                 "return !e.classList.contains('jp-dropped')&&e.offsetParent!==null;});"
                 "var c=v[%d];if(c){if(c.__jpPick)c.__jpPick();else c.click();}}}" % n)
        _gtap_log(f"practice remote pick choice {n} (kc={kc})")
        return True
    except Exception as e:
        _gtap_log(f"practice remote pick: {e}")
        return False


def _practice_remote_grade(kc: int) -> bool:
    """If the current card is a Janki Practice card showing its ANSWER (back) side and
    remote mode is live, use face button kc (18/19/20/21 = A/B/C/D) to grade
    Again/Hard/Good/Easy (ease 1/2/3/4) — even while Anki is focused. Returns True if
    it handled the press. This is the second phase of the remote flow: front picks an
    answer, back grades the card, so the whole deck is driveable from the remote."""
    try:
        if not _cfg().get("practice_remote_mode", False):
            return False
        from ..integrations import gamepad
        if not gamepad.is_controller_connected():
            return False
        r = getattr(mw, "reviewer", None)
        card = getattr(r, "card", None) if r else None
        if card is None or getattr(r, "state", None) != "answer":
            return False
        nt = card.note_type() or {}
        if nt.get("name") != "Janki Practice":
            return False
        # Binary grading: the pick already decided the ease — ANY face button just
        # continues (grades with the stashed ease + advances) via the card's Continue.
        if _cfg().get("practice_binary_grade", True):
            web = getattr(r, "web", None) or mw.web
            # Shown without a pick (Space / Show Answer) the back returns before it
            # defines jankiContinue: ask Python straight away, as the bar's Continue
            # button does (_jp_resolve is latched per card, so this can't double up)
            web.eval("if(window.jankiContinue)window.jankiContinue();"
                     "else pycmd('jp-continue');")
            _gtap_log(f"practice remote continue (kc={kc})")
            return True
        ease = _KC_TO_EASE.get(kc)
        if ease is None:
            return False
        for m in ("_answerCard", "answer_card"):
            fn = getattr(r, m, None)
            if fn:
                fn(ease)
                _gtap_log(f"practice remote grade ease={ease} (kc={kc})")
                return True
        return False
    except Exception as e:
        _gtap_log(f"practice remote grade: {e}")
        return False


def _practice_or_rate(kc: int, fwd: bool) -> None:
    """Main-thread router for the four rating buttons. On a Janki Practice question
    (remote mode) a button PICKS the matching answer choice; on its answer side a
    button GRADES Again/Hard/Good/Easy — both even while Anki is focused. Otherwise
    fall back to the normal reveal-first forward — but only when the focus gate would
    have forwarded it, so ordinary cards behave exactly as before (no double-fire with
    Contanki while Anki is focused)."""
    # The remote is on the review screen's top pills / answer bar (review_nav): any face
    # button presses the selected one (Decks, Show Answer…) instead of picking/grading
    try:
        from ..integrations import review_nav
        if review_nav.remote_press():
            return
    except Exception as e:
        _gtap_log(f"review nav press: {e}")
    # an answer highlighted with the d-pad on a Practice question: any face button
    # presses it (remote mode or not)
    try:
        from ..features import practice_keys as _pk
        r = getattr(mw, "reviewer", None)
        if (_pk.pq_selected and r is not None and getattr(r, "state", None) == "question"
                and r.card is not None and _pk._is_practice(r.card)):
            _pk.pick_highlighted()
            from ..integrations import review_nav as _rn
            _rn.hold_contanki()
            _gtap_log(f"practice: face button kc={kc} → highlighted answer")
            return
    except Exception as e:
        _gtap_log(f"practice highlighted pick: {e}")
    if _practice_remote_pick(kc):
        return
    if _practice_remote_grade(kc):
        return
    if fwd:
        _send_key_to_anki(kc, reveal_first=True)
        # Anki focused = Contanki wasn't reading yet (gamepad.py): now that the press is
        # handled, keep the still-held button from reaching Contanki as a second press
        try:
            from ..util import state as _st
            if _st._anki_focused:
                from ..integrations import review_nav as _rn
                _rn.hold_contanki()
        except Exception:
            pass


def _adjust_caption_font(delta: int) -> None:
    """Shift+Tab + '='/'-' : grow/shrink the caption HUD font live, and persist
    it (matches the Caption tab's Font size slider, bounds 10–48). No-op unless
    the caption HUD is on screen."""
    if not hud._caption_visible():
        return
    cfg = _cfg_raw() or {}
    cur = max(8, int(cfg.get('caption_font_size', 20)))
    new = max(10, min(48, cur + delta))
    if new == cur:
        return
    cfg['caption_font_size'] = new
    mw.addonManager.writeConfig(__name__, cfg)
    _gtap_log(f"caption_font_size → {new}")
    if hud._coherence_hud and hud._coherence_hud.isVisible():
        # Live, animated resize (no full re-render → no typewriter replay, no
        # blank flash). Pass the old size so the window glide is predicted, not
        # measured mid-transition (which wobbled). Saved config keeps the next
        # card's render in sync.
        hud._coherence_hud.set_font_size(new, cur)


def ax_trusted() -> bool:
    """True if Anki has Accessibility permission (needed for the CGEventTap that
    powers the lockdown hold-to-exit)."""
    if sys.platform.startswith('win'):
        return True        # the Windows low-level hook needs no permission
    if sys.platform != 'darwin':
        return False
    try:
        import ctypes
        AX = ctypes.CDLL(
            '/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices')
        return bool(AX.AXIsProcessTrusted())
    except Exception:
        return False


def stop_key_tap() -> None:
    """Disable the CGEventTap and stop its CFRunLoop so the daemon thread exits
    cleanly at app quit, avoiding a callback firing during interpreter teardown."""
    global _key_tap_running
    if sys.platform.startswith('win'):
        try:
            from ..platform.win import hooks
            hooks.stop()
        except Exception:
            pass
        _key_tap_running = False
        return
    try:
        if _key_tap_port is not None and _cg is not None:
            _cg.CGEventTapEnable(_key_tap_port, False)
    except Exception:
        pass
    try:
        if _key_tap_runloop is not None and _cf is not None:
            _cf.CFRunLoopStop(_key_tap_runloop)
    except Exception:
        pass
    _key_tap_running = False


_ax_poll = None


def _explain_accessibility_when_ready() -> None:
    try:
        from ..system import stock_selfheal
        if (stock_selfheal.restart_pending or state.first_run()
                or not state.claim_prompt("accessibility")):
            # (first run: the Welcome setup covers this step itself)
            _start_key_tap._explained = False       # ask again next launch
            return
    except Exception:
        pass
    _explain_accessibility()


def _explain_accessibility() -> None:
    """Why Janki asks for Accessibility, shown before macOS's own dialog."""
    try:
        from aqt.qt import QMessageBox
        box = QMessageBox(mw)
        box.setWindowTitle("Janki")
        box.setText("Allow Janki's hotkeys to work in the background?")
        box.setInformativeText(
            "macOS will ask you to give Anki Accessibility access. Janki uses it so its "
            "shortcuts — Tab+Z / X / C / V to rate cards, Tab+\\ for the caption, "
            "show/hide Anki — work even while you're in another app, and so Lockdown's "
            "hold-Space exit always works.\n\n"
            "Janki only reacts to its own shortcut keys. Nothing you type is recorded, "
            "stored or sent anywhere.\n\n"
            "After you allow it in System Settings, the hotkeys turn on by themselves — "
            "no restart needed.")
        go = box.addButton("Continue", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Not now", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is go:
            _start_key_tap()               # now shows macOS's prompt + starts watching
        else:
            cfg = _cfg_raw()
            cfg["ax_prompt_declined"] = True
            mw.addonManager.writeConfig(__name__, cfg)
    except Exception as exc:
        log(f"accessibility explain: {exc}")


def _wait_for_accessibility() -> None:
    """After the Accessibility prompt, watch for the grant and start the key tap the
    moment it lands — no Anki restart needed (macOS applies the grant to the running
    process). Gives up quietly after 10 minutes."""
    global _ax_poll
    if _ax_poll is not None:
        return
    try:
        import time as _t
        t = QTimer(mw)
        t.setInterval(2000)
        start = _t.monotonic()

        def _tick():
            global _ax_poll
            if ax_trusted():
                t.stop()
                _ax_poll = None
                _gtap_log("Accessibility granted — starting key tap (no restart)")
                _start_key_tap()
                try:
                    from aqt.utils import tooltip
                    tooltip("Janki hotkeys are on.", period=2500)
                except Exception:
                    pass
            elif _t.monotonic() - start > 600:
                t.stop()
                _ax_poll = None
        t.timeout.connect(_tick)
        t.start()
        _ax_poll = t
    except Exception as exc:
        log(f"accessibility poll: {exc}")


def _start_key_tap() -> None:
    global _key_tap_running
    if _key_tap_running:
        return
    if sys.platform.startswith('win'):
        # Windows: WH_KEYBOARD_LL hook running the same state machine.
        try:
            from ..platform.win import hooks
            hooks.start()
            _key_tap_running = True
        except Exception as exc:
            log(f"win key hook: {exc}")
        return
    if sys.platform != 'darwin':
        return
    import ctypes, threading

    try:
        open(_GTAP_LOG, 'w').close()  # clear log on each start
        _gtap_log("_start_key_tap() called")
        CG = ctypes.CDLL('/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics')
        CF = ctypes.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
        AX = ctypes.CDLL('/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices')

        trusted = bool(AX.AXIsProcessTrusted())
        _gtap_log(f"AXTrusted={trusted}")

        if not trusted and not getattr(_start_key_tap, "_explained", False):
            # Explain first, then show macOS's own prompt (asked once; "Not now" is
            # remembered — Settings → Hotkeys can ask again).
            _start_key_tap._explained = True
            if _cfg().get("ax_prompt_declined", False):
                return
            # Don't stack this on the glass setup: wait until the glass has loaded
            # (confirmed stable ~4 s in), and skip this launch entirely if a glass
            # restart is still pending — it'll ask on the next (glass) launch.
            QTimer.singleShot(5500, _explain_accessibility_when_ready)
            return

        if not trusted:
            # Trigger the system prompt — this adds Anki to the Accessibility list
            # and shows the "allow access" dialog automatically.
            try:
                msg, cls = _bridge()
                key = msg(c_void_p, cls("NSString"), b"stringWithUTF8String:",
                          (c_char_p,), (b"AXTrustedCheckOptionPrompt",))
                val = msg(c_void_p, cls("NSNumber"), b"numberWithBool:",
                          (c_bool,), (True,))
                opts = msg(c_void_p, cls("NSDictionary"),
                           b"dictionaryWithObject:forKey:",
                           (c_void_p, c_void_p), (val, key))
                AX.AXIsProcessTrustedWithOptions.restype = c_bool
                AX.AXIsProcessTrustedWithOptions.argtypes = [c_void_p]
                AX.AXIsProcessTrustedWithOptions(opts)
            except Exception as _pe:
                log(f"accessibility prompt failed: {_pe}")
                from aqt.utils import showInfo
                QTimer.singleShot(0, lambda: showInfo(
                    "Janki: global hotkeys require Accessibility permission.\n\n"
                    "Grant access in:\n"
                    "System Settings → Privacy & Security → Accessibility → Anki"
                ))
            _wait_for_accessibility()
            return

        # All CF/CG functions that return opaque pointers must have restype=c_void_p
        # or ctypes will truncate the 64-bit return value to a 32-bit signed int,
        # producing an invalid 0xffffffff... address that crashes CoreFoundation's
        # PAC signature check (__CFCheckCFInfoPACSignature).
        CG.CGEventTapCreate.restype = ctypes.c_void_p
        CG.CGEventTapEnable.argtypes = [ctypes.c_void_p, ctypes.c_bool]
        CG.CGEventGetIntegerValueField.restype = ctypes.c_int64
        CG.CGEventGetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        CG.CGEventGetFlags.restype = ctypes.c_uint64
        CG.CGEventGetFlags.argtypes = [ctypes.c_void_p]
        CF.CFMachPortCreateRunLoopSource.restype = ctypes.c_void_p
        CF.CFMachPortCreateRunLoopSource.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long]
        CF.CFRunLoopGetCurrent.restype = ctypes.c_void_p
        CF.CFRunLoopAddSource.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        CF.CFRunLoopStop.argtypes = [ctypes.c_void_p]
        global _cg, _cf
        _cg, _cf = CG, CF        # kept for stop_key_tap()
        CG.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
        CG.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
        # kCFRunLoopDefaultMode is a CFStringRef global exported from CF.
        # We need its value (the pointer it holds), not its address.
        kCFRunLoopDefaultMode = ctypes.c_void_p.in_dll(CF, 'kCFRunLoopDefaultMode').value

        CBACK = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.c_void_p,
        )

        def _cb(proxy, etype, event, refcon):
            global _tab_held, _tab_used_combo, _swallow_space_until_up
            global _lk_bt_held, _lk_del_held
            # etype: 10 = kCGEventKeyDown, 11 = kCGEventKeyUp
            kc = CG.CGEventGetIntegerValueField(event, 9)  # kCGKeyboardEventKeycode
            # Cmd+Opt+A (keycode 0 = 'A') → toggle the main Anki window: show it from
            # anywhere, or hide it (back to the previous app) if Anki is frontmost. Handled
            # before the global-keys gate so it works whenever the tap is running; consumed
            # so it doesn't type an 'a' in the other app.
            if etype == 10 and kc == _hk.toggle_kc:
                fl = CG.CGEventGetFlags(event)
                if (fl & _hk.MOD_MASK) == _hk.toggle_flags:   # e.g. Command + Option
                    _key_bridge.toggle_window.emit()
                    return None
            # Lockdown hold-to-exit: watch Space regardless of the global-keys
            # setting (the tap is started when locking). Never swallow a plain tap
            # so normal reviewing still works; only eat Space once the hold has
            # committed, so escaping doesn't flip the card underneath.
            if state._lockdown_on and kc == 49:
                _key_bridge.lockdown_space.emit(etype == 10)
                return None if state._lockdown_hold_committed else event
            # Very-strict pre-close warning: Space(49)/Return(36)/Enter(76) skip
            # the countdown, Escape(53) cancels. Routed through the tap because the
            # deck-browser webview eats plain Space/Enter before Qt shortcuts.
            if state._lockdown_warn and kc in (49, 36, 76, 53):
                if etype == 10:
                    _key_bridge.lockdown_warn.emit(kc != 53)
                return None
            # Lockdown backtick(50)+Delete(51) chord: engage lockdown when
            # unlocked, or (while locked) contribute to the hold-to-exit. Backtick
            # passes through so it still types; Delete is swallowed only while it's
            # part of the chord so it never deletes a card/note.
            if kc == _hk.chord_kc1:
                _lk_bt_held = (etype == 10)
                _lk_eval_chord()
                # A lone backtick still types; swallow it only while Delete is
                # co-held (chord active) so a held chord doesn't spew backticks.
                return None if _lk_del_held else event
            if kc == _hk.chord_kc2:
                if etype == 10:      # keydown
                    if _lk_bt_held:
                        _lk_del_held = True
                        _lk_eval_chord()
                        return None  # consume — it's the chord, not a delete
                else:                # keyup
                    if _lk_del_held:
                        _lk_del_held = False
                        _lk_eval_chord()
                        return None  # consume the matching keyup
                return event
            if not _key_tap_enabled:
                return event
            # After a hold-Space break skip, the Space is often still held when the
            # break ends — eat every Space event until it's released so it doesn't
            # leak to the reviewer (which would flip the just-revealed card).
            if kc == 49 and _swallowing_space():
                if etype == 11:  # keyup — the hold is over
                    _swallow_space_until_up = False
                return None  # consumed
            # Pomodoro break: Space drives the hold-to-skip bypass. But only read a
            # PLAIN Space when Anki is the focused app — otherwise Space typed in
            # another app must pass through. Tab+Space is the explicit override that
            # works even when Anki is unfocused.
            if state._pomo_on_break and kc == 49:
                if _tab_held:
                    _tab_used_combo = True   # so releasing Tab doesn't re-post a lone Tab
                    _key_bridge.pomo_space.emit(etype == 10)
                    return None  # consumed (override)
                if state._anki_focused and state._mw_active:
                    _key_bridge.pomo_space.emit(etype == 10)
                    return None  # consumed (focused on the main window)
                return event     # unfocused plain Space → let the focused app have it
            # The chord key (Tab by default) and the keys pressed with it are
            # user-adjustable (Settings → Hotkeys): translate the pressed key to the
            # DEFAULT key code its action uses, so the handlers stay unchanged.
            if etype == 10:  # keydown
                if kc == _hk.leader_kc:
                    _tab_held = True
                    _tab_used_combo = False
                    return None  # suppress Tab keydown while tracking
                canon = _hk.tab_map.get(kc) if _tab_held else None
                if canon in _hk.shift_kcs:
                    # Only claim '='/'-' when Shift is also held, so it's an
                    # explicit Shift+Tab combo and doesn't eat plain Tab+=/-.
                    if CG.CGEventGetFlags(event) & 0x20000:  # kCGEventFlagMaskShift
                        _tab_used_combo = True
                        _key_bridge.send_key.emit(canon)
                        return None  # consume Shift+Tab+=/-
                elif canon == 15:   # Tab+R → toggle the reworded view
                    _tab_used_combo = True
                    _key_bridge.reword_toggle.emit()
                    return None
                elif canon in _GLOBAL_KC:
                    _tab_used_combo = True
                    _key_bridge.send_key.emit(canon)
                    return None  # consume combo key
            elif etype == 11:  # keyup
                # the key-up of a chord key: swallow it too, so Anki never sees a
                # stray F (its "create filtered deck" shortcut) etc.
                if _tab_held and kc != _hk.leader_kc and _hk.tab_map.get(kc) is not None:
                    return None
                if kc == _hk.leader_kc:
                    was_combo = _tab_used_combo
                    _tab_held = False
                    _tab_used_combo = False
                    if not was_combo:
                        # Tab pressed alone — re-inject at kCGAnnotatedSessionEventTap (2)
                        # so our own session-level tap does NOT see it again (no loop).
                        CG.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
                        lk = _hk.leader_kc
                        down = CG.CGEventCreateKeyboardEvent(None, ctypes.c_uint16(lk), True)
                        up = CG.CGEventCreateKeyboardEvent(None, ctypes.c_uint16(lk), False)
                        if down:
                            CG.CGEventPost(2, down)  # kCGAnnotatedSessionEventTap
                        if up:
                            CG.CGEventPost(2, up)
                    return None  # always suppress Tab keyup (we re-posted if needed)
            return event

        cb_ref = CBACK(_cb)
        _start_key_tap._cb = cb_ref   # keep alive

        def _run():
            # kCGEventKeyDown(10) | kCGEventKeyUp(11). The 8bitdo remote is a
            # gamepad (read by Contanki via the Gamepad API), not a keyboard, so it
            # never reaches this tap — its focus-independent handling lives in the
            # GameController poller below. This tap still serves the Tab+combos.
            mask = ctypes.c_uint64((1 << 10) | (1 << 11))
            port = CG.CGEventTapCreate(1, 0, 0, mask, cb_ref, None)
            _gtap_log(f"tap port={'OK' if port else 'NULL'}")
            if not port:
                return
            src = CF.CFMachPortCreateRunLoopSource(None, port, 0)
            if not src:
                return
            CG.CGEventTapEnable(port, True)
            global _key_tap_port, _key_tap_runloop
            _key_tap_port = port
            _key_tap_runloop = CF.CFRunLoopGetCurrent()
            CF.CFRunLoopAddSource(_key_tap_runloop, src, kCFRunLoopDefaultMode)
            CF.CFRunLoopRun()

        threading.Thread(target=_run, daemon=True).start()
        _key_tap_running = True
        # Tear the tap down cleanly when the app quits, BEFORE Python finalizes —
        # so its C callback can't fire into a half-destroyed interpreter (SIGBUS).
        try:
            from aqt.qt import QApplication
            app = QApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(stop_key_tap)
        except Exception:
            pass
    except Exception as exc:
        _gtap_log(f"EXCEPTION: {exc}")
        log(f"key tap: {exc}")


def _apply_global_keys(on: bool) -> None:
    global _key_tap_enabled
    _key_tap_enabled = on
    _gtap_log(f"_apply_global_keys(on={on})")
    if on:
        _start_key_tap()
