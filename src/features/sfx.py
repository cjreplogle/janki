"""Janki UI sound effects (Settings → Appearance → Sounds).

Short original sounds (assets/sounds, made by tools/make_sfx.py) for keyboard/remote
navigation and reviewing. Played with QSoundEffect (low latency, preloaded). Volume
0 = off; navigation and review sounds can be switched off separately."""
import os
import sys

from aqt import gui_hooks, mw

from ..util.config import _cfg, log

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
_DIR = os.path.join(_ROOT, "assets", "sounds")
BANKS = ["mallet", "chime", "soft", "retro", "custom"]
CUSTOM_DIR = os.path.join(_ROOT, "user_files", "sounds")


def _bank():
    b = str(_cfg().get("sfx_bank", "mallet"))
    return b if b in BANKS else "mallet"


def _path(name):
    """This sound's file in the chosen set; Custom falls back to Mallet per sound."""
    b = _bank()
    if b == "custom":
        p = os.path.join(CUSTOM_DIR, name + ".wav")
        if os.path.isfile(p):
            return p
        b = "mallet"
    return os.path.join(_DIR, b, name + ".wav")
NAV = {"move", "select", "back", "open", "fold", "unfold", "page", "settings", "stats",
       "practice", "calendar", "sync", "tray", "lectures", "loaded", "close", "caption_in",
       "caption_out", "lockdown", "tab", "rephrase_on", "rephrase_off",
       "exit"}
REVIEW = {"reveal", "again", "hard", "good", "easy", "right", "wrong", "timeup"}
_fx = {}


# Types for the tray's right-click levels (key, label, preview sound).
CATS = (("nav", "Navigation", "select"), ("review", "Reviews", "good"),
        ("practice", "Practice", "right"), ("timer", "Timer", "timeup"))


def _cat(name):
    if name in ("right", "wrong"):
        return "practice"
    if name == "timeup":
        return "timer"
    return "review" if name in REVIEW else "nav"


def _cat_gain(c, name):
    """Per-type level (tray volume → right-click), see CATS."""
    try:
        return float((c.get("sfx_cat_gain") or {}).get(_cat(name), 100)) / 100.0
    except Exception:
        return 1.0
# Played on every card while studying — kept at half level so they don't wear.
_IN_REVIEW_SOFT = {"reveal", "again", "hard", "good", "easy"}


def _effect(name):
    path = _path(name)
    fx = _fx.get(path)
    if fx is None:
        try:
            from aqt.qt import QUrl
            from PyQt6.QtMultimedia import QSoundEffect
            fx = QSoundEffect(mw)
            fx.setSource(QUrl.fromLocalFile(path))
            _fx[path] = fx
        except Exception as e:
            log("sfx %s: %s" % (name, e))
            _fx[path] = False
            return None
    return fx or None


_last = {"name": None, "t": 0.0}


def play(name, force=False):
    # the same sound twice within 80 ms is one event reaching us twice — play it once
    import time as _t
    now = _t.monotonic()
    if name == _last["name"] and now - _last["t"] < 0.08:
        return
    _last["name"], _last["t"] = name, now
    c = _cfg()
    vol = int(c.get("sfx_volume", 0))          # off unless turned up
    if (vol <= 0 or c.get("sfx_muted", False)) and not force:
        return
    if not force:
        if name in (c.get("sfx_disabled") or []):    # switched off individually
            return
        if name in NAV and not c.get("sfx_nav", True):
            return
        if name in REVIEW and not c.get("sfx_review", True):
            return
    if sys.platform.startswith("win"):
        _play_windows(name, c, vol, force)
        return
    if not force and name in _REVIEW_WEB and _bank() != "custom" and mw.state == "review":
        # in the reviewer's page (Web Audio): QSoundEffect.play() held Anki's main thread
        # for ~300 ms on every reveal and rating, so each flip waited for its own sound
        try:
            mw.reviewer.web.eval("if(!(window.__jkPlay&&window.__jkPlay(%r)))pycmd('janki:sfxq:%s');"
                                 % (name, name))
            return
        except Exception:
            pass
    _play_qt(name, c, vol, force)


_REVIEW_WEB = ("reveal", "again", "hard", "good", "easy", "move")   # move: arrowing Practice answers (practice_keys) — without it each move went to Python and froze the redraw ~0.4 s


def _reviewer_player(web_content, context):
    """The reviewer page gets its own Web Audio player for the review sounds."""
    try:
        from aqt.reviewer import Reviewer
        if isinstance(context, Reviewer):
            web_content.head += web_player(_REVIEW_WEB)
    except Exception as e:
        log("sfx reviewer player: %s" % e)


def _play_qt(name, c, vol, force=False):
    fx = _effect(name)
    if fx is None:
        return
    try:
        gain = float((c.get("sfx_gain") or {}).get(name, 100)) / 100.0   # per-sound level
        gain *= _cat_gain(c, name)                                       # × its type
        if not force and name in _IN_REVIEW_SOFT:
            gain *= 0.5                         # card-by-card sounds sit well back
        fx.setVolume(max(0.0, min(1.0, (vol if vol > 0 else 30) / 100.0 * gain)))
        fx.play()
    except Exception as e:
        log("sfx play: %s" % e)


def _level(c, name):
    """Final 0–1 volume for a sound, or None if it wouldn't play (same rules as play)."""
    vol = int(c.get("sfx_volume", 0))
    if vol <= 0 or c.get("sfx_muted", False):
        return None
    if name in (c.get("sfx_disabled") or []):
        return None
    if name in NAV and not c.get("sfx_nav", True):
        return None
    if name in REVIEW and not c.get("sfx_review", True):
        return None
    try:
        gain = float((c.get("sfx_gain") or {}).get(name, 100)) / 100.0
    except Exception:
        gain = 1.0
    gain *= _cat_gain(c, name)
    if name in _IN_REVIEW_SOFT:
        gain *= 0.5
    return max(0.0, min(1.0, vol / 100.0 * gain))


def web_player(names=("move", "select", "back", "open", "fold", "unfold", "page")) -> str:
    """A tiny in-page player for navigation sounds (Web Audio), so a key press's sound
    starts inside the page instead of a round trip to Python's QSoundEffect on Anki's
    main thread — that round trip held up the redraw, so arrowing through decks
    lagged only with sounds on. window.__jkPlay(name) returns false when it can't
    (custom sound set, sounds off, not loaded) and the caller falls back to pycmd."""
    import json
    c = _cfg()
    if _bank() == "custom" or sys.platform.startswith("win"):
        return ""
    cfg = {}
    for n in names:
        lv = _level(c, n)
        if lv is None:
            cfg[n] = None
        elif os.path.isfile(_path(n)):
            cfg[n] = {"u": "/_addons/%s/assets/sounds/%s/%s.wav"
                           % (mw.addonManager.addonFromModule(__name__), _bank(), n),
                      "v": round(lv, 3)}
    return ("<script>(function(){var C=%s,ctx=null,buf={},last={};\n"
            "function ac(){if(!ctx){try{ctx=new (window.AudioContext||window.webkitAudioContext)();}catch(e){}}return ctx;}\n"
            "function load(n){var c=C[n];if(!c||buf[n]||!ac())return;buf[n]='…';\n"
            " fetch(c.u).then(function(r){return r.arrayBuffer();}).then(function(a){return ctx.decodeAudioData(a);})\n"
            " .then(function(b){buf[n]=b;}).catch(function(){delete buf[n];});}\n"
            # Load at once (it used to wait 0.4 s): a remote press right after a page
            # switch found nothing loaded and fell back to Python's QSoundEffect, which
            # played the first sound much louder than the page's own. A sound asked for
            # while it's still loading now waits for it (≤ 0.6 s) instead.
            "Object.keys(C).forEach(load);\n"
            "var waitT={};\n"
            "window.__jkPlay=function(n){if(!(n in C))return false;var c=C[n];if(!c)return true;\n"
            " var b=buf[n];if(b==='…'&&ctx){var t0=performance.now();if(waitT[n])return true;\n"
            "  waitT[n]=setInterval(function(){if(buf[n]&&buf[n]!=='…'){clearInterval(waitT[n]);waitT[n]=0;\n"
            "   if(performance.now()-t0<600)window.__jkPlay(n);}else if(!buf[n]||performance.now()-t0>600){\n"
            "   clearInterval(waitT[n]);waitT[n]=0;}},15);return true;}\n"
            " if(!b||b==='…'||!ac())return false;\n"
            " var t=performance.now();if(last[n]&&t-last[n]<80)return true;last[n]=t;\n"
            " try{if(ctx.state==='suspended')ctx.resume();var s=ctx.createBufferSource(),g=ctx.createGain();\n"
            "  s.buffer=b;g.gain.value=c.v;s.connect(g);g.connect(ctx.destination);s.start();return true;}\n"
            " catch(e){return false;}};})();</script>\n" % json.dumps(cfg))


def loaded():
    """A file finished importing / loading successfully."""
    play("loaded")


# Windows: Qt's QSoundEffect stayed silent on some setups (Parallels VMs, some
# PCs) while the exit sound — played by Windows itself — worked. So Windows always
# uses the system player (winsound, async). It has no volume control, so each sound
# is played from a copy pre-scaled to the current level (cached per level).
_scaled_dir = None


def _scaled_copy(path, gain):
    global _scaled_dir
    import tempfile, wave, struct
    gain = max(0.0, min(1.0, gain))
    step = int(round(gain * 20))                 # 5 % steps → few cached files
    if step <= 0:
        return None
    if _scaled_dir is None:
        _scaled_dir = tempfile.mkdtemp(prefix="janki_sfx_")
    out = os.path.join(_scaled_dir, "%s_%02d.wav" % (
        os.path.splitext(os.path.basename(path))[0] + "_" + str(abs(hash(path)) % 9999), step))
    if os.path.isfile(out):
        return out
    try:
        with wave.open(path, "rb") as r:
            params = r.getparams()
            frames = r.readframes(r.getnframes())
        n = len(frames) // 2
        g = step / 20.0
        vals = struct.unpack("<%dh" % n, frames)
        scaled = struct.pack("<%dh" % n, *(int(v * g) for v in vals))
        with wave.open(out, "wb") as w:
            w.setparams(params)
            w.writeframes(scaled)
        return out
    except Exception as e:
        log("sfx scale: %s" % e)
        return path


def _play_windows(name, c, vol, force):
    try:
        import winsound
        path = _path(name)
        if not os.path.isfile(path):
            return
        gain = float((c.get("sfx_gain") or {}).get(name, 100)) / 100.0
        gain *= _cat_gain(c, name)
        if not force and name in _IN_REVIEW_SOFT:
            gain *= 0.5
        level = (vol if vol > 0 else 30) / 100.0 * gain
        f = _scaled_copy(path, level)
        if f:
            winsound.PlaySound(f, winsound.SND_FILENAME | winsound.SND_ASYNC
                               | winsound.SND_NODEFAULT)
    except Exception as e:
        log("sfx win: %s" % e)


def preload():
    """Warm the sound effects a few at a time across event-loop turns. All ~30 in one go
    (each a QSoundEffect + a config read from disk) froze the window ~0.3 s just after
    launch."""
    if sys.platform.startswith("win"):
        # Windows plays through winsound (below), never QSoundEffect — and merely
        # importing QtMultimedia popped a "Bad Image" error on some installs (the ARM64
        # Anki build in a Parallels VM: 0xc000007b)
        return
    from aqt.qt import QTimer
    names = sorted(NAV | REVIEW)

    def step():
        for _ in range(3):
            if not names:
                return
            try:
                _effect(names.pop())
            except Exception:
                pass
        QTimer.singleShot(40, step)

    step()


def _is_practice(card):
    try:
        from ..integrations import qbank
        return card.note().note_type()["name"] == qbank._MODEL_NAME
    except Exception:
        return False


_easy_streak = 0


def _arpeggio(n):
    """Easy streaks climb the rating notes (C–E–G–C): the last n of them, quickly."""
    from aqt.qt import QTimer
    notes = ["again", "hard", "good", "easy"][-n:]
    for i, name in enumerate(notes):
        QTimer.singleShot(i * 55, lambda nm=name: play(nm))


def _on_answer(reviewer, card, ease):
    global _easy_streak
    if _is_practice(card):
        return                                  # the pick already played right/wrong
    ease = int(ease)
    if ease == 4:
        _easy_streak += 1
        if _easy_streak >= 2:
            _arpeggio(min(4, _easy_streak))     # 2 → G C, 3 → E G C, 4+ → C E G C
            return
    else:
        _easy_streak = 0
    play({1: "again", 2: "hard", 3: "good", 4: "easy"}.get(ease, "good"))


def _on_show_answer(card):
    if not _is_practice(card):
        play("reveal")


def on_js_message(handled, message, context):
    if isinstance(message, str) and message.startswith("janki:sfxq:"):
        # the page couldn't play it (not loaded yet): Qt's player, as before
        c = _cfg()
        _play_qt(message.split(":", 2)[2], c, int(c.get("sfx_volume", 0)))
        return (True, None)
    if isinstance(message, str) and message.startswith("janki:sfx:"):
        play(message.split(":", 2)[2])
        return (True, None)
    return handled


_exit_played = False


def play_on_exit():
    """Quitting: Anki is gone within milliseconds, which would cut a QSoundEffect off —
    so hand the exit sound to the system player, which outlives the app. Played once:
    the red X plays it the moment it's pressed, and aboutToQuit (seconds later, after
    the profile closes) is the fallback for other ways out."""
    global _exit_played
    if _exit_played:
        return
    _exit_played = True
    c = _cfg()
    vol = int(c.get("sfx_volume", 0))
    if vol <= 0 or c.get("sfx_muted") or not c.get("sfx_nav", True) \
            or "exit" in (c.get("sfx_disabled") or []):
        return
    path = _path("exit")
    if not os.path.isfile(path):
        return
    gain = vol / 100.0 * float((c.get("sfx_gain") or {}).get("exit", 100)) / 100.0
    try:
        import subprocess, sys
        if sys.platform == "darwin":
            subprocess.Popen(["/usr/bin/afplay", "-v", "%.2f" % max(0.0, min(1.0, gain)), path],
                             start_new_session=True, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        elif sys.platform.startswith("win"):
            ps = ("(New-Object Media.SoundPlayer '%s').PlaySync()" % path.replace("'", "''"))
            subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden",
                              "-Command", ps], creationflags=0x08000000)   # no window
    except Exception as e:
        log("sfx exit: %s" % e)


def _reap_orphan_mpv():
    """Anki's audio player (anki_audio/mpv) outlives Anki when it's killed or relaunched
    hard; each launch then leaves one more idle mpv behind (41 of them = ~300 MB were
    found). Ends mpv processes from this Anki whose parent is gone (ppid 1)."""
    if sys.platform != "darwin":
        return
    import subprocess
    import threading

    def run():
        try:
            out = subprocess.run(["ps", "-axo", "pid=,ppid=,comm="], capture_output=True,
                                 text=True, timeout=5).stdout
            n = 0
            for ln in out.splitlines():
                parts = ln.split(None, 2)
                if len(parts) == 3 and parts[1] == "1" and parts[2].endswith("anki_audio/mpv"):
                    try:
                        os.kill(int(parts[0]), 15)
                        n += 1
                    except Exception:
                        pass
            if n:
                log("ended %d orphaned mpv process(es)" % n)
        except Exception as e:
            log("mpv reap: %s" % e)
    threading.Thread(target=run, daemon=True).start()


def install():
    gui_hooks.reviewer_did_answer_card.append(_on_answer)
    gui_hooks.reviewer_did_show_answer.append(_on_show_answer)   # a subtle slide
    gui_hooks.webview_did_receive_js_message.append(on_js_message)
    gui_hooks.webview_will_set_content.append(_reviewer_player)
    try:                                        # a sync you start yourself (not auto)
        orig = mw.on_sync_button_clicked
        if not getattr(orig, "_jk_sfx", False):
            def _sync_clicked(*a, **k):
                play("sync")
                return orig(*a, **k)
            _sync_clicked._jk_sfx = True
            mw.on_sync_button_clicked = _sync_clicked
    except Exception:
        pass
    try:
        mw.app.aboutToQuit.connect(play_on_exit)
    except Exception:
        pass
    try:    # the red X plays the exit sound on press (hook is shared with the tray)
        from ..system import tray
        tray._install_close_hook()
    except Exception:
        pass
    try:
        from aqt.qt import QTimer
        gui_hooks.profile_did_open.append(lambda: QTimer.singleShot(3000, preload))
        gui_hooks.profile_did_open.append(lambda: QTimer.singleShot(8000, _reap_orphan_mpv))
    except Exception:
        pass
