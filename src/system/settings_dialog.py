"""The GlassSettings dialog and its opener."""

import os
import re
import sys
from aqt import mw
from aqt.qt import QCheckBox, QColor, QColorDialog, QDialog, QFileDialog, QHBoxLayout, QLabel, QPushButton, QSlider, QSpinBox, Qt, QVBoxLayout
from aqt.utils import tooltip

from ..util.config import log, _cfg, _cfg_raw, SAFE
from ..features import card_timer, focus, pomodoro, reword
from ..user import glass, hud, css
from . import tray
from ..util import diagnostics, keytap
from ..integrations import gamepad
from ..integrations import amboss, mobilecards, qbank
from . import stock_selfheal, updater

class GlassSettings(QDialog):
    """macOS-Terminal-style controls: background color, opacity, blur radius."""

    def _fade_close(self):
        """Close with a short fade instead of vanishing (the shortcut toggle)."""
        if getattr(self, "_jk_fading_out", False):
            return
        self._jk_fading_out = True
        try:
            from ..user import glass
            glass._fade_window(self, self.windowOpacity(), 0.0, 160, then=self.close)
        except Exception:
            self.close()

    def _close_only(self):
        """macOS: Settings shows just the close button. Re-asserted on every show /
        activation — a child dialog (the .jank builder) brought the minimise and
        zoom/fullscreen buttons back over the General tab."""
        if sys.platform != "darwin":
            return
        try:
            from ..user import glass as _g
            _g.hide_titlebar_extras(self)
        except Exception:
            pass
        self._align_tabs_to_close_button()

    def _align_tabs_to_close_button(self):
        """Content runs up under the titlebar, so the top tab row is meant to sit level
        with the close button. A fixed margin left it jammed against the top edge on Macs
        whose titlebar (or font) is taller: centre it on the button as measured."""
        if not getattr(self, "_jk_expanded", False) or getattr(self, "_jk_lay", None) is None:
            return
        try:
            from ..user import glass as _g
            cy = _g.close_button_center_y(self)
            tb = self._tabs.tabBar()
            if cy is None or tb.height() <= 0:
                return
            top = int(round(max(6.0, min(40.0, cy - tb.height() / 2.0))))
            m = self._jk_lay.contentsMargins()
            if m.top() != top:
                self._jk_lay.setContentsMargins(m.left(), top, m.right(), m.bottom())
        except Exception:
            pass

    def showEvent(self, ev):
        super().showEvent(ev)
        from aqt.qt import QTimer as _T
        _T.singleShot(0, self._close_only)

    def changeEvent(self, ev):
        super().changeEvent(ev)
        try:
            from aqt.qt import QEvent as _E, QTimer as _T
            if ev.type() == _E.Type.ActivationChange and self.isActiveWindow():
                _T.singleShot(0, self._close_only)
        except Exception:
            pass

    def __init__(self):
        super().__init__(mw)
        self.setWindowTitle("Janki")
        # The Settings shortcuts (⌘S / ⌘⌥S, or whatever they're rebound to) close it
        # again when pressed inside the window — a toggle.
        try:
            from aqt.qt import QShortcut, QKeySequence, QWidget
            from ..util import hotkeys as _hk
            self._jk_close_scs = []
            for _aid in ("settings_alt", "settings"):
                _seq = _hk.binding(_aid).get("seq")
                if _seq:
                    _sc = QShortcut(QKeySequence(_seq), self)
                    _sc.activated.connect(
                        lambda: None if QWidget.keyboardGrabber() else self._fade_close())
                    self._jk_close_scs.append(_sc)
        except Exception as _e:
            log("settings close shortcut: %s" % _e)
        self._jk_win_frameless = True            # Windows: Mac-like, no title bar
        try:
            from ..user import glass
            glass.glass_dialog(self)             # frost like the main window (macOS)
        except Exception:
            pass
        if getattr(self, "_jk_base_qss", None) is None:
            # No glass on this machine (glass off, or Anki without Janki's glass patch):
            # the tab layout still matches — centred rows, the same spacing, a soft pill
            # for the selected tab — instead of Qt's packed default tabs.
            self.setStyleSheet((self.styleSheet() or "") + (
                "QTabWidget::tab-bar { alignment: center; }"
                "QTabBar::tab { background: transparent; color: palette(text); padding: 4px 12px;"
                " margin: 0 2px 6px 2px; border-radius: 6px; border: none; }"
                "QTabBar::tab:hover { background: rgba(128,128,128,0.14); }"
                "QTabBar::tab:selected { background: rgba(128,128,128,0.26); }"
                "QTabWidget::pane { border: 1px solid rgba(128,128,128,0.25); border-radius: 10px;"
                " top: -1px; padding: 0; }"))
        try:
            from ..user import css as _css
            _css.apply_widget_ui_font(self)      # use the chosen Interface font here too
        except Exception:
            pass
        self.cfg = _cfg_raw()
        self.cfg.setdefault("tint_mode", "custom")
        lay = QVBoxLayout(self)
        # Tight top: with the content extended under the titlebar the top tab row sits
        # level with the close button; otherwise just drop Qt's default top margin.
        _m = lay.contentsMargins()
        lay.setContentsMargins(_m.left(), 6 if getattr(self, "_jk_expanded", False) else 12,   # title bar above: room under it
                               _m.right(), _m.bottom())
        self._jk_lay = lay

        # On non-macOS the native visual features cleanly no-op (guarded). The
        # cross-platform features still run. Warn up front so the mac-only controls
        # below don't confuse Windows/Linux users.
        if sys.platform.startswith("win"):
            _warn = QLabel(
                "ℹ️  Janki on Windows: glass uses Windows' own Acrylic/Mica backdrop, "
                "hotkeys use Ctrl/Alt (show/hide Anki is Ctrl+Alt+A, lockdown Ctrl+Alt+L). "
                "Not available here: building banks from .pptx slides and generating "
                "rephrasings (both need macOS) — .qb and .rp files made on a Mac import "
                "fine. Lockdown can't block Ctrl+Alt+Del."
            )
            _warn.setWordWrap(True)
            _warn.setStyleSheet(
                "QLabel { background: rgba(80,140,255,0.12); color: #9cbcf3; "
                "border: 1px solid rgba(80,140,255,0.4); border-radius: 6px; "
                "padding: 8px 10px; }"
            )
            self._win_note = _warn          # placed under the tabs (below)
        elif sys.platform != "darwin":
            _warn = QLabel(
                "ℹ️  On this platform Janki runs its cross-platform features — "
                "today's-lectures import, card zoom (Ctrl +/−), the text-reveal "
                "animation, dark-text rescue, deck stats, and close-to-tray. The "
                "macOS-only visuals (glass/transparency, caption HUD, Pomodoro, "
                "card-timer flares, AMBOSS frost, global hotkeys, controller) are "
                "turned off here."
            )
            _warn.setWordWrap(True)
            _warn.setStyleSheet(
                "QLabel { background: rgba(255,176,32,0.15); color: #b26a00; "
                "border: 1px solid rgba(255,176,32,0.55); border-radius: 6px; "
                "padding: 8px 10px; }"
            )
            lay.addWidget(_warn)

        # Tabbed panels. Focus and Lectures are NESTED tab groups; the section
        # builders below append to the appropriate page layout.
        from aqt.qt import (QTabWidget, QWidget, QComboBox, QGridLayout,
                            QPushButton, QButtonGroup)
        tabs = QTabWidget()
        self._tabs = tabs
        # Appearance → subtabs: Window (glass / photo / OLED), Text (interface + mobile card
        # font, text animation) and Mobile (theming for AnkiMobile/AnkiDroid cards).
        app_page = QWidget(); _app_outer = QVBoxLayout(app_page)
        _app_outer.setContentsMargins(6, 6, 6, 6)   # modest space above the subtabs
        app_tabs = QTabWidget(); _app_outer.addWidget(app_tabs)
        # Bottom-right: one switch that drops the heavy visuals (blur, text/hover
        # animations, card fade) while keeping every feature working.
        _na_row = QHBoxLayout(); _na_row.addStretch(1)
        self._no_anim = QPushButton("Disable animations")
        self._no_anim.setCheckable(True)
        self._no_anim.setObjectName("jkNoAnim")
        # Red while on, so it's obvious the visuals are switched off.
        self._no_anim.setStyleSheet(
            "QPushButton#jkNoAnim:checked{background:#c0392b;color:white;"
            "border:1px solid #e74c3c;border-radius:6px;padding:4px 12px;}")
        self._no_anim.setToolTip(
            "Faster on slow machines: turns off glass blur, text typing, hover motion and "
            "the card fade. Your other settings are kept and come back when unchecked.")
        self._no_anim.setChecked(bool(self.cfg.get("disable_animations", False)))

        def _on_no_anim(_s):
            self.cfg["disable_animations"] = bool(self._no_anim.isChecked())
            mw.addonManager.writeConfig(__name__, self.cfg)
            try:
                glass._apply_window_blur(_cfg().get("blur_radius", 20))
            except Exception:
                pass
            try:
                glass._reload_all_webviews()
            except Exception:
                pass
        self._no_anim.toggled.connect(_on_no_anim)

        def _offer_restart(on):
            if not on:
                return
            from aqt.utils import askUser
            if not askUser("Animations are off. Some of them only fully stop after a "
                           "restart.\n\nRestart Anki now?", parent=self, title="Janki"):
                return
            try:
                if sys.platform.startswith("win"):
                    from ..platform.win import shell as _wsh
                    _wsh.relaunch_after_exit()
                else:
                    from . import stock_selfheal as _ssh
                    _ssh._relaunch_after_quit()
            except Exception as e:
                log("restart: %s" % e)
            self.close()
            mw.unloadProfileAndExit()
        self._no_anim.toggled.connect(_offer_restart)
        _na_row.addWidget(self._no_anim)
        _app_outer.addLayout(_na_row)
        self._app_tabs = app_tabs
        app_win_page = QWidget();  app_win_lay = QVBoxLayout(app_win_page)
        app_text_page = QWidget(); app_text_lay = QVBoxLayout(app_text_page)
        app_mob_page = QWidget();  app_mob_lay = QVBoxLayout(app_mob_page)
        app_tabs.addTab(app_win_page, "Window")
        app_tabs.addTab(app_text_page, "Text")
        app_tabs.addTab(app_mob_page, "Mobile")
        gen_page = QWidget();   gen_lay = QVBoxLayout(gen_page)

        # Rephrase → subtabs: Import (build/import/manage rephrasings), Mobile (bake
        # them into note types for AnkiMobile/AnkiDroid), Experimental (on-device gen).
        rw_page = QWidget(); _rw_outer = QVBoxLayout(rw_page)
        _rw_outer.setContentsMargins(6, 6, 6, 6)   # modest space above the subtabs
        rw_tabs = QTabWidget(); _rw_outer.addWidget(rw_tabs)
        self._rw_tabs = rw_tabs
        rw_import_page = QWidget(); rw_import_lay = QVBoxLayout(rw_import_page)
        rw_mobile_page = QWidget(); rw_mobile_lay = QVBoxLayout(rw_mobile_page)
        rw_exp_page = QWidget();    rw_exp_lay = QVBoxLayout(rw_exp_page)
        rw_tabs.addTab(rw_import_page, "Import")
        rw_tabs.addTab(rw_mobile_page, "Mobile")
        rw_tabs.addTab(rw_exp_page, "Experimental")

        # Practice → subtabs: Question Bank (import/build/manage the .qb banks + Practice
        # deck; the default), Format (how practice cards look/behave in review) and
        # Intersperse.
        prac_page = QWidget(); _prac_outer = QVBoxLayout(prac_page)
        _prac_outer.setContentsMargins(6, 6, 6, 6)   # modest space above the subtabs
        prac_tabs = QTabWidget(); _prac_outer.addWidget(prac_tabs)
        self._prac_tabs = prac_tabs
        prac_app_page = QWidget(); prac_app_lay = QVBoxLayout(prac_app_page)
        prac_qb_page = QWidget();  prac_qb_lay = QVBoxLayout(prac_qb_page)
        prac_int_page = QWidget(); prac_int_lay = QVBoxLayout(prac_int_page)
        prac_tabs.addTab(prac_qb_page, "Question Bank")    # leftmost = default
        prac_tabs.addTab(prac_app_page, "Format")
        prac_tabs.addTab(prac_int_page, "Intersperse")

        # Focus → subtabs: Flare / Timer / Caption / Pomodoro / Lockdown.
        focus_page = QWidget(); _focus_outer = QVBoxLayout(focus_page)
        _focus_outer.setContentsMargins(6, 6, 6, 6)   # modest space above the subtabs
        focus_tabs = QTabWidget()
        _focus_outer.addWidget(focus_tabs)
        flare_page = QWidget(); flare_lay = QVBoxLayout(flare_page)
        timer_page = QWidget(); timer_lay = QVBoxLayout(timer_page)
        cap_page = QWidget();   cap_lay = QVBoxLayout(cap_page)
        pomo_page = QWidget();  pomo_lay = QVBoxLayout(pomo_page)
        lock_page = QWidget();  lock_lay = QVBoxLayout(lock_page)
        focus_tabs.addTab(flare_page, "Flare")
        focus_tabs.addTab(timer_page, "Timer")
        if not sys.platform.startswith("win"):   # caption mode is macOS-only
            focus_tabs.addTab(cap_page, "Caption")
        focus_tabs.addTab(pomo_page, "Pomodoro")
        focus_tabs.addTab(lock_page, "Lockdown")
        hc_page = QWidget(); hc_lay = QVBoxLayout(hc_page)
        focus_tabs.addTab(hc_page, "Hot corner")
        snd_page = QWidget(); snd_lay = QVBoxLayout(snd_page)
        app_tabs.addTab(snd_page, "Sounds")          # Appearance → Sounds
        self._build_sounds_tab(snd_lay)

        tabs.addTab(app_page, "Appearance")
        tabs.addTab(focus_page, "Focus")

        # Lectures → subtabs (Sources / Behavior) from the lectures submodule so
        # everything lives in ONE settings window. Their save fns run on Close.
        self._lecture_savers = []
        try:
            from ..integrations import lectures as _lectures
            _pages, _lsave = _lectures.build_settings_pages()
            lec_page = QWidget(); _lec_outer = QVBoxLayout(lec_page)
            _lec_outer.setContentsMargins(6, 6, 6, 6)   # modest space above the subtabs
            lec_tabs = QTabWidget(); _lec_outer.addWidget(lec_tabs)
            _cal_sec = None
            for _title, _widget in _pages:
                if _title == "Calendar":
                    _cal_sec = _widget
                    continue
                if _title == "Sources":
                    # the calendar's sources + their decks go under the tag map
                    _g = _widget.layout()
                    _g.setRowStretch(5, 0)
                    _g.addWidget(self._build_source_decks_section(), 5, 0, 1, 3)
                    _g.setRowStretch(6, 1)
                lec_tabs.addTab(_widget, _title)
            lec_tabs.addTab(self._build_lecture_calendar_tab(_cal_sec), "Calendar")
            lec_tabs.addTab(self._build_lecture_sync_tab(), "Sync")
            tabs.addTab(lec_page, "Lectures")
            if _lsave:
                self._lecture_savers.append(_lsave)
        except Exception as _e:
            log("lecture settings tabs failed: %s" % _e)

        tabs.addTab(prac_page, "Practice")
        tabs.addTab(rw_page, "Rephrase")
        # Canki (experimental): review this collection from a browser / phone.
        try:
            from ..integrations import canki_server as _canki
            if _canki.AVAILABLE:                  # shelved unless JANKI_CANKI=1
                tabs.addTab(_canki.build_settings_page(), "Canki")
        except Exception as _e:
            log("canki settings tab failed: %s" % _e)
        hk_page = QWidget(); hk_lay = QVBoxLayout(hk_page)
        tabs.addTab(hk_page, "Hotkeys")
        tabs.insertTab(0, gen_page, "General")   # far left; Settings opens on it
        tabs.setCurrentWidget(gen_page)
        # The tabs are centred, so the gap to the window's edge is whatever width is
        # left over: on a narrow window or with a larger system font (a friend's Mac
        # had the first tab nearly under the close button) it shrank to nothing. Keep
        # the window wide enough that the tab row always clears the traffic lights /
        # the Windows × with the same margin on both sides.
        try:
            side = 140 if sys.platform.startswith("win") else 180
            self.setMinimumWidth(max(self.minimumWidth(),
                                     tabs.tabBar().sizeHint().width() + side))
        except Exception:
            pass

        lay.addWidget(tabs)
        if getattr(self, "_win_note", None) is not None:
            lay.addWidget(self._win_note)   # Windows notice sits at the bottom

        # === Appearance ======================================================
        # --- Background color picker (a color well like Terminal) ------------
        # Built here, placed under the Glass column below.
        col_row = QHBoxLayout()
        col_label = QLabel("Background color")
        col_label.setMinimumWidth(90)
        col_row.addWidget(col_label)
        self._color_btn = QPushButton()
        self._color_btn.setMinimumWidth(80)
        self._update_color_swatch()
        self._color_btn.clicked.connect(self._pick_color)
        col_row.addWidget(self._color_btn)
        col_row.addStretch()

        # --- Interface font (system-wide UI + card font) --------------------
        # Sets the font used across the whole app (deck list, toolbar, buttons,
        # counters and the reviewer card). "Lora" ships with the add-on; the rest
        # are system fonts. Stored in `card_font`; live-applies by reloading views.
        from aqt.qt import QComboBox
        _uifont_row = QHBoxLayout()
        _uifont_name = QLabel("Interface font")
        _uifont_name.setMinimumWidth(140)
        self._ui_font = QComboBox()
        for _lbl in css.UI_FONTS:
            self._ui_font.addItem(_lbl, _lbl)
        _cur_font = css.ui_font_label(self.cfg)
        if self._ui_font.findData(_cur_font) < 0:      # a custom hand-typed family
            self._ui_font.addItem(_cur_font, _cur_font)
        self._ui_font.setCurrentIndex(max(0, self._ui_font.findData(_cur_font)))

        def on_ui_font(_i):
            self.cfg["card_font"] = self._ui_font.currentData()
            mw.addonManager.writeConfig(__name__, self.cfg)
            try:
                glass._reload_all_webviews()   # re-inject CSS with the new font
            except Exception:
                pass
            try:
                from ..user import css as _css
                _css.apply_native_ui_font(self.cfg)   # refresh native menu font too
                _css.apply_widget_ui_font(self, self.cfg)   # and this window, live
            except Exception:
                pass
            # New font → different text metrics; re-fit so nothing is cropped.
            try:
                from aqt.qt import QTimer as _QT
                _QT.singleShot(0, self._fit_tabs)
            except Exception:
                pass

        self._ui_font.currentIndexChanged.connect(on_ui_font)
        _uifont_row.addWidget(_uifont_name)
        _uifont_row.addWidget(self._ui_font)
        _uifont_row.addStretch()

        # --- Glass / Photo controls (two vertical columns) ------------------
        # Left column tunes the glass tint (Opacity + Blur radius); right column
        # tunes the optional background photo (its own Opacity + Blur radius),
        # divided by a vertical rule.
        def _mk_slider(parent_lay, key, label, lo, hi, scale, on_change):
            row = QHBoxLayout()
            name = QLabel(label)
            name.setMinimumWidth(90)
            val = QLabel()
            s = QSlider(Qt.Orientation.Horizontal)
            s.setMinimum(lo)
            s.setMaximum(hi)
            s.setValue(int(self.cfg.get(key, 0) * (scale if scale != 1.0 else 1)))

            def cb(v, k=key, sc=scale, lbl=val, fn=on_change):
                self.cfg[k] = (v / sc) if sc != 1.0 else v
                lbl.setText(f"{self.cfg[k]:.2f}" if sc != 1.0 else str(v))
                fn(self.cfg[k])

            s.valueChanged.connect(cb)
            val.setText(f"{self.cfg.get(key,0):.2f}" if scale != 1.0 else str(self.cfg.get(key,0)))
            row.addWidget(name)
            row.addWidget(s)
            row.addWidget(val)
            parent_lay.addLayout(row)

        _cols = QHBoxLayout()

        # LEFT — glass tint
        _left = QVBoxLayout()
        _lh = QLabel("Glass")
        _lh.setStyleSheet("font-weight:600;")
        _lhr = QHBoxLayout(); _lhr.addWidget(_lh); _lhr.addStretch(1)
        self._glass_on = QCheckBox()
        self._glass_on.setToolTip("Blur what's behind the Anki window. Off = faster.")
        self._glass_on.setChecked(self.cfg.get("glass_enabled", True) is not False)

        def _on_glass(_s):
            self.cfg["glass_enabled"] = self._glass_on.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
            try:
                glass._apply_window_blur(_cfg().get("blur_radius", 20))
            except Exception:
                pass
            try:
                diagnostics._live_apply(self.cfg)
            except Exception:
                pass
        self._glass_on.stateChanged.connect(_on_glass)
        _lhr.addWidget(self._glass_on)
        _left.addLayout(_lhr)
        _mk_slider(_left, "body_opacity", "Opacity", 0, 100, 100.0,
                   lambda v: diagnostics._live_apply(self.cfg))
        _mk_slider(_left, "blur_radius", "Blur radius", 0, 80, 1.0,
                   lambda v: glass._set_blur(v))
        _left.addLayout(col_row)
        _left.addStretch()
        _cols.addLayout(_left, 1)

        if sys.platform == "darwin" or sys.platform.startswith("win"):
            _cols.addSpacing(24)

            # RIGHT — background photo
            _right = QVBoxLayout()
            _rh = QLabel("Photo Background")
            _rh.setStyleSheet("font-weight:600;")
            _rhr = QHBoxLayout(); _rhr.addWidget(_rh); _rhr.addStretch(1)
            self._photo_on = QCheckBox()
            self._photo_on.setToolTip("Show your background photo behind Anki.")
            self._photo_on.setChecked(self.cfg.get("photo_bg_enabled", True) is not False)

            def _on_photo(_s):
                self.cfg["photo_bg_enabled"] = self._photo_on.isChecked()
                mw.addonManager.writeConfig(__name__, self.cfg)
                try:
                    glass._apply_bg_image()
                except Exception:
                    pass
            self._photo_on.stateChanged.connect(_on_photo)
            _rhr.addWidget(self._photo_on)
            _right.addLayout(_rhr)
            def _apply_photo_opacity(_v):
                mw.addonManager.writeConfig(__name__, self.cfg)
                glass._apply_bg_image()

            def _apply_photo_blur(_v):
                mw.addonManager.writeConfig(__name__, self.cfg)
                glass.refresh_bg_blur(animate=False)

            _mk_slider(_right, "bg_opacity", "Opacity", 0, 100, 100.0,
                       _apply_photo_opacity)
            _mk_slider(_right, "bg_blur", "Blur radius", 0, 80, 1.0,
                       _apply_photo_blur)

            self._bg_txt = QCheckBox("Blur only when text is present")
            self._bg_txt.setChecked(bool(self.cfg.get("bg_blur_text_only", False)))

            def _on_bg_txt(_st):
                self.cfg["bg_blur_text_only"] = self._bg_txt.isChecked()
                mw.addonManager.writeConfig(__name__, self.cfg)
                glass.refresh_bg_blur()

            self._bg_txt.stateChanged.connect(_on_bg_txt)
            _right.addWidget(self._bg_txt)

            _btns = QHBoxLayout()
            self._bg_choose = QPushButton()
            self._bg_clear = QPushButton()

            def _refresh_bg_btn():
                n = glass.background_count()
                self._bg_choose.setText("Add…" if n else "Choose…")
                self._bg_clear.setText(f"Clear all ({n})" if n else "Clear all")
                self._bg_clear.setEnabled(n > 0)

            def _on_bg_choose():
                paths, _ = QFileDialog.getOpenFileNames(
                    self, "Choose background image(s)", "",
                    "Images (*.png *.jpg *.jpeg *.heic *.gif *.tiff *.bmp *.webp)")
                if paths:
                    glass.add_background_images(paths)
                    self.cfg = _cfg_raw()
                    _refresh_bg_btn()
                    tooltip("Added — one is shown at random each launch.")

            def _on_bg_clear():
                glass.clear_background_images()
                self.cfg = _cfg_raw()
                _refresh_bg_btn()
                tooltip("Backgrounds cleared.")

            self._bg_choose.clicked.connect(_on_bg_choose)
            self._bg_clear.clicked.connect(_on_bg_clear)
            _refresh_bg_btn()
            _btns.addWidget(self._bg_choose)
            _btns.addWidget(self._bg_clear)
            _btns.addStretch()
            _right.addLayout(_btns)
            _right.addStretch()
            _cols.addLayout(_right, 1)

        app_win_lay.addLayout(_cols)
        app_text_lay.addLayout(_uifont_row)

        # --- Text animation speed -------------------------------------------
        # Uniform multiplier on the typewriter reveal duration (1.0 = normal,
        # higher = faster). Applies to the NEXT card render — no live re-run.
        # Slider is x10 so we keep 0.1x steps over 0.5x–4.0x.
        ta_row = QHBoxLayout()
        ta_name = QLabel("Text animation speed")
        ta_name.setMinimumWidth(140)
        ta_val = QLabel()
        ta_s = QSlider(Qt.Orientation.Horizontal)
        ta_s.setMinimum(5)     # 0.5x (slower)
        ta_s.setMaximum(40)    # 4.0x (faster)
        ta_s.setValue(int(round(float(self.cfg.get("typewriter_speed", 1.0)) * 10)))

        def _ta_cb(v):
            self.cfg["typewriter_speed"] = v / 10.0
            ta_val.setText(f"{v/10.0:.1f}x")
            mw.addonManager.writeConfig(__name__, self.cfg)

        ta_s.valueChanged.connect(_ta_cb)
        ta_val.setText(f"{float(self.cfg.get('typewriter_speed', 1.0)):.1f}x")
        ta_row.addWidget(ta_name)
        ta_row.addWidget(ta_s)
        ta_row.addWidget(ta_val)
        app_text_lay.addLayout(ta_row)

        # Uniform text size: every note type shows card text at the same base size (note
        # types otherwise range from ~20px to 48px). Inline emphasis (bigger key phrases),
        # headings and Janki's own card UI keep their sizes.
        self._uniform = QCheckBox("Uniform text size across card types")
        self._uniform.setToolTip(
            "Show every note type's card text at the same base size (24px desktop, 20px on "
            "phones), overriding each note type's own font size. Emphasis you typed into a "
            "card (larger key phrases), headings and practice-card UI are kept.")
        self._uniform.setChecked(bool(self.cfg.get("uniform_text", False)))

        def on_uniform(_s):
            self.cfg["uniform_text"] = bool(self._uniform.isChecked())
            mw.addonManager.writeConfig(__name__, self.cfg)
            try:
                glass._reload_all_webviews()          # desktop: re-inject card CSS now
            except Exception:
                pass
            try:                                      # mobile: re-stamp the theming CSS
                if mobilecards.is_applied():
                    mobilecards.refresh_quiet()
                    tooltip("Text size updated — Sync to push it to your devices.")
            except Exception:
                pass
        self._uniform.stateChanged.connect(on_uniform)
        app_text_lay.addWidget(self._uniform)

        # Text shadows: the readability halo behind text on the glass. High performance
        # (the default) = one light layer, dropped while a card types out.
        from ..user import css as _css_ts
        _ts_row = QHBoxLayout()
        _ts_row.addWidget(QLabel("Text shadows"))
        self._tshadow = QComboBox()
        for _t, _v, _tip in (
                ("High performance", "performance",
                 "A light halo, switched off while a card's text types out. Smoothest."),
                ("Quality", "quality",
                 "A fuller two-layer halo, kept while text types out. Costs more on "
                 "Windows, especially with See-through glass."),
                ("Off", "off", "No halo behind text.")):
            self._tshadow.addItem(_t, _v)
            self._tshadow.setItemData(self._tshadow.count() - 1, _tip,
                                      Qt.ItemDataRole.ToolTipRole)
        self._tshadow.setCurrentIndex(
            _css_ts.TEXT_SHADOW_MODES.index(_css_ts.text_shadow_mode(self.cfg)))

        def _on_tshadow(_i):
            self.cfg["text_shadow"] = self._tshadow.currentData()
            mw.addonManager.writeConfig(__name__, self.cfg)
            try:
                glass._reload_all_webviews()
            except Exception:
                pass
        self._tshadow.currentIndexChanged.connect(_on_tshadow)
        _ts_row.addWidget(self._tshadow)
        _ts_row.addStretch()
        app_text_lay.addLayout(_ts_row)

        # Card tags (e.g. AnKing's tag list) pinned above the answer buttons: how many
        # show before the rest fold behind "+N more".
        self._tags_show = QCheckBox("Show card tags (e.g. AnKing's)")
        self._tags_show.setChecked(bool(self.cfg.get("card_tags_show", False)))
        self._tags_show.setToolTip("The tag list some note types (like AnKing's) print at "
                                   "the bottom of the card. Hidden by default.")
        app_text_lay.addWidget(self._tags_show)
        _tg_row = QHBoxLayout()
        _tg_row.addWidget(QLabel("Card tags shown"))
        self._tags_max = QSpinBox()
        self._tags_max.setRange(0, 50)
        self._tags_max.setSpecialValueText("All")
        self._tags_max.setValue(int(self.cfg.get("card_tags_max", 6) or 0))

        def _tags_max_changed(v):
            self.cfg["card_tags_max"] = int(v)
            mw.addonManager.writeConfig(__name__, self.cfg)
        self._tags_max.valueChanged.connect(_tags_max_changed)
        _tg_row.addWidget(self._tags_max)
        _tg_row.addWidget(QLabel("(the rest behind “+N more”; next card)"))
        _tg_row.addStretch(1)
        app_text_lay.addLayout(_tg_row)
        _tg_w = [w for w in (self._tags_max,)]

        def _tags_show_changed(on):
            self.cfg["card_tags_show"] = bool(on)
            mw.addonManager.writeConfig(__name__, self.cfg)
            for w in _tg_w:
                w.setEnabled(bool(on))
        self._tags_show.toggled.connect(_tags_show_changed)
        for w in _tg_w:
            w.setEnabled(self._tags_show.isChecked())

        # Hover / press motion on the deck list, toolbar and buttons (stands down on its
        # own while the Anki Redesign add-on is enabled, which brings its own).
        self._ui_anim = QCheckBox("Hover animations")
        self._ui_anim.setToolTip(
            "Deck names grow into a pill on hover, toolbar items and buttons fade their "
            "highlight and lift slightly, and buttons press in when clicked. Follows the "
            "macOS \"Reduce motion\" setting.")
        self._ui_anim.setChecked(bool(self.cfg.get("ui_animations", True)))

        def on_ui_anim(_s):
            self.cfg["ui_animations"] = bool(self._ui_anim.isChecked())
            mw.addonManager.writeConfig(__name__, self.cfg)
            try:
                glass._reload_all_webviews()
            except Exception:
                pass
        self._ui_anim.stateChanged.connect(on_ui_anim)
        app_text_lay.addWidget(self._ui_anim)

        # Remote +/− (8bitdo Start/Select) zoom the card text in/out.
        self._remote_zoom = QCheckBox("Remote +/− buttons zoom the card")
        self._remote_zoom.setToolTip(
            "On an 8bitdo remote/controller, + zooms the card in and − zooms it out "
            "(same as ⌘= / ⌘−). Needs the controller option in Hotkeys.")
        self._remote_zoom.setChecked(bool(self.cfg.get("remote_zoom", True)))

        def _on_remote_zoom(_s):
            self.cfg["remote_zoom"] = bool(self._remote_zoom.isChecked())
            mw.addonManager.writeConfig(__name__, self.cfg)
        self._remote_zoom.stateChanged.connect(_on_remote_zoom)
        app_text_lay.addWidget(self._remote_zoom)

        # === Focus ===========================================================
        # --- Card timer curve ------------------------------------------------
        # Show/hide the thin progress bar under the toolbar. Independent of the red
        # flare — unchecking hides the bar but the timer + flare still run.
        from aqt.qt import QComboBox as _QComboBox
        style_row = QHBoxLayout()
        style_name = QLabel("Card timer style")
        style_name.setMinimumWidth(140)
        self._ct_style = _QComboBox()
        self._ct_style.addItem("Timer ring", "ring")
        self._ct_style.addItem("Progress bar", "bar")
        self._ct_style.addItem("Off", "off")
        _cur_style = str(self.cfg.get("card_timer_style", "ring")).lower()
        self._ct_style.setCurrentIndex(max(0, self._ct_style.findData(_cur_style)))

        def on_ct_style(_i):
            self.cfg["card_timer_style"] = self._ct_style.currentData()
            mw.addonManager.writeConfig(__name__, self.cfg)
            if card_timer._card_timer_instance is not None:
                card_timer._card_timer_instance.sync_bar_pref()

        self._ct_style.currentIndexChanged.connect(on_ct_style)
        style_row.addWidget(style_name)
        style_row.addWidget(self._ct_style)
        timer_lay.addLayout(style_row)

        # Timer ring position (top-right = the Sync-button row, or bottom-right).
        ring_row = QHBoxLayout()
        ring_name = QLabel("Timer ring position")
        ring_name.setMinimumWidth(140)
        self._ring_corner = _QComboBox()
        self._ring_corner.addItem("Top", "top")
        self._ring_corner.addItem("Tray", "tray")
        self._ring_corner.addItem("Bottom", "bottom")
        self._ring_corner.addItem("Bottom (Narrow)", "bottom_narrow")
        _cur_corner = str(self.cfg.get("card_timer_ring_corner", "tray")).lower()
        self._ring_corner.setCurrentIndex(max(0, self._ring_corner.findData(_cur_corner)))

        def on_ring_corner(_i):
            self.cfg["card_timer_ring_corner"] = self._ring_corner.currentData()
            mw.addonManager.writeConfig(__name__, self.cfg)
            if card_timer._card_timer_instance is not None:
                card_timer._card_timer_instance._bar.reposition()

        self._ring_corner.currentIndexChanged.connect(on_ring_corner)
        ring_row.addWidget(ring_name)
        ring_row.addWidget(self._ring_corner)
        timer_lay.addLayout(ring_row)

        # Transparency of the ring / bar (window opacity).
        rop_row = QHBoxLayout()
        rop_name = QLabel("Card timer transparency")
        rop_name.setMinimumWidth(140)
        rop_val = QLabel()
        rop_s = QSlider(Qt.Orientation.Horizontal)
        rop_s.setMinimum(10)     # 0.10 (very transparent)
        rop_s.setMaximum(100)    # 1.00 (opaque)
        rop_s.setValue(int(round(float(self.cfg.get("card_timer_ring_opacity", 0.58)) * 100)))

        def _rop_cb(v):
            self.cfg["card_timer_ring_opacity"] = v / 100.0
            rop_val.setText(f"{v}%")
            mw.addonManager.writeConfig(__name__, self.cfg)
            inst = card_timer._card_timer_instance
            if inst is not None and inst._bar.isVisible():
                inst._bar.setWindowOpacity(v / 100.0)

        rop_s.valueChanged.connect(_rop_cb)
        rop_val.setText(f"{int(round(float(self.cfg.get('card_timer_ring_opacity', 0.58)) * 100))}%")
        rop_row.addWidget(rop_name)
        rop_row.addWidget(rop_s)
        rop_row.addWidget(rop_val)
        timer_lay.addLayout(rop_row)

        # Real seconds until the red flare for a ~1-sentence card; card length then
        # nudges it within a clamped band (see start_card). Range 1.0–60.0s
        # (x10 on the int slider so we keep 0.1s resolution).
        ct_row = QHBoxLayout()
        ct_name = QLabel("Seconds until flare")
        ct_name.setMinimumWidth(140)
        ct_val = QLabel()
        ct_s = QSlider(Qt.Orientation.Horizontal)
        ct_s.setMinimum(10)    # 1.0s
        ct_s.setMaximum(600)   # 60.0s
        ct_s.setValue(int(round(float(self.cfg.get("card_timer_seconds", 8.0)) * 10)))

        def _ct_cb(v):
            self.cfg["card_timer_seconds"] = v / 10.0
            ct_val.setText(f"{v/10.0:.1f}s")
            mw.addonManager.writeConfig(__name__, self.cfg)
            # start_card reads this live, so just restart the CURRENT card's timer
            # to make the change visible immediately (no rebuild needed).
            r = getattr(mw, "reviewer", None)
            card = getattr(r, "card", None) if r else None
            if (card is not None and card_timer._card_timer_instance is not None
                    and getattr(r, "state", None) == "question"):
                card_timer._card_timer_instance._on_q(card)

        ct_s.valueChanged.connect(_ct_cb)
        ct_val.setText(f"{float(self.cfg.get('card_timer_seconds', 8.0)):.1f}s")
        ct_row.addWidget(ct_name)
        ct_row.addWidget(ct_s)
        ct_row.addWidget(ct_val)
        timer_lay.addLayout(ct_row)

        # Practice cards (Janki Practice) get their own flat flare window — a
        # vignette + MCQ needs real reasoning time. Range 10–300s (whole seconds).
        cp_row = QHBoxLayout()
        cp_name = QLabel("Practice: seconds to flare")
        cp_name.setMinimumWidth(140)
        cp_val = QLabel()
        cp_s = QSlider(Qt.Orientation.Horizontal)
        cp_s.setMinimum(10)     # 10s
        cp_s.setMaximum(300)    # 5 min
        cp_s.setValue(int(round(float(self.cfg.get("card_timer_practice_seconds", 90.0)))))

        def _cp_cb(v):
            self.cfg["card_timer_practice_seconds"] = float(v)
            cp_val.setText(f"{v}s")
            mw.addonManager.writeConfig(__name__, self.cfg)
            # start_card reads this live — restart the current card's timer if it's
            # a practice card so the change is visible immediately.
            r = getattr(mw, "reviewer", None)
            card = getattr(r, "card", None) if r else None
            inst = card_timer._card_timer_instance
            if (card is not None and inst is not None
                    and getattr(r, "state", None) == "question"
                    and inst._is_practice_card()):
                inst._on_q(card)

        cp_s.valueChanged.connect(_cp_cb)
        cp_val.setText(f"{int(round(float(self.cfg.get('card_timer_practice_seconds', 90.0))))}s")
        cp_row.addWidget(cp_name)
        cp_row.addWidget(cp_s)
        cp_row.addWidget(cp_val)
        timer_lay.addLayout(cp_row)

        # Red edge-flare when the card timer fills (time to move on).
        self._red_flare = QCheckBox("Red flare when the card timer runs out")
        self._red_flare.setChecked(bool(self.cfg.get("card_timer_red_flare", True)))

        def on_red_flare(_state):
            self.cfg["card_timer_red_flare"] = self._red_flare.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
            # If turned off mid-card while the flare is up, clear it now.
            if (not self._red_flare.isChecked() and card_timer._card_timer_instance is not None
                    and getattr(card_timer._card_timer_instance, "_overlay", None)):
                card_timer._card_timer_instance._overlay.set_active(False)

        self._red_flare.stateChanged.connect(on_red_flare)
        flare_lay.addWidget(self._red_flare)

        # Red flare transparency: peak edge alpha (lower = more transparent). One
        # slider governs both windowed and Focus-Mode flares (Focus keeps a +10
        # boost so it still reads a touch stronger with the chrome gone).
        rf_row = QHBoxLayout()
        rf_name = QLabel("Red flare intensity")
        rf_name.setMinimumWidth(140)
        rf_val = QLabel()
        rf_s = QSlider(Qt.Orientation.Horizontal)
        rf_s.setMinimum(2)     # very transparent
        rf_s.setMaximum(40)    # bold
        rf_s.setValue(int(self.cfg.get("card_timer_pulse_alpha", 14)))

        def _rf_cb(v):
            self.cfg["card_timer_pulse_alpha"] = v
            self.cfg["card_timer_pulse_alpha_focus"] = min(255, v + 10)
            rf_val.setText(str(v))
            mw.addonManager.writeConfig(__name__, self.cfg)
            # Re-apply live so a currently-visible flare updates immediately.
            if card_timer._card_timer_instance is not None:
                ov = getattr(card_timer._card_timer_instance, "_overlay", None)
                if ov is not None:
                    ov._max_a = (v + 10) if focus._focus_hidden else v
                    if ov.isVisible():
                        ov.update()

        rf_s.valueChanged.connect(_rf_cb)
        rf_val.setText(str(int(self.cfg.get("card_timer_pulse_alpha", 14))))
        rf_row.addWidget(rf_name)
        rf_row.addWidget(rf_s)
        rf_row.addWidget(rf_val)
        flare_lay.addLayout(rf_row)

        # Green edge-flare when a card is answered such that it's finished for today
        # (review cards, or inter-day learning graduating past today).
        self._green_flare = QCheckBox("Green flare when a card is done for the day")
        self._green_flare.setChecked(bool(self.cfg.get("card_timer_green_flare", True)))

        def on_green_flare(_state):
            self.cfg["card_timer_green_flare"] = self._green_flare.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)

        self._green_flare.stateChanged.connect(on_green_flare)
        flare_lay.addWidget(self._green_flare)

        # Green flare intensity (peak edge alpha), same scale as the red one. Fullscreen has
        # no chrome/glass to read against, so it stays proportionally stronger (+30).
        gf_row = QHBoxLayout()
        gf_name = QLabel("Green flare intensity")
        gf_name.setMinimumWidth(140)
        gf_val = QLabel()
        gf_s = QSlider(Qt.Orientation.Horizontal)
        gf_s.setMinimum(2)
        gf_s.setMaximum(40)
        gf_s.setValue(int(self.cfg.get("card_timer_green_alpha", 16)))

        def _gf_cb(v):
            self.cfg["card_timer_green_alpha"] = v
            self.cfg["card_timer_green_alpha_fullscreen"] = min(255, v + 30)
            gf_val.setText(str(v))
            mw.addonManager.writeConfig(__name__, self.cfg)

        gf_s.valueChanged.connect(_gf_cb)
        gf_val.setText(str(int(self.cfg.get("card_timer_green_alpha", 16))))
        gf_row.addWidget(gf_name)
        gf_row.addWidget(gf_s)
        gf_row.addWidget(gf_val)
        flare_lay.addLayout(gf_row)

        # --- Lockdown / kiosk focus mode (macOS) -----------------------------
        from aqt.qt import QComboBox as _QComboBox
        ld_note = QLabel(
            "Lockdown mode (menu Tools → Janki: Lockdown mode, ⌘⌃L, or `+Delete) "
            "hides the Dock and menu bar and blocks app switching to keep you in "
            "Anki. It's a soft focus aid, not tamper-proof. Exit by holding Space.")
        ld_note.setWordWrap(True)
        ld_note.setStyleSheet("color: gray; margin-top: 8px;")
        lock_lay.addWidget(ld_note)

        ld_row = QHBoxLayout()
        ld_name = QLabel("Lockdown level")
        ld_name.setMinimumWidth(140)
        self._ld_level = _QComboBox()
        self._ld_level.addItem("Standard — hide Dock/menu bar, block switching", "standard")
        self._ld_level.addItem("Strict — also disable force-quit + logout", "strict")
        self._ld_level.addItem("Very strict — also quit other apps + Wi-Fi off", "very_strict")
        _cur_lvl = str(self.cfg.get("lockdown_level", "standard")).lower()
        self._ld_level.setCurrentIndex(max(0, self._ld_level.findData(_cur_lvl)))

        def on_ld_level(_i):
            self.cfg["lockdown_level"] = self._ld_level.currentData()
            mw.addonManager.writeConfig(__name__, self.cfg)

        self._ld_level.currentIndexChanged.connect(on_ld_level)
        ld_row.addWidget(ld_name)
        ld_row.addWidget(self._ld_level)
        lock_lay.addLayout(ld_row)

        ldh_row = QHBoxLayout()
        ldh_name = QLabel("Hold Space to exit")
        ldh_name.setMinimumWidth(140)
        ldh_val = QLabel()
        ldh_s = QSlider(Qt.Orientation.Horizontal)
        ldh_s.setMinimum(20)    # 2.0s
        ldh_s.setMaximum(150)   # 15.0s
        ldh_s.setValue(int(round(float(self.cfg.get("lockdown_hold_secs", 5.0)) * 10)))

        def _ldh_cb(v):
            self.cfg["lockdown_hold_secs"] = v / 10.0
            ldh_val.setText(f"{v/10.0:.1f}s")
            mw.addonManager.writeConfig(__name__, self.cfg)

        ldh_s.valueChanged.connect(_ldh_cb)
        ldh_val.setText(f"{float(self.cfg.get('lockdown_hold_secs', 5.0)):.1f}s")
        ldh_row.addWidget(ldh_name)
        ldh_row.addWidget(ldh_s)
        ldh_row.addWidget(ldh_val)
        lock_lay.addLayout(ldh_row)

        # === Caption (coherence HUD) =========================================
        cap_note = QLabel("Caption mode (Tab+\\) shows the current card in a "
                          "floating bar that stays on top of other apps. "
                          "Tab+arrow keys move it around the screen.")
        cap_note.setWordWrap(True)
        cap_note.setStyleSheet("color: gray; margin-bottom: 4px;")
        cap_lay.addWidget(cap_note)

        # Screen position: a 3x3 grid of anchors (mirrors Tab+arrow movement).
        pos_row = QHBoxLayout()
        pos_name = QLabel("Screen position")
        pos_name.setMinimumWidth(140)
        pos_grid_w = QWidget()
        pos_grid = QGridLayout(pos_grid_w)
        pos_grid.setSpacing(4)
        pos_grid.setContentsMargins(0, 0, 0, 0)
        self._pos_group = QButtonGroup(self)
        self._pos_group.setExclusive(True)
        _cur_row, _cur_col = hud._coherence_rc()
        for _ri, _rn in enumerate(hud._COH_ROWS):
            for _ci, _cn in enumerate(hud._COH_COLS):
                _b = QPushButton(hud._COH_GLYPHS[_ri][_ci])
                _b.setCheckable(True)
                _b.setFixedSize(40, 34)
                _val = f"{_rn}-{_cn}"
                _b.setProperty("pos_val", _val)
                _b.setToolTip(_val.replace("-", " "))
                if _rn == _cur_row and _cn == _cur_col:
                    _b.setChecked(True)
                self._pos_group.addButton(_b)
                pos_grid.addWidget(_b, _ri, _ci)

        def on_pos_pick(btn):
            self.cfg["coherence_position"] = btn.property("pos_val")
            mw.addonManager.writeConfig(__name__, self.cfg)
            if hud._coherence_hud and hud._coherence_hud.isVisible():
                # re-render + reposition to the new anchor; same card → no replay
                hud._coherence_hud.refresh(animate_text=False)

        self._pos_group.buttonClicked.connect(on_pos_pick)
        pos_row.addWidget(pos_name)
        pos_row.addWidget(pos_grid_w)
        pos_row.addStretch()
        cap_lay.addLayout(pos_row)

        # Text alignment inside the caption bar.
        al_row = QHBoxLayout()
        al_name = QLabel("Text alignment")
        al_name.setMinimumWidth(140)
        self._cap_align = QComboBox()
        for _lbl, _val in (("Center", "center"), ("Left", "left"), ("Right", "right")):
            self._cap_align.addItem(_lbl, _val)
        _cur_align = (self.cfg.get("caption_align", "center") or "center").lower()
        _ai = self._cap_align.findData(_cur_align)
        self._cap_align.setCurrentIndex(_ai if _ai >= 0 else 0)

        def on_cap_align(_i):
            self.cfg["caption_align"] = self._cap_align.currentData()
            mw.addonManager.writeConfig(__name__, self.cfg)
            hud._coherence_refresh(animate_text=False)   # live re-render, no replay

        self._cap_align.currentIndexChanged.connect(on_cap_align)
        al_row.addWidget(al_name)
        al_row.addWidget(self._cap_align)
        al_row.addStretch()
        cap_lay.addLayout(al_row)

        # Font size + image size sliders. Each writes its config key and live-
        # refreshes the HUD (a no-op when caption mode isn't up).
        def _cap_size_slider(key, label, default, lo, hi, suffix="px"):
            row = QHBoxLayout()
            name = QLabel(label)
            name.setMinimumWidth(140)
            val = QLabel()
            s = QSlider(Qt.Orientation.Horizontal)
            s.setMinimum(lo)
            s.setMaximum(hi)
            s.setValue(int(self.cfg.get(key, default)))
            val.setText(f"{int(self.cfg.get(key, default))}{suffix}")

            def _cb(v, k=key, lbl=val, sfx=suffix):
                self.cfg[k] = v
                lbl.setText(f"{v}{sfx}")
                mw.addonManager.writeConfig(__name__, self.cfg)
                hud._coherence_refresh(animate_text=False)   # live re-render, no replay

            s.valueChanged.connect(_cb)
            row.addWidget(name)
            row.addWidget(s)
            row.addWidget(val)
            cap_lay.addLayout(row)

        _cap_size_slider("caption_font_size", "Font size", 20, 10, 48)
        _cap_size_slider("caption_image_max", "Image size", 480, 120, 1000)

        # Suppress the red/green edge flare while the caption HUD is up.
        self._cap_flare = QCheckBox("Show timer flare over the caption bar")
        self._cap_flare.setChecked(bool(self.cfg.get("caption_flare", True)))

        def on_cap_flare(_state):
            self.cfg["caption_flare"] = self._cap_flare.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
            # If turned off while a flare is live over the HUD, clear it now.
            if (not self._cap_flare.isChecked() and hud._caption_visible()
                    and card_timer._card_timer_instance is not None):
                ov = getattr(card_timer._card_timer_instance, "_overlay", None)
                if ov is not None and ov.isVisible():
                    ov.set_active(False)

        self._cap_flare.stateChanged.connect(on_cap_flare)
        cap_lay.addWidget(self._cap_flare)

        # === Pomodoro ========================================================
        # --- Pomodoro break spacing -----------------------------------------
        # Master on/off for the whole Pomodoro system (breaks, XP bar, break tint).
        self._pomo_on = QCheckBox("Enable Pomodoro breaks")
        self._pomo_on.setChecked(bool(self.cfg.get("pomodoro", False)))
        from ..util import compat as _compat_p
        if _compat_p.onigiri_on():           # Onigiri brings its own Pomodoro
            self._pomo_on.setEnabled(False)
            self._pomo_on.setText(self._pomo_on.text() + " (off while Onigiri is enabled)")
            self._pomo_on.setToolTip("Onigiri has its own Pomodoro, so Janki's is off "
                                     "while Onigiri is enabled. Your setting is kept.")

        def on_pomo(_state):
            on = self._pomo_on.isChecked()
            self.cfg["pomodoro"] = on
            mw.addonManager.writeConfig(__name__, self.cfg)
            pomodoro._apply_pomodoro(on)      # build/tear down live, no restart needed

        self._pomo_on.stateChanged.connect(on_pomo)
        pomo_lay.addWidget(self._pomo_on)

        # Note: the work interval counts REVIEW time only (it advances while a
        # card is up, not on the deck browser or during the break itself).
        pomo_note = QLabel("Work interval counts review time only.")
        pomo_note.setStyleSheet("color: gray; margin-bottom: 4px;")
        pomo_lay.addWidget(pomo_note)

        def _pomo_spin(key, label, default, lo, hi, suffix, special_zero=None):
            row = QHBoxLayout()
            name = QLabel(label)
            name.setMinimumWidth(140)
            sb = QSpinBox()
            sb.setRange(lo, hi)
            sb.setSuffix(suffix)
            if special_zero is not None:
                sb.setSpecialValueText(special_zero)   # shown when value == lo (0)
            sb.setValue(int(self.cfg.get(key, default)))

            def _cb(v, k=key):
                self.cfg[k] = v
                mw.addonManager.writeConfig(__name__, self.cfg)
                pomodoro._rebuild_pomodoro()

            sb.valueChanged.connect(_cb)
            row.addWidget(name)
            row.addWidget(sb)
            row.addStretch()
            pomo_lay.addLayout(row)

        _pomo_spin("pomodoro_work_mins", "Work interval", 25, 1, 180, " min")
        _pomo_spin("pomodoro_short_break_mins", "Short break", 5, 1, 120, " min")
        _pomo_spin("pomodoro_long_break_mins", "Long break", 15, 1, 180, " min")
        _pomo_spin("pomodoro_long_break_every", "Long break every", 4, 0, 20,
                   " breaks", special_zero="Off (no long breaks)")

        # === Practice ========================================================
        # Pulls related questions for the card being reviewed from imported .qb
        # banks. Opened during review with the hotkey; banks are managed here.
        prac_note = QLabel(
            "Practice questions shows questions related to the card you're "
            "reviewing, drawn from imported question banks (.qb). Open it during "
            "review with %s." % str(self.cfg.get("practice_shortcut", "Ctrl+Shift+Q")))
        prac_note.setWordWrap(True)
        prac_note.setStyleSheet("color: gray; margin-bottom: 4px;")
        prac_app_lay.addWidget(prac_note)

        pn_row = QHBoxLayout()
        pn_name = QLabel("Questions per card")
        pn_name.setMinimumWidth(140)
        pn_sb = QSpinBox()
        pn_sb.setRange(1, 50)
        pn_sb.setValue(int(self.cfg.get("practice_num_questions", 5)))

        def _pn_cb(v):
            self.cfg["practice_num_questions"] = v
            mw.addonManager.writeConfig(__name__, self.cfg)

        pn_sb.valueChanged.connect(_pn_cb)
        pn_row.addWidget(pn_name)
        pn_row.addWidget(pn_sb)
        pn_row.addStretch()
        prac_app_lay.addLayout(pn_row)

        self._prac_no_amboss = QCheckBox(
            "Hide AMBOSS term underlines on practice cards")
        self._prac_no_amboss.setChecked(bool(self.cfg.get("practice_no_amboss", True)))

        # Sub-option: even when hidden on the question, still show AMBOSS on the
        # BACK (explanation/rationale) so terms there stay clickable.
        self._prac_amboss_back = QCheckBox(
            "…but show AMBOSS on the back (explanation)")
        self._prac_amboss_back.setStyleSheet("margin-left: 22px;")
        self._prac_amboss_back.setChecked(bool(self.cfg.get("practice_amboss_on_back", False)))
        self._prac_amboss_back.setEnabled(self._prac_no_amboss.isChecked())

        def _on_prac_amboss():
            self.cfg["practice_no_amboss"] = self._prac_no_amboss.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
            self._prac_amboss_back.setEnabled(self._prac_no_amboss.isChecked())
            amboss._apply_amboss_underlines(front=True)   # re-apply to current card

        def _on_prac_amboss_back():
            self.cfg["practice_amboss_on_back"] = self._prac_amboss_back.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
            # Re-apply to the current card at its actual side, so the change shows now.
            r = getattr(mw, "reviewer", None)
            front = getattr(r, "state", None) != "answer"
            amboss._apply_amboss_underlines(front=front)

        self._prac_no_amboss.stateChanged.connect(_on_prac_amboss)
        self._prac_amboss_back.stateChanged.connect(_on_prac_amboss_back)
        prac_app_lay.addWidget(self._prac_no_amboss)
        prac_app_lay.addWidget(self._prac_amboss_back)

        # AMBOSS Qbank decks live under the Practice tab, not the main deck list.
        self._prac_hide_amboss = QCheckBox(
            "Show the AMBOSS Qbank tile under Practice (hide it from Decks)")
        self._prac_hide_amboss.setToolTip(
            "The AMBOSS add-on's Qbank tile (and any deck with “AMBOSS” in its name) "
            "shows in the Practice view instead of the main deck list.")
        self._prac_hide_amboss.setChecked(bool(self.cfg.get("practice_hide_amboss", True)))

        def _on_prac_hide_amboss():
            self.cfg["practice_hide_amboss"] = self._prac_hide_amboss.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
            try:
                if getattr(mw, "state", None) == "deckBrowser":
                    mw.deckBrowser.refresh()          # apply to the list on screen now
            except Exception:
                pass

        self._prac_hide_amboss.stateChanged.connect(_on_prac_hide_amboss)
        prac_app_lay.addWidget(self._prac_hide_amboss)

        # Clicking a choice both grades AND flips the card to the explanation.
        self._prac_click_flips = QCheckBox(
            "Clicking an answer flips the card to the explanation")
        self._prac_click_flips.setChecked(bool(self.cfg.get("practice_click_flips", True)))

        def _on_prac_click_flips():
            self.cfg["practice_click_flips"] = self._prac_click_flips.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
            qbank.apply_practice_prefs()   # applies to the current card immediately

        self._prac_click_flips.stateChanged.connect(_on_prac_click_flips)
        prac_app_lay.addWidget(self._prac_click_flips)

        # Remote mode: drive practice questions with a 4-button Anki remote. Drops one
        # wrong choice so exactly four remain; A/B/C/D (Again/Hard/Good/Easy) pick the
        # answers and visualise the press like a click.
        self._prac_remote = QCheckBox(
            "Remote mode when a remote is connected (drops one wrong choice; "
            "A/B/C/D pick answers)")
        self._prac_remote.setToolTip(
            "Only takes effect while a controller/remote is actually connected — "
            "unplug it and the next card shows the full choice set again. No deck "
            "rebuild needed; just check or uncheck this box.")
        self._prac_remote.setChecked(bool(self.cfg.get("practice_remote_mode", False)))

        def _on_prac_remote():
            self.cfg["practice_remote_mode"] = self._prac_remote.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
            qbank.apply_practice_prefs()   # applies to the next card
            try:
                qbank.sync_contanki_for_card()  # suspend/resume Contanki right away
            except Exception:
                pass

        self._prac_remote.stateChanged.connect(_on_prac_remote)
        prac_app_lay.addWidget(self._prac_remote)

        # Default show/hide of the back's explanation and the non-picked answers.
        self._prac_show_exp = QCheckBox("Show explanation by default")
        self._prac_show_exp.setChecked(bool(self.cfg.get("practice_show_explanation", True)))
        self._prac_show_all = QCheckBox("Show all answers by default")
        self._prac_show_all.setChecked(bool(self.cfg.get("practice_show_all_answers", False)))

        def _on_prac_show_exp():
            self.cfg["practice_show_explanation"] = self._prac_show_exp.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
            qbank.apply_practice_prefs(persist=True)   # new default overrides card state

        def _on_prac_show_all():
            self.cfg["practice_show_all_answers"] = self._prac_show_all.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
            qbank.apply_practice_prefs(persist=True)

        self._prac_show_exp.stateChanged.connect(_on_prac_show_exp)
        self._prac_show_all.stateChanged.connect(_on_prac_show_all)
        prac_app_lay.addWidget(self._prac_show_exp)
        prac_app_lay.addWidget(self._prac_show_all)

        # === Practice ▸ Intersperse ==========================================
        # Surface relevant practice questions during ordinary review sessions,
        # matched to the concepts of the cards you've recently studied.
        int_note = QLabel(
            "Automatically drop relevant practice questions into your normal review "
            "sessions — a quick check every N cards, and/or a benchmark set right "
            "before each pomodoro break. Questions are matched to the concept tags "
            "of the cards you've just been studying. Grading behaves exactly like the "
            "Practice deck (get it right and it retires).")
        int_note.setWordWrap(True)
        int_note.setStyleSheet("color: gray; margin-bottom: 4px;")
        prac_int_lay.addWidget(int_note)

        self._int_enabled = QCheckBox("Enable interspersed practice questions")
        self._int_enabled.setChecked(bool(self.cfg.get("intersperse_enabled", False)))
        prac_int_lay.addWidget(self._int_enabled)

        # Trigger A — after every N cards (seamless inline).
        self._int_after = QCheckBox(
            "After every N cards — drop a question inline (no leaving the deck)")
        self._int_after.setStyleSheet("margin-left: 22px;")
        self._int_after.setChecked(
            bool(self.cfg.get("intersperse_after_cards_enabled", True)))
        prac_int_lay.addWidget(self._int_after)

        after_row = QHBoxLayout()
        after_row.addSpacing(40)
        after_name = QLabel("Every")
        self._int_after_n = QSpinBox()
        self._int_after_n.setRange(1, 500)
        self._int_after_n.setValue(int(self.cfg.get("intersperse_after_cards_n", 20)))
        self._int_after_n.setSuffix(" cards")
        after_row.addWidget(after_name)
        after_row.addWidget(self._int_after_n)
        after_row.addWidget(QLabel("show"))
        self._int_after_batch = QSpinBox()
        self._int_after_batch.setRange(1, 50)
        self._int_after_batch.setValue(
            int(self.cfg.get("intersperse_after_cards_batch", 1)))
        self._int_after_batch.setToolTip(
            "How many practice questions to drop inline each time the "
            "after-N-cards trigger fires.")
        after_row.addWidget(self._int_after_batch)
        after_row.addWidget(QLabel("question(s)"))
        after_row.addStretch()
        prac_int_lay.addLayout(after_row)

        # Trigger B — before each pomodoro break (mini practice set).
        self._int_before = QCheckBox(
            "Before each pomodoro break — present a short matched set")
        self._int_before.setStyleSheet("margin-left: 22px;")
        self._int_before.setChecked(
            bool(self.cfg.get("intersperse_before_break_enabled", True)))
        prac_int_lay.addWidget(self._int_before)
        _int_before_hint = QLabel("Requires Pomodoro enabled (Focus ▸ Pomodoro).")
        _int_before_hint.setStyleSheet("color: gray; margin-left: 40px;")
        prac_int_lay.addWidget(_int_before_hint)

        # Target range — how many questions to shoot for each time.
        range_row = QHBoxLayout()
        range_row.addSpacing(40)
        range_row.addWidget(QLabel("Questions per round:"))
        self._int_min = QSpinBox(); self._int_min.setRange(1, 50)
        self._int_min.setValue(int(self.cfg.get("intersperse_target_min", 2)))
        self._int_max = QSpinBox(); self._int_max.setRange(1, 50)
        self._int_max.setValue(int(self.cfg.get("intersperse_target_max", 4)))
        range_row.addWidget(self._int_min)
        range_row.addWidget(QLabel("to"))
        range_row.addWidget(self._int_max)
        range_row.addStretch()
        prac_int_lay.addLayout(range_row)

        # Tag-memory window: how many recently-reviewed cards feed the relevance match.
        window_row = QHBoxLayout()
        window_row.addSpacing(40)
        window_row.addWidget(QLabel("Match to the last"))
        self._int_window = QSpinBox()
        self._int_window.setRange(1, 500)
        self._int_window.setValue(int(self.cfg.get("intersperse_tag_window", 25)))
        self._int_window.setSuffix(" cards")
        self._int_window.setToolTip(
            "How many recently-reviewed cards' tags are remembered when choosing "
            "relevant questions (the tag-memory window).")
        window_row.addWidget(self._int_window)
        window_row.addWidget(QLabel("reviewed"))
        window_row.addStretch()
        prac_int_lay.addLayout(window_row)

        # No-match fallback.
        nomatch_row = QHBoxLayout()
        nomatch_row.addSpacing(40)
        nomatch_row.addWidget(QLabel("If nothing matches:"))
        self._int_nomatch = QComboBox()
        self._int_nomatch.addItem("Skip this round", "skip")
        self._int_nomatch.addItem("Text-similarity fallback", "text")
        _nm = self.cfg.get("intersperse_nomatch", "skip")
        self._int_nomatch.setCurrentIndex(1 if _nm == "text" else 0)
        nomatch_row.addWidget(self._int_nomatch)
        nomatch_row.addStretch()
        prac_int_lay.addLayout(nomatch_row)

        # Tab+Q (on-demand) — independent of automatic interspersing above.
        _tq_h = QLabel("Tab+Q (on demand)")
        _tq_h.setStyleSheet("font-weight:600; margin-top: 14px;")
        prac_int_lay.addWidget(_tq_h)
        self._tq_recent = QCheckBox("Also pull from recently reviewed cards")
        self._tq_recent.setChecked(bool(self.cfg.get("practice_q_recent", True)))
        self._tq_recent.setToolTip(
            "Questions for the current card come first; questions tied to the cards you "
            "just reviewed fill in after them, so a card with no match of its own still "
            "gets questions from what you've been studying.")
        prac_int_lay.addWidget(self._tq_recent)
        tq_row = QHBoxLayout()
        tq_row.addSpacing(22)
        tq_row.addWidget(QLabel("Remember the last"))
        self._tq_recent_n = QSpinBox()
        self._tq_recent_n.setRange(1, 200)
        self._tq_recent_n.setValue(int(self.cfg.get("practice_q_recent_n", 15)))
        self._tq_recent_n.setSuffix(" cards")
        tq_row.addWidget(self._tq_recent_n)
        tq_row.addWidget(QLabel("reviewed"))
        tq_row.addStretch()
        prac_int_lay.addLayout(tq_row)

        def _tq_save():
            self.cfg["practice_q_recent"] = self._tq_recent.isChecked()
            self.cfg["practice_q_recent_n"] = self._tq_recent_n.value()
            mw.addonManager.writeConfig(__name__, self.cfg)
            self._tq_recent_n.setEnabled(self._tq_recent.isChecked())
        self._tq_recent.stateChanged.connect(lambda _s: _tq_save())
        self._tq_recent_n.valueChanged.connect(lambda _v: _tq_save())
        self._tq_recent_n.setEnabled(self._tq_recent.isChecked())
        prac_int_lay.addStretch()

        def _int_sync_enabled():
            on = self._int_enabled.isChecked()
            for w in (self._int_after, self._int_before, self._int_after_n,
                      self._int_after_batch, self._int_min, self._int_max,
                      self._int_window, self._int_nomatch):
                w.setEnabled(on)
            self._int_after_n.setEnabled(on and self._int_after.isChecked())
            self._int_after_batch.setEnabled(on and self._int_after.isChecked())

        def _int_save():
            # Keep min ≤ max.
            if self._int_min.value() > self._int_max.value():
                self._int_max.setValue(self._int_min.value())
            self.cfg["intersperse_enabled"] = self._int_enabled.isChecked()
            self.cfg["intersperse_after_cards_enabled"] = self._int_after.isChecked()
            self.cfg["intersperse_after_cards_n"] = self._int_after_n.value()
            self.cfg["intersperse_after_cards_batch"] = self._int_after_batch.value()
            self.cfg["intersperse_before_break_enabled"] = self._int_before.isChecked()
            self.cfg["intersperse_target_min"] = self._int_min.value()
            self.cfg["intersperse_target_max"] = self._int_max.value()
            self.cfg["intersperse_tag_window"] = self._int_window.value()
            self.cfg["intersperse_nomatch"] = self._int_nomatch.currentData()
            mw.addonManager.writeConfig(__name__, self.cfg)
            _int_sync_enabled()

        for _w in (self._int_enabled, self._int_after, self._int_before):
            _w.stateChanged.connect(lambda _s: _int_save())
        for _w in (self._int_after_n, self._int_after_batch, self._int_min,
                   self._int_max, self._int_window):
            _w.valueChanged.connect(lambda _v: _int_save())
        self._int_nomatch.currentIndexChanged.connect(lambda _i: _int_save())
        _int_sync_enabled()

        # Link to the practice-questions guide (how banks work + building a .qb
        # from a .docx), mirroring the Lectures tab's tutorial link.
        _prac_doc = QLabel(
            'See the <a href="https://cjre.pl/ogle/janki/practice">practice guide &amp; how to import a document '
            '↗</a> for the .qb / .docx format.')
        _prac_doc.setWordWrap(True)
        _prac_doc.setOpenExternalLinks(True)
        _prac_doc.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        _prac_doc.setStyleSheet("color: gray; margin-bottom: 4px;")
        prac_qb_lay.addWidget(_prac_doc)

        _imp_btn = QPushButton("Import question bank (.qb)…")
        _imp_btn.setStyleSheet(
            "QPushButton{background-color:#55585e;color:white;border:none;"
            "padding:5px 12px;border-radius:5px;}"
            "QPushButton:hover{background-color:#61646b;}")
        prac_qb_lay.addWidget(_imp_btn)

        # Build a .qb from a document — .docx (typed) or .pptx (slide images via
        # OCR) — side by side.
        _build_row = QHBoxLayout()
        _docx_btn = QPushButton("Build .qb from .docx…")
        _docx_btn.setStyleSheet(
            "QPushButton{background-color:#55585e;color:white;border:none;"
            "padding:5px 12px;border-radius:5px;}"
            "QPushButton:hover{background-color:#61646b;}")
        _docx_btn.clicked.connect(
            lambda: qbank.docx_estimate_dialog(on_done=_refresh_banks))
        _build_row.addWidget(_docx_btn)

        # .pptx OCR uses macOS Vision — disable + relabel on other platforms.
        import sys as _sys
        _is_mac = _sys.platform == "darwin"
        _pptx_btn = QPushButton("Build .qb from .pptx (OCR)…" if _is_mac
                                else "Build .qb from .pptx (macOS only)")
        if _is_mac:
            _pptx_btn.setStyleSheet(
                "QPushButton{background-color:#55585e;color:white;border:none;"
                "padding:5px 12px;border-radius:5px;}"
                "QPushButton:hover{background-color:#61646b;}")
            _pptx_btn.clicked.connect(
                lambda: qbank.pptx_import_dialog(on_done=_refresh_banks))
        else:
            _pptx_btn.setEnabled(False)
            _pptx_btn.setToolTip(
                "Slide OCR uses macOS's Vision framework — available on macOS only.")
            _pptx_btn.setStyleSheet(
                "QPushButton{background-color:#3a3c40;color:#777;border:none;"
                "padding:5px 12px;border-radius:5px;}")
        _build_row.addWidget(_pptx_btn)
        prac_qb_lay.addLayout(_build_row)

        # No-AI matching pass: deterministic lecture-header tags + concept mining
        # from each question's answer/explanation text, so banks match review cards
        # without pasting anything into an AI. Try this BEFORE the AI round-trip.
        _match_btn = QPushButton("Match banks to my cards (no AI)")
        _match_btn.setStyleSheet(
            "QPushButton{background-color:#55585e;color:white;border:none;"
            "padding:5px 12px;border-radius:5px;}"
            "QPushButton:hover{background-color:#61646b;}")

        def _retag_no_ai():
            from aqt.utils import tooltip
            try:
                dt, mc = qbank.retag_all_banks()
                tooltip("Matched locally: %d deck-tagged from headers, %d concept-"
                        "matched from text — no AI used." % (dt, mc), period=4200)
            except Exception as e:
                from aqt.utils import showWarning
                showWarning("Could not re-tag banks:\n\n%s" % e)
            _refresh_banks()

        _match_btn.clicked.connect(_retag_no_ai)
        prac_qb_lay.addWidget(_match_btn)
        _match_hint = QLabel("Deterministic, 100% local. Do this first; only reach "
                             "for the AI prompt below if matches are still sparse.")
        _match_hint.setWordWrap(True)
        _match_hint.setStyleSheet("color: gray; margin-bottom: 4px;")
        prac_qb_lay.addWidget(_match_hint)

        # AI-assisted tagging (offline round-trip): copy a prompt to paste into
        # your own Claude/ChatGPT, then apply its JSON reply back onto the banks.
        # Side by side (copy → apply).
        _tag_row = QHBoxLayout()
        _prompt_btn = QPushButton("Copy AI tag-matching prompt…")
        _prompt_btn.setStyleSheet(
            "QPushButton{background-color:#55585e;color:white;border:none;"
            "padding:5px 12px;border-radius:5px;}"
            "QPushButton:hover{background-color:#61646b;}")
        _prompt_btn.clicked.connect(
            lambda: qbank.copy_tagging_prompt_dialog(on_done=_refresh_banks))
        _tag_row.addWidget(_prompt_btn)

        _apply_btn = QPushButton("Apply AI tag results (.json)…")
        _apply_btn.setStyleSheet(
            "QPushButton{background-color:#55585e;color:white;border:none;"
            "padding:5px 12px;border-radius:5px;}"
            "QPushButton:hover{background-color:#61646b;}")
        _apply_btn.clicked.connect(
            lambda: qbank.apply_tag_results_dialog(on_done=_refresh_banks))
        _tag_row.addWidget(_apply_btn)
        prac_qb_lay.addLayout(_tag_row)

        # Convert banks into a real, syncable "Practice" deck (subdeck per bank).
        # Added to the layout at the very bottom of the page (after the stretch below).
        _deck_btn = QPushButton("Load Question Banks to Anki")
        _deck_btn.setStyleSheet(
            "QPushButton{background-color:#55585e;color:white;border:none;"
            "padding:5px 12px;border-radius:5px;}"
            "QPushButton:hover{background-color:#61646b;}")
        _deck_btn.clicked.connect(
            lambda: qbank.convert_to_deck_dialog(on_done=_refresh_banks))

        _banks_label = QLabel("Installed banks  —  drag a .qb/.docx/.pptx here to "
                              "import or build (or an AI tag-results .json to apply it) · "
                              "drag rows to reorder · drop one bank onto another to "
                              "nest it as a subbank · “+” to see subbanks · "
                              "right-click for options "
                              "(⌘/Ctrl-click several, then right-click → Merge)")
        _banks_label.setWordWrap(True)
        _banks_label.setStyleSheet("color: gray; margin-top: 8px;")
        prac_qb_lay.addWidget(_banks_label)

        from aqt.qt import (QTreeWidget, QTreeWidgetItem, QAbstractItemView,
                            QHeaderView)

        _EXPAND_COL = 1   # right-hand column holding the +/− expander
        _ROLE_SUB = int(Qt.ItemDataRole.UserRole) + 1   # child rows: (bid, "path")

        # A tree that (a) imports a .qb/.zip dropped onto it, (b) reorders top-level
        # banks by internal drag, and (c) nests one bank into another on drop-onto.
        # Top-level rows are the banks (checkable = enabled); each expands via a
        # right-side "+" to show its subbanks/lectures (read-only).
        class _BankTree(QTreeWidget):
            on_import = None       # callable(paths)
            on_reordered = None    # callable(ordered_bids)
            on_nest = None         # callable(src_bids, dest_bid)

            def _paths(self, ev):
                md = ev.mimeData()
                if not md.hasUrls():
                    return []
                return [u.toLocalFile() for u in md.urls()
                        if u.toLocalFile().lower().endswith(
                            (".qb", ".zip", ".docx", ".pptx", ".json", ".jsonl"))]

            def dragEnterEvent(self, ev):
                if self._paths(ev):
                    ev.acceptProposedAction()
                else:
                    super().dragEnterEvent(ev)

            def dragMoveEvent(self, ev):
                if self._paths(ev):
                    ev.acceptProposedAction()
                else:
                    super().dragMoveEvent(ev)

            def dropEvent(self, ev):
                ps = self._paths(ev)
                if ps:
                    ev.acceptProposedAction()
                    if self.on_import:
                        self.on_import(ps)
                    return
                # Dropped ONTO a bank row → nest the dragged bank(s) into it (subbank).
                try:
                    pt = ev.position().toPoint()
                except Exception:
                    pt = ev.pos()
                on_item = (QAbstractItemView.DropIndicatorPosition.OnItem
                           == self.dropIndicatorPosition())
                target = self.itemAt(pt)
                if on_item and target is not None and self.on_nest:
                    dest = target.data(0, Qt.ItemDataRole.UserRole)
                    srcs = [it.data(0, Qt.ItemDataRole.UserRole)
                            for it in self.selectedItems()
                            if it.data(0, Qt.ItemDataRole.UserRole)
                            and it.data(0, Qt.ItemDataRole.UserRole) != dest]
                    if dest and srcs:
                        ev.acceptProposedAction()
                        self.on_nest(srcs, dest)
                        return
                # Only reorder relative to a top-level bank (never reparent a bank in
                # between another bank's subbank children).
                if target is not None and target.parent() is not None:
                    ev.ignore()
                    return
                super().dropEvent(ev)          # otherwise perform the internal reorder
                if self.on_reordered:
                    order = [self.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)
                             for i in range(self.topLevelItemCount())]
                    self.on_reordered([b for b in order if b])

        _banks_list = _BankTree()
        _banks_list.setObjectName("jankiBankDrop")
        _banks_list.setColumnCount(2)
        _banks_list.setHeaderHidden(True)
        _banks_list.setRootIsDecorated(False)      # no left arrows; use our right "+"
        _banks_list.setUniformRowHeights(True)
        _banks_list.setExpandsOnDoubleClick(False)
        _banks_list.setAcceptDrops(True)
        _banks_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        _banks_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        _banks_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        _banks_list.setDropIndicatorShown(True)
        _banks_list.setMinimumHeight(90)
        _hdr = _banks_list.header()
        _hdr.setStretchLastSection(False)
        _hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        _hdr.setSectionResizeMode(_EXPAND_COL, QHeaderView.ResizeMode.Fixed)
        _banks_list.setColumnWidth(_EXPAND_COL, 26)
        _banks_list.setStyleSheet(
            "#jankiBankDrop{border:1px dashed #55585e;border-radius:6px;"
            "background:transparent;color:#eee;}"
            "QTreeWidget::item{padding:4px 6px;}"
            "QTreeWidget::item:selected{background:rgba(255,255,255,0.08);}")
        prac_qb_lay.addWidget(_banks_list)

        # Guard so setCheckState/expander updates during a rebuild don't fire saves.
        self._banks_populating = False

        def _bank_at(pos):
            it = _banks_list.itemAt(pos)
            return it.data(0, Qt.ItemDataRole.UserRole) if it else None

        def _bank_name(bid):
            return (qbank.list_banks().get(bid, {}) or {}).get("name", bid)

        def _do_preview(bid):
            from ..features import practice
            practice.preview_bank(bid, _bank_name(bid))

        def _do_preview_sub(bid, path):
            from ..features import practice
            title = "%s ▸ %s" % (_bank_name(bid), path.replace("::", " ▸ "))
            practice.preview_bank(bid, title, path=path)

        def _do_remove(bid):
            qbank.remove_bank(bid)
            _refresh_banks()

        def _do_rename(bid):
            from aqt.qt import QInputDialog
            from aqt.utils import showWarning
            cur = _bank_name(bid)
            new, ok = QInputDialog.getText(self, "Rename bank", "New name:",
                                           text=cur)
            new = (new or "").strip()
            if not (ok and new and new != cur):
                return
            try:
                qbank.rename_bank(bid, new)
            except Exception as e:
                showWarning("Could not rename bank:\n\n%s" % e)
            _refresh_banks()

        def _selected_bids():
            # Merge only banks that are BOTH highlighted AND checked (enabled).
            return [it.data(0, Qt.ItemDataRole.UserRole)
                    for it in _banks_list.selectedItems()
                    if it.data(0, Qt.ItemDataRole.UserRole)
                    and it.checkState(0) == Qt.CheckState.Checked]

        def _do_merge(bids):
            from aqt.qt import QInputDialog
            from aqt.utils import tooltip, showWarning
            if len(bids) < 2:
                return
            new, ok = QInputDialog.getText(self, "Merge banks",
                                           "Name for the merged bank:",
                                           text="Merged bank")
            new = (new or "").strip()
            if not (ok and new):
                return
            try:
                qbank.merge_banks(bids, new)
                tooltip("Merged %d banks into “%s”." % (len(bids), new))
            except Exception as e:
                showWarning("Could not merge banks:\n\n%s" % e)
            _refresh_banks()

        def _do_export(bid):
            from aqt.qt import QFileDialog
            from aqt.utils import tooltip, showWarning
            name = _bank_name(bid)
            safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(name)).strip("_") or bid
            dest, _f = QFileDialog.getSaveFileName(
                self, "Export question bank", safe + ".qb", "Question banks (*.qb)")
            if not dest:
                return
            if not dest.lower().endswith(".qb"):
                dest += ".qb"
            try:
                qbank.export_bank(bid, dest)
                tooltip("Exported “%s”." % name)
            except Exception as e:
                showWarning("Could not export bank:\n\n%s" % e)

        def _on_item_changed(item, _col=0):
            if self._banks_populating:
                return
            bid = item.data(0, Qt.ItemDataRole.UserRole)
            if not bid:
                return
            reg = qbank._load_registry()
            if bid in reg["banks"]:
                reg["banks"][bid]["enabled"] = (
                    item.checkState(0) == Qt.CheckState.Checked)
                qbank._save_registry(reg)

        def _on_double_click(item, _col=0):
            bid = item.data(0, Qt.ItemDataRole.UserRole)
            if bid:
                _do_preview(bid)
                return
            sub = item.data(0, _ROLE_SUB)
            if sub:
                _do_preview_sub(sub[0], sub[1])

        def _set_indicator(item):
            # Right-side +/− expander for rows that have children.
            if item.childCount() > 0:
                item.setText(_EXPAND_COL, "−" if item.isExpanded() else "+")
            else:
                item.setText(_EXPAND_COL, "")

        def _on_item_clicked(item, col):
            if col == _EXPAND_COL and item.childCount() > 0:
                item.setExpanded(not item.isExpanded())

        def _on_expand_collapse(item):
            self._banks_populating = True     # setText must not trip itemChanged
            _set_indicator(item)
            self._banks_populating = False

        def _on_menu(pos):
            from aqt.qt import QMenu
            it = _banks_list.itemAt(pos)
            bid = it.data(0, Qt.ItemDataRole.UserRole) if it else None
            if not bid:                       # subbank row → offer just Preview
                sub = it.data(0, _ROLE_SUB) if it else None
                if sub:
                    m = QMenu(_banks_list)
                    m.addAction("Preview subbank…",
                                lambda _c=False, s=sub: _do_preview_sub(s[0], s[1]))
                    m.exec(_banks_list.mapToGlobal(pos))
                return
            sel = _selected_bids()
            m = QMenu(_banks_list)
            if len(sel) >= 2 and bid in sel:
                m.addAction("Merge %d selected + checked banks…" % len(sel),
                            lambda _c=False, bs=list(sel): _do_merge(bs))
                m.addSeparator()
            m.addAction("Preview questions…", lambda _c=False, b=bid: _do_preview(b))
            m.addAction("Rename…", lambda _c=False, b=bid: _do_rename(b))
            m.addAction("Export the Bank…", lambda _c=False, b=bid: _do_export(b))
            m.addSeparator()
            m.addAction("Remove", lambda _c=False, b=bid: _do_remove(b))
            m.exec(_banks_list.mapToGlobal(pos))

        _banks_list.itemChanged.connect(_on_item_changed)
        _banks_list.itemDoubleClicked.connect(_on_double_click)
        _banks_list.itemClicked.connect(_on_item_clicked)
        _banks_list.itemExpanded.connect(_on_expand_collapse)
        _banks_list.itemCollapsed.connect(_on_expand_collapse)
        _banks_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        _banks_list.customContextMenuRequested.connect(_on_menu)

        def _add_subnodes(parent, nodes, bid, prefix):
            # Recursively add subbank/lecture rows under a bank. Each carries its
            # (bid, "path") so it can be previewed on its own.
            from aqt.qt import QColor, QBrush
            for n in nodes:
                path = (prefix + "::" + n["name"]) if prefix else n["name"]
                child = QTreeWidgetItem(["%s  (%d)" % (n["name"], n["count"]), ""])
                child.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                child.setData(0, _ROLE_SUB, (bid, path))
                child.setForeground(0, QBrush(QColor("#9aa0aa")))
                child.setTextAlignment(_EXPAND_COL,
                                       Qt.AlignmentFlag.AlignRight
                                       | Qt.AlignmentFlag.AlignVCenter)
                child.setToolTip(0, "Double-click to preview this subbank")
                parent.addChild(child)
                if n["children"]:
                    _add_subnodes(child, n["children"], bid, path)
                _set_indicator(child)

        def _refresh_banks():
            self._banks_populating = True
            _banks_list.clear()
            banks = qbank.list_banks()
            if not banks:
                empty = QTreeWidgetItem(["No banks imported yet.", ""])
                empty.setFlags(Qt.ItemFlag.NoItemFlags)
                _banks_list.addTopLevelItem(empty)
                self._banks_populating = False
                return
            for bid, meta in banks.items():
                item = QTreeWidgetItem(["%s  (%s)" % (meta.get("name", bid),
                                                      meta.get("count", "?")), ""])
                item.setData(0, Qt.ItemDataRole.UserRole, bid)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                              | Qt.ItemFlag.ItemIsDragEnabled
                              | Qt.ItemFlag.ItemIsDropEnabled
                              | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(0, Qt.CheckState.Checked if meta.get("enabled", True)
                                   else Qt.CheckState.Unchecked)
                item.setTextAlignment(_EXPAND_COL,
                                      Qt.AlignmentFlag.AlignRight
                                      | Qt.AlignmentFlag.AlignVCenter)
                item.setToolTip(0, "Double-click to preview · right-click for options "
                                   "· “+” to see subbanks")
                _banks_list.addTopLevelItem(item)
                try:
                    _add_subnodes(item, qbank.bank_subtree(bid), bid, "")
                except Exception as _e:
                    log("bank subtree: %s" % _e)
                item.setExpanded(False)
                _set_indicator(item)
            self._banks_populating = False

        def _on_import():
            qbank.import_dialog()
            _refresh_banks()

        _imp_btn.clicked.connect(_on_import)

        def _import_dropped(paths):
            from aqt.utils import tooltip, showWarning
            # Route each dropped file by type: .qb/.zip import directly; .docx and
            # .pptx build a .qb first (each opens its own confirm/OCR flow).
            qbs = [p for p in paths
                   if p.lower().endswith((".qb", ".zip"))]
            docs = [p for p in paths if p.lower().endswith(".docx")]
            ppts = [p for p in paths if p.lower().endswith(".pptx")]
            # AI tag-matching replies (from “Copy AI tag-matching prompt…”).
            for p in paths:
                if p.lower().endswith((".json", ".jsonl")):
                    qbank.apply_tag_results_dialog(on_done=_refresh_banks, path=p)
            ok = 0
            for p in qbs:
                try:
                    qbank.import_qb(p)
                    ok += 1
                except Exception as e:
                    showWarning("Could not import %s:\n\n%s"
                                % (p.replace("\\", "/").rsplit("/", 1)[-1], e))
            if ok:
                tooltip("Imported %d question bank%s."
                        % (ok, "" if ok == 1 else "s"))
                _refresh_banks()
            for p in docs:
                qbank.docx_estimate_dialog(on_done=_refresh_banks, path=p)
            if ppts and not _is_mac:
                showWarning(".pptx building uses macOS Vision OCR and is only "
                            "available on macOS.")
                ppts = []
            for p in ppts:
                qbank.pptx_import_dialog(on_done=_refresh_banks, path=p)

        def _on_reordered(order):
            qbank.reorder_banks(order)
            _refresh_banks()

        def _on_nest(src_bids, dest_bid):
            from aqt.utils import tooltip, showWarning
            done = 0
            for s in src_bids:
                try:
                    qbank.nest_bank(s, dest_bid)
                    done += 1
                except Exception as e:
                    showWarning("Could not nest bank:\n\n%s" % e)
            if done:
                tooltip("Nested %d bank%s into “%s”."
                        % (done, "" if done == 1 else "s", _bank_name(dest_bid)))
            _refresh_banks()

        _banks_list.on_import = _import_dropped
        _banks_list.on_reordered = _on_reordered
        _banks_list.on_nest = _on_nest

        try:
            qbank.reconcile_names()      # pick up any deck renames from the main window
        except Exception:
            pass
        _refresh_banks()
        self._refresh_banks_cb = _refresh_banks      # .jank import (General tab) refreshes it

        # === Appearance (cont.) / General ===================================
        # --- OLED mode -------------------------------------------------------
        self._oled = QCheckBox("OLED mode in full-screen (solid black background)")
        self._oled.setChecked(bool(self.cfg.get("oled_fullscreen", False)))

        def on_oled(_state):
            self.cfg["oled_fullscreen"] = self._oled.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
            glass._sync_oled()

        self._oled.stateChanged.connect(on_oled)
        app_win_lay.addWidget(self._oled)

        # --- Content bundle (.jank) ------------------------------------------------
        # One file for a whole content drop: decks (.apkg), question banks (.qb), lecture
        # tag maps (.json) and rephrasings (.rp), imported in the right order.
        _jank_lbl = QLabel(
            "<b>Import a content bundle</b> — a "
            "<a href=\"https://cjre.pl/ogle/janki/jank\">.jank file</a> packs new decks, "
            "question banks, lecture tag maps and rephrasings into one download. Your "
            "review progress is kept. You can also drag a .jank onto this tab.")
        _jank_lbl.setWordWrap(True)
        _jank_lbl.setOpenExternalLinks(True)            # ".jank file" → the guide on cjre.pl
        _jank_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        gen_lay.addWidget(_jank_lbl)
        _jank_row = QHBoxLayout()
        _jank_btn = QPushButton("Import .jank…")
        _jank_btn.setAutoDefault(False)
        # The main action: big (taller, larger text, fills the row).
        _jank_btn.setMinimumHeight(42)
        _jf = _jank_btn.font(); _jf.setPointSizeF(_jf.pointSizeF() * 1.2); _jank_btn.setFont(_jf)

        def _do_jank(path=None):
            from ..features import jank
            # Refresh the Practice tab's Installed Banks list after the import.
            ref = getattr(self, "_refresh_banks_cb", None)
            if path:
                jank.import_jank(path, parent=self, on_done=ref)
            else:
                jank.import_jank_dialog(parent=self, on_done=ref)
        _jank_btn.clicked.connect(lambda: _do_jank())
        _jank_row.addWidget(_jank_btn, 1)
        # Secondary: small, on the right.
        _jank_build = QPushButton("Build .jank…")
        _jank_build.setAutoDefault(False)
        _bf = _jank_build.font(); _bf.setPointSizeF(_bf.pointSizeF() * 0.85); _jank_build.setFont(_bf)
        _jank_build.setFixedHeight(24)
        _jank_build.setToolTip("Pack .qb banks, lecture tag maps (.json), rephrasings (.rp) "
                               "and decks (.apkg) into one .jank to share.")

        def _do_build():
            from ..features import jank
            jank.packager_dialog(parent=self)
        _jank_build.clicked.connect(_do_build)
        gen_lay.addLayout(_jank_row)
        _build_row = QHBoxLayout()                    # below Import, small, on the right
        _build_row.addStretch()
        _build_row.addWidget(_jank_build)
        gen_lay.addLayout(_build_row)
        self._install_file_drop(gen_lay.parentWidget(), (".jank", ".tgz", ".tar.gz"),
                                "Drop to import the bundle", lambda ps: _do_jank(ps[0]))

        self._aot = QCheckBox("Keep Anki window always on top")
        self._aot.setChecked(bool(self.cfg.get("always_on_top", False)))

        def on_aot(_state):
            self.cfg["always_on_top"] = self._aot.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
            glass._apply_always_on_top(self._aot.isChecked())

        self._aot.stateChanged.connect(on_aot)
        app_win_lay.addWidget(self._aot)

        self._gear = QCheckBox("Settings button in the top-right corner of the main window")
        _gear_key = ("main_settings_button_win" if sys.platform.startswith("win")
                     else "main_settings_button")
        from ..features import settings_button as _sb
        self._gear.setChecked(_sb.want_button())

        def on_gear(_state):
            self.cfg[_gear_key] = self._gear.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
            try:
                from ..features import settings_button
                settings_button.apply(self._gear.isChecked())
            except Exception:
                pass

        self._gear.stateChanged.connect(on_gear)
        app_win_lay.addWidget(self._gear)

        self._deck_stats = QCheckBox(
            "Show review history chart on the deck screen (Reviews plot)")
        self._deck_stats.setChecked(bool(self.cfg.get("deck_stats", False)))

        def on_deck_stats(_state):
            self.cfg["deck_stats"] = self._deck_stats.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
            # Re-RENDER the deck browser, not just reload the webview: a plain
            # webview reload() re-shows the same HTML and never re-runs the
            # webview_will_set_content hook where the stats block is added/removed,
            # so the toggle appeared to "stick" only after a restart. refresh()
            # calls stdHtml and re-fires the hook, applying the change live.
            try:
                db = getattr(mw, "deckBrowser", None)
                if db is not None and getattr(mw, "state", None) == "deckBrowser":
                    db.refresh()
            except Exception:
                pass

        self._deck_stats.stateChanged.connect(on_deck_stats)
        app_win_lay.addWidget(self._deck_stats)

        self._tray = QCheckBox("Menu-bar icon + keep running in the tray when the window is closed")
        self._tray.setToolTip(
            "On: shows the menu-bar icon (tray menu), and closing the window (red X) hides "
            "Anki there — it keeps running; click the icon or the Dock to reopen.\n"
            "Off: no menu-bar icon; the window behaves like a native app — the red X closes it and quits Anki."
        )
        self._tray.setChecked(bool(self.cfg.get("tray_minimize", False)))

        def on_tray(_state):
            self.cfg["tray_minimize"] = self._tray.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
            # The menu-bar icon follows this setting (see tray._tray_should_show).
            tray._apply_tray(tray._tray_should_show())

        self._tray.stateChanged.connect(on_tray)
        app_win_lay.addWidget(self._tray)

        self._tray_login = QCheckBox("Open Janki to the tray at login")
        self._tray_login.setToolTip(
            "Launch Janki automatically when you log in and start it minimized to the "
            "menu-bar/tray (macOS)."
        )
        self._tray_login.setChecked(bool(self.cfg.get("open_to_tray_on_login", False)))

        def on_tray_login(_state):
            on = self._tray_login.isChecked()
            self.cfg["open_to_tray_on_login"] = on
            mw.addonManager.writeConfig(__name__, self.cfg)
            tray.set_login_item(on)
            if on:
                tray._apply_tray(True)   # ensure a tray target exists to launch into

        self._tray_login.stateChanged.connect(on_tray_login)
        app_win_lay.addWidget(self._tray_login)

        # Support: one block of text to paste back when something looks wrong on
        # someone else's machine (glass tint, drawing glitches, …)
        try:
            from aqt.qt import QPushButton as _QPB, QApplication as _QApp
            _diag = _QPB("Copy diagnostics")
            _diag.setToolTip("Copies details about this computer, Anki and Janki's window "
                             "settings, to send when reporting a problem. No cards or "
                             "personal data.")
            def _copy_diag():
                try:
                    from ..util import diagnostics as _dg
                    _QApp.clipboard().setText(_dg.support_report())
                    from aqt.utils import tooltip
                    tooltip("Diagnostics copied — paste them into your message.", parent=self)
                except Exception as _e:
                    log("copy diagnostics: %s" % _e)
            _diag.clicked.connect(_copy_diag)
            app_win_lay.addWidget(_diag)
        except Exception as _e:
            log("diagnostics button: %s" % _e)

        # Janki's own in-page controller reader (d-pad → arrows, A → Enter). Off for
        # people whose Contanki already reads the pad: both acting = a double input.
        self._padin = QCheckBox("Janki controller input")
        self._padin.setToolTip(
            "Janki reads your game controller in its pages (d-pad moves, A selects). "
            "Turn this off if you use Contanki and each press counts twice.")
        self._padin.setChecked(bool(self.cfg.get("pad_input", True)))

        def on_padin(_state):
            on = self._padin.isChecked()
            self.cfg["pad_input"] = on
            mw.addonManager.writeConfig(__name__, self.cfg)
            js = ("window.__jkPadOff=0;window.__jkPadStart&&window.__jkPadStart();" if on else
                  "window.__jkPadOff=1;window.__jkPadStop&&window.__jkPadStop();")
            for v in (getattr(mw, "web", None), getattr(mw, "bottomWeb", None),
                      getattr(getattr(mw, "toolbar", None), "web", None)):
                try:
                    if v is not None:
                        v.eval(js)
                except Exception:
                    pass

        self._padin.stateChanged.connect(on_padin)
        cap_lay.addWidget(self._padin)

        # Focus-independent controller (IOKit HID) — drives Anki from a gamepad in
        # caption mode even when another app is focused/fullscreen.
        self._hid = QCheckBox("Controller input while Anki isn't focused")
        self._hid.setToolTip(
            "Rate cards with a game controller even when another app is in front. "
            + ("macOS asks for Input Monitoring permission the first time."
               if sys.platform == "darwin" else ""))
        self._hid.setChecked(bool(self.cfg.get("hid_controller", False)))

        def on_hid(_state):
            if self._hid.isChecked() and sys.platform == "darwin" \
                    and not self.cfg.get("hid_controller", False):
                from aqt.qt import QMessageBox
                box = QMessageBox(self)
                box.setWindowTitle("Janki")
                box.setText("Use your controller while Anki is in the background?")
                box.setInformativeText(
                    "macOS will ask you to give Anki Input Monitoring access. Janki "
                    "uses it only to read your game controller's buttons, so it can "
                    "rate cards while another app is in front (e.g. Caption mode over "
                    "a video).\n\nJanki doesn't read your keyboard or mouse with it, "
                    "and nothing is recorded or sent anywhere.")
                ok = box.addButton("Continue", QMessageBox.ButtonRole.AcceptRole)
                box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
                box.exec()
                if box.clickedButton() is not ok:
                    self._hid.blockSignals(True)
                    self._hid.setChecked(False)
                    self._hid.blockSignals(False)
                    return
            self.cfg["hid_controller"] = self._hid.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
            if self._hid.isChecked():
                gamepad._start_hid_monitor()   # prompts for Input Monitoring on first open
            # turning off takes effect next launch (the HID runloop thread is
            # daemon and torn down on quit)

        self._hid.stateChanged.connect(on_hid)
        cap_lay.addWidget(self._hid)             # Focus → Caption

        # AMBOSS integrations: frost the hover tip and auto-hide the QBank box when
        # the window is too narrow. One toggle governs both effects; uncheck it if
        # the AMBOSS tooltip flickers on your setup.
        self._amboss = QCheckBox(
            "AMBOSS integrations (frost hover tip + auto-hide QBank box)")
        self._amboss.setChecked(bool(self.cfg.get("amboss_tooltip_frost", True))
                                or bool(self.cfg.get("amboss_qbank_autohide", True)))

        def on_amboss(_state):
            on = self._amboss.isChecked()
            self.cfg["amboss_tooltip_frost"] = on
            self.cfg["amboss_qbank_autohide"] = on
            mw.addonManager.writeConfig(__name__, self.cfg)
            amboss._frost_amboss_tooltip()          # apply or remove the tip frost
            try:
                if mw.state == "deckBrowser":
                    mw.deckBrowser.refresh()         # re-apply/clear QBank autohide
            except Exception:
                pass

        self._amboss.stateChanged.connect(on_amboss)
        app_text_lay.addWidget(self._amboss)          # Appearance → Text

        # Better Manki: restyled muscle cards + focused-first new-card order. Only shown
        # where it has been set up (a seed in user_files), i.e. the dev collection.
        from ..features import better_manki
        if better_manki.available():
            self._better_manki = QCheckBox("Better Manki (muscle cards: pictures beside "
                                           "the text, focused cards first)")
            self._better_manki.setToolTip(
                "Unchecking restores the Manki muscle cards' original look, deck options "
                "preset and new-card order. Review history is never changed.")
            self._better_manki.setChecked(better_manki.is_on())

            def on_better_manki():
                better_manki.set_enabled(self._better_manki.isChecked())

            self._better_manki.stateChanged.connect(on_better_manki)
            app_text_lay.addWidget(self._better_manki)    # Appearance → Text

        # Auto photo size: shrink card photos to fit the visible window (focus.py,
        # fit_images; a deck with its own zoom keeps that instead).
        self._fit_images = QCheckBox("Auto photo size (fit card photos to the window)")
        self._fit_images.setToolTip(
            "Shrinks photos on cards so they fit inside the visible window. Decks you've "
            "zoomed yourself keep their zoom.")
        self._fit_images.setChecked(bool(self.cfg.get("fit_images", True)))

        def _fit_images_changed(_s):
            self.cfg["fit_images"] = bool(self._fit_images.isChecked())
            mw.addonManager.writeConfig(__name__, self.cfg)
            try:
                from ..features import focus as _f
                _f._apply_card_zoom()          # the current card follows right away
            except Exception:
                pass
        self._fit_images.stateChanged.connect(_fit_images_changed)
        app_text_lay.addWidget(self._fit_images)        # Appearance → Text

        # Onigiri: cards take Onigiri's main "Text" font so they match its theming.
        from ..util import compat as _compat_f
        if _compat_f.onigiri_on():
            self._oni_card_font = QCheckBox("Card font follows Onigiri (its main Text font)")
            self._oni_card_font.setToolTip(
                "While Onigiri is enabled, card text uses the font chosen in Onigiri "
                "Settings → Text, instead of Janki's card font.")
            self._oni_card_font.setChecked(bool(self.cfg.get("onigiri_card_font", True)))

            def _oni_card_font_changed(_s):
                self.cfg["onigiri_card_font"] = bool(self._oni_card_font.isChecked())
                mw.addonManager.writeConfig(__name__, self.cfg)
                try:
                    glass._reload_all_webviews()
                except Exception:
                    pass
            self._oni_card_font.stateChanged.connect(_oni_card_font_changed)
            app_text_lay.addWidget(self._oni_card_font)    # Appearance → Text

        # --- Glass patch / uninstall ----------------------------------------
        # On stock Anki the glass needs a small patch to Anki's own files (applied
        # automatically). This lets you cleanly REMOVE it: restore the original
        # files, delete backups/cache, and stop the auto-re-patch — the correct way
        # to undo everything before removing the add-on.
        # Patch controls only in the glass edition (the safe edition never patches).
        # Always shown on macOS: when Janki can't patch this Anki, the button is greyed
        # out with the reason (it used to vanish, leaving "nothing in Settings").
        _pstate = stock_selfheal.patch_state()
        _why_not = stock_selfheal.unsupported_reason()
        if sys.platform == "darwin" and not SAFE:
            _patch_note = QLabel(
                "Glass patch: Janki patches Anki's own files so the frosted glass "
                "can work (originals are backed up). Remove it before uninstalling "
                "the add-on so Anki is left clean."
            )
            _patch_note.setWordWrap(True)
            _patch_note.setStyleSheet("color: gray; margin-top: 8px;")
            gen_lay.addWidget(_patch_note)

            self._patch_btn = QPushButton()
            self._patch_btn.setStyleSheet(
                "QPushButton{background-color:#6e5250;color:white;border:none;"
                "padding:5px 12px;border-radius:5px;}"
                "QPushButton:hover{background-color:#7c5d5b;}")

            _why_lbl = QLabel(_why_not)
            _why_lbl.setWordWrap(True)
            _why_lbl.setStyleSheet("color:#ff9d8a;")
            _why_lbl.setVisible(bool(_why_not))

            def _refresh_patch_btn():
                st = stock_selfheal.patch_state()
                self._patch_btn.setText(
                    "Restore stock Anki (remove glass patch)" if st == "patched"
                    else "Apply glass patch to Anki")
                self._patch_btn.setEnabled(st != "unsupported"
                                           and not stock_selfheal.anki_too_old())

            def _on_patch_btn():
                from aqt.qt import QMessageBox
                if stock_selfheal.patch_state() == "patched":
                    m = QMessageBox(self)
                    m.setWindowTitle("Restore stock Anki")
                    m.setText("Remove Janki's glass patch and restore Anki's "
                              "original files?")
                    m.setInformativeText(
                        "Turns the frosted glass off and stops it re-applying. After "
                        "you restart Anki, you can safely remove the Janki add-on "
                        "from Tools → Add-ons and nothing will be left behind.")
                    yes = m.addButton("Restore & disable",
                                      QMessageBox.ButtonRole.AcceptRole)
                    m.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
                    m.exec()
                    if m.clickedButton() is not yes:
                        return
                    self.cfg["stock_selfheal"] = False
                    mw.addonManager.writeConfig(__name__, self.cfg)
                    n = stock_selfheal.unpatch(purge=True)
                    _refresh_patch_btn()
                    r = QMessageBox(self)
                    r.setWindowTitle("Janki")
                    r.setText(f"Restored {n} file(s) to stock Anki.")
                    r.setInformativeText(
                        "Quit and reopen Anki — the glass is off and won't re-apply. "
                        "You can now remove the Janki add-on whenever you like.")
                    q = r.addButton("Quit Anki now", QMessageBox.ButtonRole.AcceptRole)
                    r.addButton("Later", QMessageBox.ButtonRole.RejectRole)
                    r.exec()
                    if r.clickedButton() is q:
                        mw.close()
                else:
                    self.cfg["stock_selfheal"] = True
                    mw.addonManager.writeConfig(__name__, self.cfg)
                    # Clear any recorded crash for this build so the retry actually
                    # runs (otherwise the crash-guard back-off would skip it).
                    problems = stock_selfheal.apply_now()   # patch + restart prompt
                    _refresh_patch_btn()
                    if problems:                            # always say what happened
                        w = QMessageBox(self)
                        w.setWindowTitle("Glass patch")
                        w.setText("The glass patch wasn't applied.")
                        w.setInformativeText("\n\n".join(
                            p[:1].upper() + p[1:] for p in problems))
                        w.exec()

            _refresh_patch_btn()
            self._patch_btn.clicked.connect(_on_patch_btn)
            gen_lay.addWidget(self._patch_btn)
            gen_lay.addWidget(_why_lbl)

        # --- Windows glass on/off ---------------------------------------------
        # Windows counterpart of the Mac "Apply glass patch" button: installs (or removes)
        # the pre-launch hook, clears a crash-guard lock, and restarts Anki.
        if sys.platform.startswith("win"):
            from ..platform.win import preboot as _pb
            from ..util import config as _jc
            _wg_note = QLabel("")
            _wg_note.setWordWrap(True)
            _wg_note.setStyleSheet("color: gray; margin-top: 8px;")
            gen_lay.addWidget(_wg_note)
            self._wglass_btn = QPushButton()
            self._wglass_btn.setStyleSheet(
                "QPushButton{background-color:#4f5b75;color:white;border:none;"
                "padding:5px 12px;border-radius:5px;}"
                "QPushButton:hover{background-color:#5b6886;}")

            def _wg_on():
                return _pb.active() and bool(self.cfg.get("win_glass", True))

            def _refresh_wglass():
                if _wg_on():
                    _wg_note.setText("See-through glass is on. Turning it off makes the "
                                     "window solid (a little faster on slow machines).")
                    self._wglass_btn.setText("Turn off see-through glass")
                else:
                    _wg_note.setText("See-through glass is off. Turning it on sets up a "
                                     "small start-up hook for Anki (no admin, nothing of "
                                     "Anki's changed) and restarts Anki.")
                    self._wglass_btn.setText("Turn on see-through glass (restarts Anki)")

            def _restart_anki(env_on):
                from ..platform.win import shell as _wsh
                import os as _os
                if env_on:
                    _os.environ.update(_pb._ENV)
                else:
                    for k in _pb._ENV:
                        _os.environ.pop(k, None)
                _jc.confirm_win_glass()
                _wsh.relaunch_after_exit()
                mw.unloadProfileAndExit()

            def _on_wglass():
                from aqt.utils import askUser, showWarning
                if _wg_on():
                    if not askUser("Turn off the see-through glass and restart Anki?",
                                   parent=self, title="Janki"):
                        return
                    self.cfg["win_glass"] = False
                    mw.addonManager.writeConfig(__name__, self.cfg)
                    _pb.uninstall()
                    _restart_anki(False)
                else:
                    self.cfg["win_glass"] = True
                    mw.addonManager.writeConfig(__name__, self.cfg)
                    _jc.reset_win_glass_failure()
                    if not _pb.install():
                        showWarning("Couldn't set up the glass start-up hook on this "
                                    "Anki install.", parent=self)
                        return
                    if askUser("Glass is set up. Restart Anki now to turn it on?",
                               parent=self, title="Janki"):
                        _restart_anki(True)
                _refresh_wglass()

            _refresh_wglass()
            self._wglass_btn.clicked.connect(_on_wglass)
            gen_lay.addWidget(self._wglass_btn)
            # Superseded by the Rendering switch below (Fast ↔ See-through).
            _wg_note.setVisible(False)
            self._wglass_btn.setVisible(False)

            # Rendering: Fast keeps Anki's GPU rendering (solid window + Janki-painted
            # blur); See-through renders in software so Windows can show a clear window
            # and its own Acrylic blur. Switching rewrites the start-up hook + restarts.
            _rm_row = QHBoxLayout()
            _rm_lbl = QLabel("Rendering")
            self._rm_box = QComboBox()
            self._rm_box.addItem("Fast (GPU) — smoothest", "gpu")
            self._rm_box.addItem("See-through glass (software)", "software")
            self._rm_box.setCurrentIndex(1 if _pb.render_mode() == "software" else 0)
            self._rm_box.setToolTip(
                "Fast: Anki keeps using the graphics card; the glass look (wallpaper or "
                "Live blur) is painted by Janki. See-through: truly clear window and "
                "Windows' own blur, but everything renders on the CPU (slower).")

            def _on_rm(_i):
                from aqt.utils import askUser
                mode = self._rm_box.currentData()
                self.cfg["win_render"] = mode
                mw.addonManager.writeConfig(__name__, self.cfg)
                _pb.install()      # both modes: launch stand-in, deferred audio
                if askUser("Restart Anki now to switch rendering?", parent=self,
                           title="Janki"):
                    _restart_anki(mode == "software")
            self._rm_box.currentIndexChanged.connect(_on_rm)
            _rm_row.addWidget(_rm_lbl)
            _rm_row.addWidget(self._rm_box)
            _rm_row.addStretch()
            gen_lay.addLayout(_rm_row)

            # Windows' frosted blur behind the glass. Where Windows can't draw it (VMs,
            # transparency effects off) it shows as solid grey — "Auto" skips it there.
            from aqt.qt import QComboBox as _QCB  # noqa
            from ..platform.win import dwm as _dwm
            _bd_row = QHBoxLayout()
            _bd_lbl = QLabel("Windows frosted blur")
            _bd_lbl.setToolTip("Auto: Windows' own blur where it works, otherwise Janki blurs "
                               "your wallpaper behind the window (like Mica). On: always "
                               "Windows' blur (solid grey where Windows can't draw it). "
                               "Off: fully see-through.")
            self._bd_box = _QCB()
            _modes = (("Auto", "auto"), ("Wallpaper blur (fastest)", "wallpaper"),
                      ("Live (frosts windows behind)", "live"),
                      ("Windows blur", "on"), ("Off", "off"))
            for _t, _v in _modes:
                self._bd_box.addItem(_t, _v)
            _cur = str(self.cfg.get("win_backdrop", "auto")).lower()
            _vals = [v for _t, v in _modes]
            self._bd_box.setCurrentIndex(_vals.index(_cur) if _cur in _vals else 0)
            _bd_hint = QLabel("")
            _bd_hint.setStyleSheet("color: gray;")

            def _bd_hint_text():
                if _dwm.backdrop_mode() == "live":
                    _bd_hint.setText("(hides Anki from screenshots & screen sharing)")
                elif _dwm.backdrop_wanted():
                    _bd_hint.setText("(Windows blur)")
                elif _dwm.janki_blur_wanted():
                    _bd_hint.setText("(Janki's wallpaper blur%s)" % (
                        " — virtual machine" if _dwm.is_virtual_machine() else ""))
                else:
                    _bd_hint.setText("(off)")

            def _on_bd(_i):
                self.cfg["win_backdrop"] = self._bd_box.currentData()
                mw.addonManager.writeConfig(__name__, self.cfg)
                _bd_hint_text()
                try:
                    glass._reapply_native()
                    glass._restyle_glass_dialogs()
                except Exception:
                    pass
            self._bd_box.currentIndexChanged.connect(_on_bd)
            _bd_hint_text()
            _bd_row.addWidget(_bd_lbl)
            _bd_row.addWidget(self._bd_box)
            _bd_row.addWidget(_bd_hint)
            _bd_row.addStretch()
            gen_lay.addLayout(_bd_row)

            # ONE "Window glass" choice replaces the two rows above (Rendering ×
            # frosted blur): they depended on each other — several pairs made no sense
            # (e.g. "Off" = see-through only in software mode, solid in Fast) and the
            # restart rules weren't visible. Each choice here is a complete look.
            for _w in (_rm_lbl, self._rm_box, _bd_lbl, self._bd_box, _bd_hint):
                _w.setVisible(False)
            _looks = (
                ("See-through + blur", "software", "auto",
                 "Truly clear window with a frosted blur (Windows' own, or Janki's "
                 "wallpaper blur where Windows can't draw it, e.g. in a VM). Renders on "
                 "the CPU — a bit slower."),
                ("Wallpaper blur", "gpu", "wallpaper",
                 "Uses the graphics card. Janki paints your blurred wallpaper behind "
                 "the window — looks like glass, smoothest."),
                ("Live blur", "gpu", "live",
                 "Uses the graphics card. Janki blurs the windows behind Anki "
                 "(Anki is hidden from screenshots and screen sharing while on)."),
                ("Solid", "gpu", "off", "No glass — a plain dark window."),
            )

            def _cur_look():
                r = _pb.render_mode()
                b = str(self.cfg.get("win_backdrop", "auto")).lower()
                for i, (_t, rr, bb, _d) in enumerate(_looks):
                    if rr == r and (bb == b or (r == "software" and bb == "auto"
                                                and b in ("on", "wallpaper", "live", "off"))):
                        return i
                return 0 if r == "software" else 2
            _lk_row = QHBoxLayout()
            _lk_lbl = QLabel("Window glass")
            self._lk_box = _QCB()
            # Short tags so the right pick is obvious (in a VM Windows can't blur, so
            # Live is the one that shows what's behind)
            _vm = False
            try:
                _vm = _dwm.is_virtual_machine()
            except Exception:
                pass
            # (no "See-through, clear": fully clear pixels let clicks fall through
            # to whatever is behind, so the window couldn't be grabbed or focused)
            _tags = ["", "fastest", "recommended", ""]
            for (_t, _r, _b, _d), _tg in zip(_looks, _tags):
                self._lk_box.addItem(_t + ("  —  " + _tg if _tg else ""))
                self._lk_box.setItemData(self._lk_box.count() - 1, _d,
                                         Qt.ItemDataRole.ToolTipRole)
            self._lk_box.setCurrentIndex(_cur_look())
            _lk_hint = QLabel("")
            _lk_hint.setWordWrap(True)
            _lk_hint.setStyleSheet("color: gray;")

            def _lk_hint_text(extra=""):
                i = self._lk_box.currentIndex()
                _lk_hint.setText(_looks[i][3] + (("  " + extra) if extra else ""))

            def _on_lk(i):
                from aqt.utils import askUser
                _t, mode, bd, _d = _looks[i]
                # this launch's rendering (a Fast launch runs without the hook, so
                # running_mode() is empty there)
                was = _pb.running_mode() or ("software" if _pb.active() else "gpu")
                self.cfg["win_render"] = mode
                self.cfg["win_backdrop"] = bd
                self.cfg["win_glass"] = True
                mw.addonManager.writeConfig(__name__, self.cfg)
                # any pick clears a crash-guard failure: while it's set, ALL glass is
                # off (even the painted Fast looks), so a choice otherwise did nothing
                _jc.reset_win_glass_failure()
                _pb.install()      # both modes: launch stand-in, deferred audio
                if mode != was:
                    _lk_hint_text("Needs a restart.")
                    if askUser("“%s” needs Anki to restart. Restart now?" % _t,
                               parent=self, title="Janki"):
                        _restart_anki(mode == "software")
                        return
                else:
                    _lk_hint_text()
                    try:                       # same rendering: switch the look live
                        glass._reapply_native()
                        glass._restyle_glass_dialogs()
                    except Exception:
                        pass
            self._lk_box.currentIndexChanged.connect(_on_lk)
            _lk_hint_text()
            # The Windows "patch" button: clears a crash-guard lock, (re)installs the
            # See-through hook when that look is chosen, and restarts.
            self._lk_fix = QPushButton("Re-apply glass")
            self._lk_fix.setToolTip("Clears a glass lock left by an interrupted launch, "
                                    "reinstalls the see-through hook if needed, and "
                                    "restarts Anki.")

            def _on_lk_fix():
                from aqt.utils import askUser, showWarning
                _jc.reset_win_glass_failure()
                self.cfg["win_glass"] = True
                mw.addonManager.writeConfig(__name__, self.cfg)
                sw = _pb.render_mode() == "software"
                if sw and not _pb.install():
                    showWarning("Couldn't set up the see-through start-up hook on this "
                                "Anki install.", parent=self)
                    return
                if askUser("Glass is re-applied. Restart Anki now?", parent=self,
                           title="Janki"):
                    _restart_anki(sw)
            self._lk_fix.clicked.connect(_on_lk_fix)
            _lk_row.addWidget(_lk_lbl)
            _lk_row.addWidget(self._lk_box)
            _lk_row.addWidget(self._lk_fix)
            _lk_row.addStretch()
            gen_lay.addLayout(_lk_row)
            gen_lay.addWidget(_lk_hint)

            # □ → windowed fullscreen (covers the taskbar) instead of maximise
            self._wfs = QCheckBox("Windowed fullscreen: □ covers the whole screen "
                                  "(hides the taskbar)")
            self._wfs.setToolTip("The maximise button fills the entire screen as a "
                                 "borderless window, taskbar included. Click it again "
                                 "to go back to a normal window.")
            self._wfs.setChecked(bool(self.cfg.get("win_windowed_fullscreen", True)))

            def _on_wfs(on):
                self.cfg["win_windowed_fullscreen"] = bool(on)
                mw.addonManager.writeConfig(__name__, self.cfg)
            self._wfs.toggled.connect(_on_wfs)
            gen_lay.addWidget(self._wfs)

        # --- Older image occlusion cards: keep every other box covered -------
        self._iom = QCheckBox("Keep all masks on older image occlusion cards")
        self._iom.setToolTip("Image Occlusion Enhanced cards made in \"hide one\" mode "
                             "only cover their own box, so the other labels give answers "
                             "away. This keeps every box covered until you press Toggle "
                             "Masks. Changes the card templates only; syncs to your devices.")
        self._iom.setChecked(bool(self.cfg.get("io_keep_all_masks", True)))

        def _on_iom(on):
            self.cfg["io_keep_all_masks"] = bool(on)
            mw.addonManager.writeConfig(__name__, self.cfg)
            try:
                from ..features import io_masks
                n = io_masks.apply(mw.col, bool(on))
                tooltip(("Older image occlusion cards updated (%d note types)." % n)
                        if n else "Nothing to change.")
            except Exception as _e:
                log("io masks toggle: %s" % _e)
        self._iom.toggled.connect(_on_iom)
        gen_lay.addWidget(self._iom)

        # --- Tour ------------------------------------------------------------
        self._tour_btn = QPushButton("Take the Janki tour…")
        self._tour_btn.setToolTip("A short walk-through of where each feature lives.")
        self._tour_btn.setStyleSheet(
            "QPushButton{background-color:#4f5b75;color:white;border:none;"
            "padding:5px 12px;border-radius:5px;}"
            "QPushButton:hover{background-color:#5b6886;}"
            # visibly off when disabled (e.g. while Onigiri is enabled)
            "QPushButton:disabled{background-color:rgba(79,91,117,0.35);"
            "color:rgba(255,255,255,0.4);}")

        def _open_tour():
            from ..features import onboarding
            from aqt.qt import QTimer as _QTt
            self.close()                       # the tour runs on the main window
            _QTt.singleShot(150, onboarding.show_tour)
        self._tour_btn.clicked.connect(_open_tour)
        # The tour spotlights Janki's own deck list / toolbar, which Onigiri replaces.
        from ..util import compat as _compat_t
        if _compat_t.onigiri_on():
            self._tour_btn.setEnabled(False)
            self._tour_btn.setText("Janki tour (not available with Onigiri)")
            self._tour_btn.setToolTip("The tour walks through Janki's own screens, which Onigiri replaces, so it's off while Onigiri is enabled.")
        # The first-launch setup window again (calendar, hotkeys, controller, lectures).
        self._setup_btn = QPushButton("Janki setup…")
        self._setup_btn.setToolTip("Run the first-launch setup again: calendar, background "
                                   "hotkeys, controller and lecture map.")
        self._setup_btn.setStyleSheet(self._tour_btn.styleSheet())

        def _open_setup():
            from ..features import onboarding
            from aqt.qt import QTimer as _QTs
            self.close()
            _QTs.singleShot(150, onboarding.show)
        self._setup_btn.clicked.connect(_open_setup)
        gen_lay.addSpacing(8)                  # gap in the layout, not a QSS margin
        _tour_row = QHBoxLayout()
        _tour_row.addWidget(self._tour_btn, 1)     # side by side, sharing the width
        _tour_row.addWidget(self._setup_btn, 1)
        gen_lay.addLayout(_tour_row)

        # --- Updates --------------------------------------------------------
        # Janki auto-checks on launch; this is the manual trigger (moved here from
        # the Tools menu).
        _upd_note = QLabel("Janki checks for updates automatically on launch.")
        _upd_note.setWordWrap(True)
        _upd_note.setStyleSheet("color: gray; margin-top: 8px;")
        gen_lay.addWidget(_upd_note)
        self._upd_btn = QPushButton("Check for updates now  (v%s)"
                                    % updater._current_version())
        self._upd_btn.setStyleSheet(
            "QPushButton{background-color:#55585e;color:white;border:none;"
            "padding:5px 12px;border-radius:5px;}"
            "QPushButton:hover{background-color:#61646b;}")
        self._upd_btn.clicked.connect(lambda: updater.check(interactive=True))
        gen_lay.addWidget(self._upd_btn)
        if sys.platform == "win32":
            self._uninst_btn = QPushButton("Uninstall Janki…")
            self._uninst_btn.setStyleSheet(
                "QPushButton{background-color:#6e5250;color:white;border:none;"
                "padding:5px 12px;border-radius:5px;}"
                "QPushButton:hover{background-color:#7c5d5b;}")

            def _on_uninst():
                from ... import uninstall_janki
                self.close()
                uninstall_janki()
            self._uninst_btn.clicked.connect(_on_uninst)
            gen_lay.addWidget(self._uninst_btn)

        # --- Documentation --------------------------------------------------
        # Opens the Janki docs (README + guides) on cjre.pl in the browser.
        _doc_link = QLabel(
            '<a href="https://cjre.pl/ogle/janki" '
            'style="color:#6ab0ff; text-decoration:none;">📖 Documentation</a>')
        _doc_link.setOpenExternalLinks(True)
        _doc_link.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        _doc_link.setToolTip("Open the Janki documentation on GitHub")
        # Hot corner: rest the pointer in a screen corner to bring Anki forward.
        from aqt.qt import QComboBox as _HCB
        _hc_row = QHBoxLayout()
        _hc_row.addWidget(QLabel("Hot corner"))
        _hc = _HCB()
        for _k, _l in (("off", "Off"), ("top-left", "Top left"), ("top-right", "Top right"),
                       ("bottom-left", "Bottom left"), ("bottom-right", "Bottom right")):
            _hc.addItem(_l, _k)
        _hc.setCurrentIndex(max(0, _hc.findData(str(self.cfg.get("hot_corner", "off")))))
        _hc.setToolTip("Rest the pointer in this corner of the screen to bring Anki "
                       "forward. Click into it to keep it; otherwise it slips away "
                       "again when you move off.")

        def _hc_changed(_i):
            self.cfg["hot_corner"] = _hc.currentData()
            mw.addonManager.writeConfig(__name__, self.cfg)
            try:
                from ..features import hotcorner
                hotcorner.reload()
            except Exception:
                pass
        _hc.currentIndexChanged.connect(_hc_changed)
        _hc_row.addWidget(_hc)
        _hc_row.addStretch(1)
        _hc_note = QLabel("Rest the pointer in this screen corner and Anki comes forward. "
                          "Click in Anki to keep it; otherwise it slips away again.")
        _hc_note.setWordWrap(True)
        hc_lay.addWidget(_hc_note)                         # Focus → Hot corner
        hc_lay.addLayout(_hc_row)
        hc_lay.addStretch(1)

        # Calendar toolbar item: icon or the word.
        self._cal_icon = QCheckBox("Show Calendar as an icon in the toolbar")
        self._cal_icon.setChecked(bool(self.cfg.get("calendar_toolbar_icon", True)))

        def _cal_icon_changed(_s):
            self.cfg["calendar_toolbar_icon"] = bool(self._cal_icon.isChecked())
            mw.addonManager.writeConfig(__name__, self.cfg)
            try:
                mw.toolbar.draw()                # redraw the toolbar right away
            except Exception:
                pass
        self._cal_icon.stateChanged.connect(_cal_icon_changed)
        app_win_lay.addWidget(self._cal_icon)             # Appearance → Window

        # Onigiri keeps its own look on the deck list/overview; optionally let the
        # window glass show through its panels.
        from ..util import compat as _compat
        if _compat.onigiri_on():
            self._oni_glass = QCheckBox("Glass behind Onigiri (see-through dashboard)")
            self._oni_glass.setToolTip(
                "Onigiri's layout and colours stay as they are; its background panels "
                "become see-through so Janki's glass shows behind them.")
            self._oni_glass.setChecked(_compat.onigiri_glass())

            def _oni_glass_changed(_s):
                on = bool(self._oni_glass.isChecked())
                self.cfg["onigiri_glass"] = on        # dialog's copy (saved wholesale)
                _compat.set_onigiri_glass(on)
                try:
                    glass._reload_all_webviews()
                    from ..integrations import onigiri as _oni
                    _oni._sync_strip()
                except Exception:
                    pass
            self._oni_glass.stateChanged.connect(_oni_glass_changed)
            app_win_lay.addWidget(self._oni_glass)

        # Documentation link and "Anki Preferences…" share one row (the button is
        # added to it further down, where it's built).
        _doc_row = QHBoxLayout()
        _doc_row.setContentsMargins(0, 8, 0, 0)
        _doc_row.addWidget(_doc_link)
        # What's new: this version's release notes (also shown once after each update)
        _new_link = QLabel('<a href="#" style="color:#6ab0ff; text-decoration:none;">'
                           '✨ What\'s new</a>')
        _new_link.setToolTip("Release notes for this version of Janki")
        def _open_whats_new(_href=None):
            try:
                from ..features import whats_new
                whats_new.show()
            except Exception as _e:
                log("whats new: %s" % _e)
        _new_link.linkActivated.connect(_open_whats_new)
        _doc_row.addSpacing(14)
        _doc_row.addWidget(_new_link)
        _doc_row.addStretch()
        gen_lay.addLayout(_doc_row)

        # --- Mobile cards (iPad / iPhone) -----------------------------------
        # AnkiMobile can't run add-ons, so this bakes Janki's look into your note
        # types (OLED dark, serif, text animation), which syncs to the phone/iPad.
        # Originals are saved locally first; Revert restores them exactly.
        _mob_note = QLabel(
            "Apply Janki's look to your cards on AnkiMobile/AnkiDroid (OLED dark, "
            "serif, text animation). Edits your note types' styling — your originals "
            "are saved locally, and Revert restores them exactly. Sync afterwards; "
            "desktop is unaffected.")
        _mob_note.setWordWrap(True)
        _mob_note.setStyleSheet("color: gray;")
        app_mob_lay.addWidget(_mob_note)

        # Card font used on mobile. Changing it re-stamps the note types live if the
        # theming is already applied (so it shows on the next sync).
        _mfont_row = QHBoxLayout()
        _mfont_name = QLabel("Mobile card font")
        _mfont_name.setMinimumWidth(140)
        self._mob_font = QComboBox()
        for _lbl in mobilecards.FONTS:
            self._mob_font.addItem(_lbl, _lbl)
        _fi = self._mob_font.findData(mobilecards.current_font())
        self._mob_font.setCurrentIndex(_fi if _fi >= 0 else 0)

        def on_mob_font(_i):
            self.cfg["mobile_font"] = self._mob_font.currentData()
            mw.addonManager.writeConfig(__name__, self.cfg)
            if mobilecards.is_applied():
                mobilecards.restyle_font()
                tooltip("Mobile font updated — Sync to push it to your devices.")

        self._mob_font.currentIndexChanged.connect(on_mob_font)
        _mfont_row.addWidget(_mfont_name)
        _mfont_row.addWidget(self._mob_font)
        _mfont_row.addStretch()
        app_text_lay.insertLayout(1, _mfont_row)     # interface font, mobile font, animation

        # Tap feedback: the subtle ripple dot shown when you tap to reveal an answer
        # on mobile. Re-stamps the templates live (silent) so it lands on next sync.
        self._mob_tapfb = QCheckBox("Tap feedback (ripple dot on reveal) on mobile cards")
        self._mob_tapfb.setChecked(bool(self.cfg.get("mobile_tap_feedback", True)))

        def on_mob_tapfb(_s):
            self.cfg["mobile_tap_feedback"] = bool(self._mob_tapfb.isChecked())
            mw.addonManager.writeConfig(__name__, self.cfg)
            if mobilecards.is_applied():
                mobilecards.restamp_templates()
                tooltip("Mobile tap feedback updated — Sync to push it to your devices.")

        self._mob_tapfb.stateChanged.connect(on_mob_tapfb)
        app_mob_lay.addWidget(self._mob_tapfb)

        _mob_row = QHBoxLayout()
        self._mob_apply = QPushButton("Apply UI theming to mobile cards")
        self._mob_apply.setStyleSheet(
            "QPushButton{background-color:#55585e;color:white;border:none;"
            "padding:5px 12px;border-radius:5px;}"
            "QPushButton:hover{background-color:#61646b;}")
        self._mob_revert = QPushButton("Revert mobile theming")
        self._mob_revert.setStyleSheet(
            "QPushButton{background-color:#6e5250;color:white;border:none;"
            "padding:5px 12px;border-radius:5px;}"
            "QPushButton:hover{background-color:#7c5d5b;}"
            "QPushButton:disabled{background-color:#5a5a5a;color:#aaaaaa;}")

        def _refresh_mob():
            self._mob_revert.setEnabled(mobilecards.is_applied())

        def _on_mob_apply():
            mobilecards.apply_all()
            _refresh_mob()

        def _on_mob_revert():
            mobilecards.remove_all()
            _refresh_mob()

        self._mob_apply.clicked.connect(_on_mob_apply)
        self._mob_revert.clicked.connect(_on_mob_revert)
        _refresh_mob()
        _mob_row.addWidget(self._mob_apply)
        _mob_row.addWidget(self._mob_revert)
        app_mob_lay.addLayout(_mob_row)


        # === Rephrase =======================================================
        self._build_reword_tab(rw_import_lay, rw_mobile_lay, rw_exp_lay)
        try:
            self._build_hotkeys_tab(hk_lay)
        except Exception as _e:
            log("hotkeys tab failed: %s" % _e)

        # Push each page's controls to the top.
        for pl in (app_win_lay, app_text_lay, app_mob_lay, flare_lay, timer_lay, cap_lay,
                   pomo_lay, lock_lay,
                   prac_app_lay, prac_qb_lay, gen_lay,
                   rw_import_lay, rw_mobile_lay, rw_exp_lay, hk_lay):
            pl.addStretch()

        # Pin "Load Question Banks to Anki" to the bottom of the Question Bank page
        # (after the stretch, so it sits below the installed-banks list).
        prac_qb_lay.addWidget(_deck_btn)

        # Anki's own Preferences, on the Documentation row.
        _anki_prefs = QPushButton("Native Preferences…")
        _anki_prefs.setToolTip("Open Anki's own preferences (scheduling, sync, theme, "
                               "video driver…).")
        _anki_prefs.setStyleSheet(
            "QPushButton{background-color:#55585e;color:white;border:none;"
            "padding:5px 12px;border-radius:5px;}"
            "QPushButton:hover{background-color:#61646b;}")

        def _open_anki_prefs():
            try:
                mw.onPrefs()
            except Exception as _e:
                log("anki prefs: %s" % _e)
        _anki_prefs.clicked.connect(_open_anki_prefs)
        _doc_row.addWidget(_anki_prefs)

        # Windows hides Anki's menu bar (Alt shows it): Tools → Add-ons, one click away.
        if sys.platform.startswith("win"):
            _addons_btn = QPushButton("Add-ons…")
            _addons_btn.setToolTip("Open Anki's add-ons manager (install, enable, configure).")
            _addons_btn.setStyleSheet(_anki_prefs.styleSheet())

            def _open_addons():
                try:
                    from aqt.addons import onAddonsDialog
                    onAddonsDialog(mw)
                except Exception as _e:
                    log("addons dialog: %s" % _e)
            _addons_btn.clicked.connect(_open_addons)
            _doc_row.addWidget(_addons_btn)

        # No Close button — the window's own close (red X / Esc) ends the dialog. Save
        # the Lectures fields however it closes (finished fires for accept AND reject).
        def _save_on_close(*_a):
            for _fn in getattr(self, "_lecture_savers", []):
                try:
                    _fn()
                except Exception as _e:
                    log("lecture save failed: %s" % _e)

        self.finished.connect(_save_on_close)

        # Fit the window HEIGHT to the currently-shown tab so a short tab doesn't leave
        # a tall window with empty space at the bottom. QTabWidget's own sizeHint /
        # minimumSizeHint aggregate the MAX over all pages (Qt ignores per-page size
        # policy here), so the only reliable way is to measure the current tab's real
        # content height ourselves — recursing through the nested tab groups — and pin
        # the outer tab widget to it with setFixedHeight (which overrides that min).
        from aqt.qt import QTimer
        tabws = [tabs, app_tabs, prac_tabs, focus_tabs, rw_tabs]
        _lt = locals().get("lec_tabs")
        if _lt is not None:
            tabws.append(_lt)

        def _tabbar_h(tw):
            tb = tw.tabBar()
            return (tb.sizeHint().height() if tb else 0) + 10   # + frame/margins

        def _direct_nested(page):
            lay_ = page.layout() if page else None
            if lay_ is not None:
                for i in range(lay_.count()):
                    it = lay_.itemAt(i)
                    w = it.widget() if it else None
                    if isinstance(w, QTabWidget):
                        return w
            return None

        def _page_h(page):
            if page is None:
                return 0
            nested = _direct_nested(page)
            if nested is not None:                     # page hosts a nested group
                extra = 0                              # + rows beside it (e.g. the
                lay_ = page.layout()                   #   Disable animations button)
                for i in range(lay_.count()):
                    it = lay_.itemAt(i)
                    if it is not None and it.widget() is not nested:
                        extra += it.sizeHint().height() + lay_.spacing()
                return _eff_h(nested) + extra
            h = page.sizeHint().height()
            # Word-wrapped explanation labels: sizeHint guesses a wrap width, so it can
            # be far too tall (dead space under text-heavy pages like Rephrase) or too
            # short with a wide font (cropping). Height-for-width at the page's REAL
            # width is exact either way, so prefer it whenever the layout supports it.
            lay_ = page.layout()
            if lay_ is not None and lay_.hasHeightForWidth():
                w = page.width() if page.isVisible() and page.width() > 50 \
                    else max(200, tabs.width() - 24)
                hfw = lay_.totalHeightForWidth(w)
                if hfw > 0:
                    h = hfw
            return h + 6                               # small breathing room, no clipping

        def _eff_h(tw):
            return _page_h(tw.currentWidget()) + _tabbar_h(tw)

        from aqt.qt import QVariantAnimation, QEasingCurve as _Ease
        _fit_state = {"first": True, "anim": None}

        def _set_tabs_h(h):
            # Drive the tab area's height; the window follows it each frame, so it
            # grows/shrinks continuously instead of snapping (resizing the window
            # directly can't grow smoothly — Qt enforces the content's min height).
            tabs.setFixedHeight(int(h))
            self.layout().activate()
            self.resize(self.width(), self.sizeHint().height())
            glass.restyle_glass_dialog_now(self)   # keep the titlebar glassed every frame

        def _fit(*_a):
            try:
                self.layout().activate()
                target = _eff_h(tabs)
                if _fit_state["first"] or sys.platform.startswith("win"):
                    # initial open (and always on Windows, where animating the window
                    # size each frame stutters): size instantly
                    _fit_state["first"] = False
                    tabs.setFixedHeight(target)
                    self.layout().activate()
                    self.adjustSize()
                    self.resize(self.width(), self.sizeHint().height())
                    glass.restyle_glass_dialog(self)
                    return
                prev = _fit_state["anim"]
                if prev is not None:
                    prev.stop()
                start = tabs.height()
                if abs(target - start) < 2:
                    _set_tabs_h(target)
                    glass.restyle_glass_dialog(self)
                    return
                anim = QVariantAnimation(self)
                anim.setDuration(240)
                anim.setStartValue(float(start))
                anim.setEndValue(float(target))
                anim.setEasingCurve(_Ease.Type.OutCubic)
                anim.valueChanged.connect(lambda v: _set_tabs_h(v))

                def _end():
                    _set_tabs_h(target)
                    # Resizing the native window drops its glass (the titlebar goes
                    # opaque); re-assert tint/blur/transparent titlebar at the end.
                    glass.restyle_glass_dialog(self)
                anim.finished.connect(_end)
                _fit_state["anim"] = anim
                anim.start()
            except Exception:
                pass

        self._fit_tabs = _fit

        # Keyboard: ←/→ switch tabs on the focused bar; ↓ drops into the open tab's
        # sub-tabs (Appearance ▸ Window/Text/…), ↑ climbs back to the main tabs.
        from aqt.qt import QObject, QEvent, Qt as _KQt

        # Then ↓/↑ walk the page's controls (top to bottom), ←/→ adjust the focused
        # one (slider, number box, dropdown), Space toggles/presses; ↑ from the first
        # control returns to the tab row it came from.
        from aqt.qt import (QWidget as _QW, QAbstractButton as _QAB, QComboBox as _QCB,
                            QSlider as _QSL, QAbstractSpinBox as _QSB, QTabBar as _QTB,
                            QLineEdit as _QLE, QTextEdit as _QTE,
                            QPlainTextEdit as _QPTE, QAbstractItemView as _QIV,
                            QPoint as _QP)
        _NAV = (_QAB, _QCB, _QSL, _QSB)

        def _page_of(w):
            """(deepest current tab page containing w, its QTabWidget)."""
            best = (None, None)
            for tw in tabws:
                pg = tw.currentWidget()
                if pg is not None and (w is pg or pg.isAncestorOf(w)):
                    if best[0] is None or best[0].isAncestorOf(pg):
                        best = (pg, tw)
            return best

        def _controls(page):
            out = []
            for w in page.findChildren(_QW):
                if isinstance(w, _QTB) or not w.isVisible() or not w.isEnabled():
                    continue
                if isinstance(w, _NAV) or isinstance(w, (_QLE, _QIV)):
                    if w.focusPolicy() & _KQt.FocusPolicy.TabFocus or isinstance(w, _NAV):
                        out.append(w)
            def key(w):
                p = w.mapTo(self, _QP(0, 0))
                return (p.y() // 8, p.x())
            return sorted(out, key=key)

        def _spatial(obj, c, dx, dy):
            """Nearest control from obj in direction (dx, dy): must lie that way, and
            the score favours being straight ahead over being merely close."""
            from aqt.qt import QPoint as _P
            def ctr(w):
                p = w.mapTo(self, _P(0, 0))
                return p.x() + w.width() / 2.0, p.y() + w.height() / 2.0
            ox, oy = ctr(obj)
            best, score = None, None
            for w in c:
                if w is obj:
                    continue
                x, y = ctr(w)
                ax, ay = x - ox, y - oy
                along = ax * dx + ay * dy            # distance in the pressed direction
                if along <= 4:
                    continue
                side = abs(ax * dy) + abs(ay * dx)   # sideways offset
                sc = along + side * 5.0
                if score is None or sc < score:
                    best, score = w, sc
            return best

        def _focus(w):
            try:
                from ..features import sfx as _sfx
                _sfx.play("move")
            except Exception:
                pass
            w.setFocus(_KQt.FocusReason.TabFocusReason)
            try:
                sa = w.parent()
                while sa is not None and not hasattr(sa, "ensureWidgetVisible"):
                    sa = sa.parent()
                if sa is not None:
                    sa.ensureWidgetVisible(w)
            except Exception:
                pass

        class _TabKeys(QObject):
            def eventFilter(self_, obj, ev):
                if ev.type() != QEvent.Type.KeyPress or ev.modifiers() & (
                        _KQt.KeyboardModifier.ControlModifier
                        | _KQt.KeyboardModifier.MetaModifier
                        | _KQt.KeyboardModifier.AltModifier):
                    return False
                if _QW.keyboardGrabber() is not None:
                    return False                      # a hotkey is being recorded
                k = ev.key()
                if isinstance(obj, _QTB):
                    tw = next((t for t in tabws if t.tabBar() is obj), None)
                    if tw is None:
                        return False
                    if k == _KQt.Key.Key_Down:
                        sub = _direct_nested(tw.currentWidget())
                        if sub is not None:
                            _focus(sub.tabBar())
                            return True
                        c = _controls(tw.currentWidget())
                        if c:
                            _focus(c[0])
                        return True
                    if k == _KQt.Key.Key_Up and obj is not tabs.tabBar():
                        _focus(tabs.tabBar())
                        return True
                    return False
                # a control inside a page
                if isinstance(obj, (_QTE, _QPTE)):
                    return False                      # multi-line text keeps its arrows
                if k in (_KQt.Key.Key_Down, _KQt.Key.Key_Up):
                    if isinstance(obj, _QIV):
                        return False                  # lists move their own selection
                    page, tw = _page_of(obj)
                    if page is None:
                        return False
                    c = _controls(page)
                    if obj not in c:
                        return False
                    nxt = _spatial(obj, c, 0, 1 if k == _KQt.Key.Key_Down else -1)
                    if nxt is not None:
                        _focus(nxt)
                    elif k == _KQt.Key.Key_Up:
                        _focus(tw.tabBar())           # top of the page → back to its tabs
                    return True
                # ←/→ on plain buttons/checkboxes move sideways (grids like the sound
                # previews); sliders/dropdowns/number boxes keep ←/→ for adjusting
                if k in (_KQt.Key.Key_Left, _KQt.Key.Key_Right) and \
                        isinstance(obj, _QAB):
                    page, tw = _page_of(obj)
                    if page is not None:
                        c = _controls(page)
                        nxt = _spatial(obj, c, 1 if k == _KQt.Key.Key_Right else -1, 0)
                        if nxt is not None:
                            _focus(nxt)
                    return True
                if k in (_KQt.Key.Key_Left, _KQt.Key.Key_Right):
                    d = 1 if k == _KQt.Key.Key_Right else -1
                    if isinstance(obj, _QCB):
                        n = obj.count()
                        if n:
                            obj.setCurrentIndex(max(0, min(n - 1, obj.currentIndex() + d)))
                        return True
                    if isinstance(obj, _QSB):
                        obj.stepBy(d)
                        return True
                if k in (_KQt.Key.Key_Return, _KQt.Key.Key_Enter) and \
                        isinstance(obj, _QAB):
                    obj.click()
                    return True
                return False
        self._tab_keys = _TabKeys(self)
        for tw in tabws:
            try:
                tb = tw.tabBar()
                tb.setFocusPolicy(_KQt.FocusPolicy.StrongFocus)
                tb.installEventFilter(self._tab_keys)
            except Exception:
                pass
        for w in self.findChildren(_QW):
            if isinstance(w, _NAV):
                w.setFocusPolicy(_KQt.FocusPolicy.StrongFocus)   # macOS skips these
            if isinstance(w, _NAV + (_QLE, _QTE, _QPTE,
                                     _QIV)):
                w.installEventFilter(self._tab_keys)
        # a visible focus mark, since macOS draws none on styled controls
        self.setStyleSheet(self.styleSheet() + (
            "QCheckBox:focus,QRadioButton:focus{color:#cfe0ff;}"
            "QPushButton:focus,QToolButton:focus,QComboBox:focus,QAbstractSpinBox:focus"
            "{border:1px solid rgba(156,188,243,.8);border-radius:6px;}"
            "QSlider:focus{background:rgba(156,188,243,.10);border-radius:6px;}"))
        def _tab_sfx(_i):
            if self.isVisible():                 # not while Settings is being set up
                try:
                    from ..features import sfx as _sfx
                    _sfx.play("tab")
                except Exception:
                    pass
        for tw in tabws:
            try:
                tw.currentChanged.connect(lambda _i, f=_fit: QTimer.singleShot(0, f))
                tw.currentChanged.connect(_tab_sfx)
            except Exception:
                pass
        QTimer.singleShot(0, _fit)

        # Fade the incoming page in on every tab / subtab switch. The opacity effect is
        # removed once the fade ends, so pages render normally (and cheaply) at rest.
        from aqt.qt import QGraphicsOpacityEffect, QPropertyAnimation, QEasingCurve

        def _fade_in(tw, _i):
            page = tw.currentWidget()
            if page is None:
                return
            if sys.platform.startswith("win"):
                return          # opacity effects re-render the page in software: laggy
            try:
                old = getattr(page, "_jk_fade", None)
                if old is not None:
                    old.stop()
                eff = QGraphicsOpacityEffect(page)
                eff.setOpacity(0.0)
                page.setGraphicsEffect(eff)
                glass.restyle_glass_dialog_now(self)
                anim = QPropertyAnimation(eff, b"opacity", page)
                anim.setDuration(180)
                anim.setStartValue(0.0)
                anim.setEndValue(1.0)
                anim.setEasingCurve(QEasingCurve.Type.OutCubic)

                def _done(p=page, e=eff):
                    if p.graphicsEffect() is e:
                        p.setGraphicsEffect(None)
                    p._jk_fade = None
                    glass.restyle_glass_dialog(self)
                anim.finished.connect(_done)
                page._jk_fade = anim
                anim.start()
            except Exception:
                pass

        for tw in self.findChildren(QTabWidget):
            try:
                tw.currentChanged.connect(lambda i, t=tw: _fade_in(t, i))
            except Exception:
                pass

    def _install_file_drop(self, target, exts, label, on_drop) -> None:
        """Make `target` accept dropped files with one of `exts` (glass drop highlight while
        dragging); calls on_drop([paths])."""
        from aqt.qt import QObject, QEvent, QLabel, Qt
        if target is None:
            return
        try:
            light = glass._tint_is_light()
        except Exception:
            light = False
        ink = "0,0,0" if light else "255,255,255"
        overlay = QLabel(label, target)
        overlay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        overlay.setStyleSheet(
            "QLabel { background: rgba(%(i)s,0.08); border: 2px dashed rgba(%(i)s,0.45);"
            " border-radius: 12px; color: rgba(%(i)s,0.85); font-size: 15px; }" % {"i": ink})
        overlay.hide()

        def _paths(ev):
            md = ev.mimeData()
            if md is None or not md.hasUrls():
                return []
            return [u.toLocalFile() for u in md.urls()
                    if u.isLocalFile() and u.toLocalFile().lower().endswith(tuple(exts))]

        class _Drop(QObject):
            def eventFilter(self_, obj, ev):
                t = ev.type()
                if t in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
                    if _paths(ev):
                        ev.acceptProposedAction()
                        if not overlay.isVisible():
                            overlay.setGeometry(target.rect().adjusted(4, 4, -4, -4))
                            overlay.raise_()
                            overlay.show()
                        return True
                elif t == QEvent.Type.DragLeave:
                    overlay.hide()
                elif t == QEvent.Type.Drop:
                    overlay.hide()
                    ps = _paths(ev)
                    if ps:
                        ev.acceptProposedAction()
                        on_drop(ps)
                        return True
                return False

        target.setAcceptDrops(True)
        f = _Drop(self)
        target.installEventFilter(f)
        self.__dict__.setdefault("_drop_filters", []).append(f)

    def _install_rp_drop(self, report) -> None:
        """Drag a .rp (or .json/.txt/.rtf/.md) file anywhere onto the Rephrase tab to import
        it — same importer + report as the Import button. A glass drop highlight shows while
        a file is dragged over."""
        from aqt.qt import QObject, QEvent, QLabel, Qt
        from aqt.utils import tooltip
        target = getattr(self, "_rw_tabs", None)
        if target is None:
            return
        exts = (".rp", ".json", ".txt", ".rtf", ".md")
        try:
            light = glass._tint_is_light()
        except Exception:
            light = False
        ink = "0,0,0" if light else "255,255,255"
        overlay = QLabel("Drop to import rephrasings", target)
        overlay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        overlay.setStyleSheet(
            "QLabel { background: rgba(%(i)s,0.08); border: 2px dashed rgba(%(i)s,0.45);"
            " border-radius: 12px; color: rgba(%(i)s,0.85); font-size: 15px; }" % {"i": ink})
        overlay.hide()

        def _paths(ev):
            md = ev.mimeData()
            if md is None or not md.hasUrls():
                return []
            return [u.toLocalFile() for u in md.urls()
                    if u.isLocalFile() and u.toLocalFile().lower().endswith(exts)]

        class _Drop(QObject):
            def eventFilter(self_, obj, ev):
                t = ev.type()
                if t in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
                    if _paths(ev):
                        ev.acceptProposedAction()
                        if not overlay.isVisible():
                            overlay.setGeometry(target.rect().adjusted(4, 4, -4, -4))
                            overlay.raise_()
                            overlay.show()
                        return True
                elif t == QEvent.Type.DragLeave:
                    overlay.hide()
                elif t == QEvent.Type.Drop:
                    overlay.hide()
                    paths = _paths(ev)
                    if not paths:
                        return False
                    ev.acceptProposedAction()
                    try:
                        target.setCurrentIndex(0)          # show the Import subtab
                    except Exception:
                        pass
                    tot_imp, tot_skip, reasons = 0, 0, {}
                    for pth in paths:
                        try:
                            imp, skip, rs = reword.import_rp(pth)
                        except Exception as exc:
                            tooltip("Import failed (%s): %s" % (os.path.basename(pth), exc))
                            continue
                        tot_imp += imp
                        tot_skip += skip
                        for k, v in (rs or {}).items():
                            reasons[k] = reasons.get(k, 0) + v
                    if tot_imp or tot_skip:
                        report(tot_imp, tot_skip, reasons)
                    return True
                return False

        target.setAcceptDrops(True)
        self._rp_drop_filter = _Drop(self)
        target.installEventFilter(self._rp_drop_filter)

    def _build_lecture_sync_tab(self):
        """Lectures → Sync: calendar + lecture setup travel between computers with
        AnkiWeb sync, encrypted with a passphrase (src/system/data_sync.py)."""
        from aqt.qt import QWidget, QLineEdit, QPushButton
        from . import data_sync as _ds
        page = QWidget()
        lay = QVBoxLayout(page)
        on = QCheckBox("Sync calendar and lecture setup between computers")
        on.setChecked(bool(self.cfg.get("sync_janki_data", True)))
        lay.addWidget(on)
        what = QLabel("Rides along with AnkiWeb sync: the calendar URL and settings, "
                      "calendar colours and class counts, the lecture spreadsheet, "
                      "source decks, exclusions and aliases. Everything is encrypted "
                      "first — AnkiWeb can't read the URL, the spreadsheet or even "
                      "the file names. Decks and cards already sync through Anki.")
        what.setWordWrap(True)
        lay.addWidget(what)
        row = QHBoxLayout()
        row.addWidget(QLabel("Passphrase:"))
        pw = QLineEdit(_ds.passphrase())
        pw.setEchoMode(QLineEdit.EchoMode.Password)
        pw.setPlaceholderText("set earlier — retype it here to show it" if _ds.has_key()
                              and not _ds.passphrase() else "same on every computer")
        row.addWidget(pw, 1)
        eye = QPushButton("Show")
        eye.setCheckable(True)

        def show_pw(v):
            pw.setEchoMode(QLineEdit.EchoMode.Normal if v else QLineEdit.EchoMode.Password)
            eye.setText("Hide" if v else "Show")
        eye.toggled.connect(show_pw)
        row.addWidget(eye)
        save_btn = QPushButton("Set")
        save_btn.setEnabled(False)
        pw.textChanged.connect(lambda t: save_btn.setEnabled(
            bool(t.strip()) and t.strip() != _ds.passphrase()))
        row.addWidget(save_btn)
        lay.addLayout(row)
        hint = QLabel("Stays on this computer — it's never sent to AnkiWeb. "
                      "Changing it means setting the new one on every computer.")
        hint.setWordWrap(True)
        hint.setEnabled(False)
        lay.addWidget(hint)
        status = QLabel(_ds.status())
        status.setWordWrap(True)
        status.setStyleSheet("color: #9cbcf3;")
        lay.addWidget(status)
        lay.addStretch(1)

        def set_pw():
            if not pw.text().strip():
                return
            if pw.text().strip() == _ds.passphrase():
                return
            _ds.set_passphrase(pw.text().strip())
            self.cfg = _cfg_raw_reload(self.cfg)
            save_btn.setEnabled(False)
            status.setText(_ds.status())
        save_btn.clicked.connect(set_pw)
        pw.returnPressed.connect(set_pw)

        def toggled(v):
            self.cfg["sync_janki_data"] = bool(v)
            mw.addonManager.writeConfig(__name__, self.cfg)
            for w in (pw, eye):
                w.setEnabled(bool(v))
            save_btn.setEnabled(bool(v) and bool(pw.text().strip())
                                and pw.text().strip() != _ds.passphrase())
            status.setText(_ds.status())
        on.toggled.connect(toggled)
        for w in (pw, eye):
            w.setEnabled(on.isChecked())
        return page

    def _build_lecture_calendar_tab(self, cal_section=None):
        """Lectures → Calendar: the calendar file/URL (from lectures.py) and how
        closely Practice questions must match a lecture."""
        from aqt.qt import QWidget
        page = QWidget()
        lay = QVBoxLayout(page)
        if cal_section is not None:
            lay.addWidget(cal_section)
            lay.addSpacing(10)
        # Practice button: how closely questions must match the lecture
        from aqt.qt import QComboBox
        pm_row = QHBoxLayout()
        pm_row.addWidget(QLabel("Practice questions:"))
        pm = QComboBox()
        pm.addItem("Lenient — related tags and wording", "lenient")
        pm.addItem("Strict — exact tag matches only", "strict")
        pm.setCurrentIndex(1 if self.cfg.get("practice_match", "lenient") == "strict" else 0)

        def pm_changed(_i):
            self.cfg["practice_match"] = pm.currentData()
            mw.addonManager.writeConfig(__name__, self.cfg)
        pm.currentIndexChanged.connect(pm_changed)
        pm_row.addWidget(pm)
        pm_row.addStretch(1)
        lay.addLayout(pm_row)
        lay.addStretch(1)
        return page

    def _build_source_decks_section(self):
        """Lectures → Sources: which sources the Calendar uses, and which of the decks
        each source's cards were found in get searched (found automatically). A
        source's decks stay folded away behind its + button."""
        from aqt.qt import QWidget, QToolButton
        from ..integrations import lectures as _lec
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 10, 0, 0)
        head = QLabel("<b>Sources</b>")
        lay.addWidget(head)
        note = QLabel("Untick a source to turn it off everywhere: the Calendar, Study "
                      "Progress and loading lectures. Press + to see the decks its cards "
                      "were found in; untick a deck to leave it out of searches.")
        note.setWordWrap(True)
        lay.addWidget(note)
        body = QVBoxLayout()
        body.setSpacing(2)
        lay.addLayout(body)
        wait = QLabel("Finding where your cards live…")
        body.addWidget(wait)

        def save_off(fam, on):
            _lec.set_source(self.cfg, fam, on)
            mw.addonManager.writeConfig(__name__, self.cfg)

        def save_skip(fam, deck, on):
            sk = dict(self.cfg.get("lecture_source_skip") or {})
            cur = set(sk.get(fam) or [])
            (cur.discard if on else cur.add)(deck)
            if cur:
                sk[fam] = sorted(cur)
            else:
                sk.pop(fam, None)
            self.cfg["lecture_source_skip"] = sk
            mw.addonManager.writeConfig(__name__, self.cfg)

        def fill(found):
            wait.hide()
            skip = self.cfg.get("lecture_source_skip") or {}
            for fam, label in _lec.FAMILY_LABEL.items():
                decks = found.get(fam) or []
                src = QCheckBox(label if decks else "%s  — no cards found" % label)
                src.setChecked(_lec.source_on(fam, self.cfg))
                f = src.font(); f.setBold(True); src.setFont(f)
                hrow = QHBoxLayout()
                hrow.addWidget(src)
                hrow.addStretch(1)
                body.addLayout(hrow)
                boxes = []
                if decks:
                    plus = QToolButton()
                    plus.setText("+")
                    plus.setCheckable(True)
                    plus.setAutoRaise(True)
                    plus.setFixedWidth(26)
                    plus.setToolTip("Show the decks this source's cards were found in")
                    hrow.addWidget(plus)

                    def fold(open_, boxes=boxes, plus=plus):
                        plus.setText("−" if open_ else "+")
                        for b in boxes:
                            b.setVisible(open_)
                        relayout()
                    plus.toggled.connect(fold)
                for d, n in decks:
                    cb = QCheckBox("%s  (%s cards)" % (d, format(n, ",")))
                    cb.setChecked(d not in (skip.get(fam) or []))
                    cb.setContentsMargins(22, 0, 0, 0)
                    cb.setStyleSheet("margin-left:22px;")
                    cb.toggled.connect(lambda on, fam=fam, d=d: save_skip(fam, d, on))
                    cb.setEnabled(src.isChecked())
                    body.addWidget(cb)
                    cb.setVisible(False)                 # folded until + is pressed
                    boxes.append(cb)

                def src_toggled(on, fam=fam, boxes=boxes):
                    save_off(fam, on)
                    for b in boxes:
                        b.setEnabled(on)
                src.toggled.connect(src_toggled)
            relayout()

        def relayout():
            # rows arrive after the tab was first drawn: lay the whole page out again
            # (re-opening the subtab did this, which is why it looked fixed then)
            w = page
            while w is not None:
                try:
                    if w.layout() is not None:
                        w.layout().invalidate()
                        w.layout().activate()
                    w.updateGeometry()
                    w.update()
                except Exception:
                    pass
                w = w.parentWidget()
            # then grow / shrink the window to the tab's new height (animated)
            fit = getattr(self, "_fit_tabs", None)
            if fit is not None:
                from aqt.qt import QTimer
                QTimer.singleShot(0, fit)

        def start():
            if getattr(page, "_jk_started", False):
                return
            page._jk_started = True
            try:
                from aqt.operations import QueryOp
                QueryOp(parent=self, op=lambda col: _lec.detect_source_decks(col),
                        success=fill).failure(lambda e: wait.setText("Couldn't read decks.")) \
                    .run_in_background()
            except Exception:
                wait.setText("Couldn't read decks.")

        # only when the tab is actually opened — not as Settings opens
        _orig_show = page.showEvent

        def show_ev(ev):
            start()
            _orig_show(ev)
        page.showEvent = show_ev
        return page

    def _build_sounds_tab(self, lay):
        """Appearance ▸ Sounds: soft UI sounds for keyboard/remote navigation and reviewing
        (original, synthesized). Volume 0 turns them all off."""
        from ..features import sfx
        from aqt.qt import QComboBox
        intro = QLabel("Optional, very quiet clicks as you move around with the keyboard "
                       "or a remote, and as you reveal and rate cards. Off by default — "
                       "turn the volume up to try them.")
        intro.setWordWrap(True)
        intro.setStyleSheet("color: gray;")
        lay.addWidget(intro)

        # Sound set: swap the whole bank (Custom = your own .wav files in a folder).
        brow = QHBoxLayout()
        brow.addWidget(QLabel("Sound set"))
        bank = QComboBox()
        for key, label in (("mallet", "Mallet"), ("chime", "Chime"), ("soft", "Soft"),
                           ("retro", "Retro"), ("custom", "Custom folder")):
            bank.addItem(label, key)
        _cur = str(self.cfg.get("sfx_bank", "mallet"))
        bank.setCurrentIndex(max(0, bank.findData(_cur)))
        folder = QPushButton("Open folder…")
        folder.setAutoDefault(False)
        folder.setToolTip("Put move.wav, select.wav, good.wav … here (same names as the "
                          "Preview buttons). Missing ones use the Mallet set.")
        folder.setVisible(_cur == "custom")

        def _bank_changed(_i):
            k = bank.currentData()
            self.cfg["sfx_bank"] = k
            mw.addonManager.writeConfig(__name__, self.cfg)
            folder.setVisible(k == "custom")
            sfx.play("select", force=True)

        def _open_folder():
            import os as _os
            from aqt.utils import openFolder
            _os.makedirs(sfx.CUSTOM_DIR, exist_ok=True)
            openFolder(sfx.CUSTOM_DIR)
        bank.currentIndexChanged.connect(_bank_changed)
        folder.clicked.connect(_open_folder)
        brow.addWidget(bank, 1)
        brow.addWidget(folder)
        lay.addLayout(brow)

        row = QHBoxLayout()
        row.addWidget(QLabel("Volume"))
        vol = QSlider(Qt.Orientation.Horizontal)
        vol.setRange(0, 100)
        vol.setValue(int(self.cfg.get("sfx_volume", 0)))
        val = QLabel("%d%%" % vol.value() if vol.value() else "Off")
        val.setMinimumWidth(36)

        def _vol(v):
            self.cfg["sfx_volume"] = int(v)
            val.setText("%d%%" % v if v else "Off")
            mw.addonManager.writeConfig(__name__, self.cfg)
        vol.valueChanged.connect(_vol)
        vol.sliderReleased.connect(lambda: sfx.play("select", force=True))
        row.addWidget(vol, 1)
        row.addWidget(val)
        lay.addLayout(row)

        for key, label, sample in (("sfx_nav", "Navigation sounds", "move"),
                                   ("sfx_review", "Review sounds", "good")):
            cb = QCheckBox(label)
            cb.setChecked(bool(self.cfg.get(key, True)))

            def _t(_s, cb=cb, key=key, sample=sample):
                self.cfg[key] = bool(cb.isChecked())
                mw.addonManager.writeConfig(__name__, self.cfg)
                if cb.isChecked():
                    sfx.play(sample, force=True)
            cb.stateChanged.connect(_t)
            lay.addWidget(cb)

        from aqt.qt import QGridLayout as _QGL
        _pl = QLabel("Preview — click to hear, drag sideways to set a sound's level, "
                     "right-click to turn it off or on:")
        _pl.setWordWrap(True)
        lay.addWidget(_pl)
        prev = _QGL()
        names = ("move", "select", "back", "open", "settings", "stats", "practice", "calendar", "fold",
                 "unfold", "page",
                 "reveal", "again", "hard", "good", "easy", "right", "wrong", "timeup",
                 "sync", "tray", "lectures", "loaded", "close", "caption_in",
                 "caption_out", "lockdown", "tab", "rephrase_on", "rephrase_off", "exit")
        from aqt.qt import QSizePolicy as _QSP, QPainter as _QP, QColor as _QC

        dlg_self = self

        class _SoundBtn(QPushButton):
            """Click = preview; drag sideways = this sound's level (0–200 % of the main
            volume, shown as a bar along the bottom); right-click = off/on."""
            def __init__(b, name):
                super().__init__({"timeup": "Time's up", "caption_in": "Caption in",
                                  "caption_out": "Caption out", "rephrase_on": "Rephrase on",
                                  "rephrase_off": "Rephrase off"}.get(name, name.capitalize()))
                b._name, b._press, b._drag, b._start = name, None, False, 100

            def _gain(b):
                return int((dlg_self.cfg.get("sfx_gain") or {}).get(b._name, 100))

            def mousePressEvent(b, ev):
                if ev.button() == Qt.MouseButton.LeftButton:
                    b._press, b._drag, b._start = ev.position().x(), False, b._gain()
                super().mousePressEvent(ev)

            def mouseMoveEvent(b, ev):
                if b._press is not None:
                    dx = ev.position().x() - b._press
                    if not b._drag and abs(dx) > 4:
                        b._drag = True
                        b.setDown(False)
                    if b._drag:
                        g = max(0, min(200, int(round(b._start + dx * 1.5))))
                        gains = dict(dlg_self.cfg.get("sfx_gain") or {})
                        gains[b._name] = g
                        dlg_self.cfg["sfx_gain"] = gains
                        b.setText("%d%%" % g)
                        b.update()
                        return
                super().mouseMoveEvent(ev)

            def mouseReleaseEvent(b, ev):
                if b._drag:
                    b._press, b._drag = None, False
                    b.setText({"timeup": "Time's up", "caption_in": "Caption in",
                               "caption_out": "Caption out", "rephrase_on": "Rephrase on",
                               "rephrase_off": "Rephrase off"}.get(b._name, b._name.capitalize()))
                    mw.addonManager.writeConfig(__name__, dlg_self.cfg)
                    sfx.play(b._name, force=True)
                    b.setDown(False)
                    return                                  # a drag isn't a click
                b._press = None
                super().mouseReleaseEvent(ev)

            def paintEvent(b, ev):
                super().paintEvent(ev)
                # Never let an exception escape a paint override: PyQt6 aborts the
                # whole app on it (that was the crash when opening this tab).
                try:
                    from aqt.qt import QRectF as _QRF
                    p = _QP(b)
                    p.setRenderHint(_QP.RenderHint.Antialiasing)
                    full = float(max(0, b.width() - 12))
                    y = float(b.height() - 5)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(_QC(156, 188, 243, 90))
                    p.drawRoundedRect(_QRF(6.0, y, full, 2.0), 1.0, 1.0)
                    p.setBrush(_QC(156, 188, 243, 220))
                    p.drawRoundedRect(_QRF(6.0, y, full * b._gain() / 200.0, 2.0), 1.0, 1.0)
                    p.end()
                except Exception as _e:
                    log("sound button paint: %s" % _e)

        for i, name in enumerate(names):
            b = _SoundBtn(name)
            b.setAutoDefault(False)
            # shrink to fit — this tab must never widen the Settings window
            b.setSizePolicy(_QSP.Policy.Ignored, _QSP.Policy.Fixed)
            b.setMinimumWidth(0)
            b.clicked.connect(lambda _c=False, n=name: sfx.play(n, force=True))

            def _paint(btn=b, n=name):
                off = n in (self.cfg.get("sfx_disabled") or [])
                f = btn.font(); f.setStrikeOut(off); btn.setFont(f)
                btn.setStyleSheet("color: rgba(255,255,255,0.35);" if off else "")
                btn.setToolTip("%s — off (right-click to turn on)" % n.capitalize() if off
                               else "Right-click to turn this sound off")

            def _toggle(_pos=None, btn=b, n=name, paint=_paint):
                dis = list(self.cfg.get("sfx_disabled") or [])
                if n in dis:
                    dis.remove(n)
                else:
                    dis.append(n)
                self.cfg["sfx_disabled"] = dis
                mw.addonManager.writeConfig(__name__, self.cfg)
                paint()
            b.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            b.customContextMenuRequested.connect(_toggle)
            _paint()
            prev.addWidget(b, i // 5, i % 5)
        lay.addLayout(prev)
        lay.addStretch()

    def _build_hotkeys_tab(self, lay):
        """Settings → Hotkeys: every Janki hotkey, grouped into collapsible sections
        (all closed at first). Click a key to record a new one; ↺ restores the default.
        Changes save and apply immediately."""
        from aqt.qt import (QWidget, QHBoxLayout, QGridLayout, QLabel, QPushButton,
                            QToolButton, Qt, QKeySequence, QTimer, QSize)
        from ..util import hotkeys as hk

        intro = QLabel(
            "Click a shortcut, then press the new key. <b>Chord</b> shortcuts are pressed "
            "while holding the chord key (Tab unless you change it) and work even when "
            "Anki isn't focused (macOS, needs Accessibility permission). For chord "
            "shortcuts press just the key that goes with the chord key.")
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#9aa0aa;")
        lay.addWidget(intro)
        warn = QLabel("")
        warn.setWordWrap(True)
        warn.setStyleSheet("color:#e0a060;")
        warn.setVisible(False)
        lay.addWidget(warn)

        zx = QCheckBox("Z / X / C / V also rate cards (Again / Hard / Good / Easy, like 1–4)")
        zx.setToolTip("Plain keys, only while Anki is focused and the answer is showing. "
                      "Takes effect the next time you start reviewing.")
        zx.setChecked(bool(self.cfg.get("zxcv_rating", True)))

        def _on_zx(_s):
            self.cfg["zxcv_rating"] = zx.isChecked()
            mw.addonManager.writeConfig(__name__, self.cfg)
        zx.stateChanged.connect(_on_zx)
        lay.addWidget(zx)

        buttons = {}                          # action id → capture button
        QtMod = Qt.KeyboardModifier
        _MODKEYS = {Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Meta, Qt.Key.Key_Alt,
                    Qt.Key.Key_CapsLock, Qt.Key.Key_AltGr}

        def _save(aid, b):
            hks = dict(self.cfg.get("hotkeys") or {})
            if b is None or b == hk.default(aid):
                hks.pop(aid, None)
            else:
                hks[aid] = b
            self.cfg["hotkeys"] = hks
            mw.addonManager.writeConfig(__name__, self.cfg)
            hk.apply()
            _refresh()

        def _refresh():
            for aid, btn in buttons.items():
                if not btn._rec:
                    btn.setText(hk.describe(aid, hk.binding(aid, self.cfg)))
            clash = hk.conflicts(self.cfg)
            warn.setVisible(bool(clash))
            warn.setText("\u26a0 Same key used twice: " + "; ".join(
                "%s \u2192 %s" % (k, ", ".join(labels)) for k, labels in clash))

        class _Capture(QPushButton):
            def __init__(self, aid, kind):
                super().__init__()
                self._aid, self._kind, self._rec, self._first = aid, kind, False, None
                self.setMinimumWidth(170)
                self.setAutoDefault(False); self.setDefault(False)
                self.clicked.connect(self._toggle)

            def _toggle(self):
                if self._rec:
                    self._stop()
                    return
                self._rec, self._first = True, None
                self.setText("Press a key\u2026" if self._kind != "chord"
                             else "Press the first key\u2026")
                self.grabKeyboard()

            def _stop(self, note=None):
                self._rec = False
                self.releaseKeyboard()
                _refresh()
                if note:
                    self.setText(note)
                    QTimer.singleShot(1600, _refresh)

            def focusOutEvent(self, ev):
                if self._rec:
                    self._stop()
                super().focusOutEvent(ev)

            def event(self, ev):
                # Catch Tab/Backtab here — otherwise Qt uses them to move focus.
                from aqt.qt import QEvent
                if self._rec and ev.type() == QEvent.Type.KeyPress:
                    self._key(ev)
                    return True
                return super().event(ev)

            def _key(self, ev):
                if ev.key() in _MODKEYS or ev.isAutoRepeat():
                    return
                kc = hk.native_to_kc(int(ev.nativeVirtualKey()))
                if kc is None:                       # a key Janki can't bind
                    self._stop("Unsupported key")
                    return
                m = ev.modifiers()
                # Qt on macOS: Control = ⌘, Meta = ⌃, Alt = ⌥.
                mods = [n for n, f in (("cmd", QtMod.ControlModifier),
                                       ("ctrl", QtMod.MetaModifier),
                                       ("opt", QtMod.AltModifier),
                                       ("shift", QtMod.ShiftModifier)) if m & f]
                kind = self._kind
                if kind in ("leader", "tab", "shift"):
                    _save(self._aid, {"kc": kc})
                    self._stop()
                elif kind == "chord":
                    if self._first is None:
                        self._first = kc
                        self.setText("%s + now the second key\u2026" % hk.key_name(kc))
                        return
                    if kc == self._first:
                        return
                    _save(self._aid, {"kc": self._first, "kc2": kc})
                    self._stop()
                else:
                    # A plain key here would be swallowed everywhere — require a modifier.
                    if not any(x in mods for x in ("cmd", "ctrl", "opt")):
                        self._stop("Add Ctrl or Alt" if sys.platform.startswith("win")
                                   else "Add \u2318, \u2303 or \u2325")
                        return
                    if kind == "combo":
                        _save(self._aid, {"kc": kc, "mods": mods})
                    else:
                        seq = QKeySequence(ev.keyCombination()).toString(
                            QKeySequence.SequenceFormat.PortableText)
                        _save(self._aid, {"seq": seq})
                    self._stop()

        for group in hk.GROUPS:
            if group == "Caption" and sys.platform.startswith("win"):
                continue                         # caption mode is macOS-only
            acts = [a for a in hk.ACTIONS if a[1] == group]
            if not acts:
                continue
            head = QToolButton()
            head.setText(group.replace("&", "&&"))       # a lone & is a Qt mnemonic
            head.setCheckable(True)
            head.setChecked(False)                         # every section starts closed
            head.setArrowType(Qt.ArrowType.RightArrow)
            head.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            head.setAutoRaise(True)
            head.setStyleSheet("QToolButton{border:none;font-weight:600;font-size:16px;"
                               "padding:6px 0;}")
            head.setIconSize(QSize(14, 14))                # arrow scaled with the text
            lay.addWidget(head)
            body = QWidget()
            grid = QGridLayout(body)
            grid.setContentsMargins(18, 0, 0, 6)
            grid.setVerticalSpacing(4)
            for r, (aid, _g, label, kind, _d) in enumerate(acts):
                grid.addWidget(QLabel(label + ("  (chord)" if kind in ("tab", "shift") else "")),
                               r, 0)
                btn = _Capture(aid, kind)
                buttons[aid] = btn
                grid.addWidget(btn, r, 1)
                rst = QToolButton()
                rst.setText("\u21ba")
                rst.setToolTip("Restore the default (%s)" % hk.describe(aid, hk.default(aid)))
                rst.setAutoRaise(True)
                rst.clicked.connect(lambda _c=False, a=aid: _save(a, None))
                grid.addWidget(rst, r, 2)
            grid.setColumnStretch(0, 1)
            body.setVisible(False)
            lay.addWidget(body)

            def _toggle(on, body=body, head=head):
                # The section unfolds in step with the window's own height animation
                # (same 240ms OutCubic), so rows never get squeezed while it grows.
                from aqt.qt import QVariantAnimation, QEasingCurve
                head.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)
                try:
                    from ..features import sfx as _sfx
                    _sfx.play("unfold" if on else "fold")
                except Exception:
                    pass
                fit = getattr(self, "_fit_tabs", None)
                old = getattr(body, "_jk_anim", None)
                if old is not None:
                    old.stop()
                body.setMaximumHeight(16777215)
                h = body.sizeHint().height()
                body.setVisible(on)
                if fit:
                    fit()                                  # measures the final size
                an = QVariantAnimation(body)
                an.setDuration(240)
                an.setEasingCurve(QEasingCurve.Type.OutCubic)
                an.setStartValue(0.0 if on else float(h))
                an.setEndValue(float(h) if on else 0.0)
                an.valueChanged.connect(lambda v, b=body: b.setMaximumHeight(int(v)))
                if not on:
                    body.setVisible(True)                  # fold away, then hide
                def _done(b=body, on=on):
                    b.setMaximumHeight(16777215)
                    b.setVisible(on)
                an.finished.connect(_done)
                body._jk_anim = an
                body.setMaximumHeight(0 if on else h)
                an.start()
            head.toggled.connect(_toggle)

        row = QHBoxLayout()
        row.addStretch()
        reset_all = QPushButton("Restore all defaults")
        reset_all.setAutoDefault(False)

        def _reset_all():
            self.cfg["hotkeys"] = {}
            mw.addonManager.writeConfig(__name__, self.cfg)
            hk.apply()
            _refresh()
        reset_all.clicked.connect(_reset_all)
        row.addWidget(reset_all)
        lay.addLayout(row)
        _refresh()

    def _build_reword_tab(self, imp_lay, mob_lay, exp_lay):
        """Rephrase: show cards phrased differently (same card/scheduler data-space) so you
        learn content, not exact words. Split across Import / Mobile / Experimental subtabs."""
        from aqt.qt import QPushButton, QApplication
        from aqt.utils import tooltip, getFile

        # ================= IMPORT subtab =================
        intro = QLabel(
            "Rephrase shows your cards reworded — different wording, same meaning — so you "
            "recall the content, not the exact sentence. It's display-only: answering a "
            "rephrased card counts exactly like the original (no extra cards, scheduler "
            "untouched). Cloze blanks and the tested term are preserved; text formatting "
            "is kept, but images/media aren't rephrased. "
            '<a href="https://cjre.pl/ogle/janki/rephrase">Rephrase user guide ↗</a>')
        intro.setOpenExternalLinks(True)
        intro.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        intro.setWordWrap(True)
        intro.setStyleSheet("color: gray; margin-bottom: 6px;")
        imp_lay.addWidget(intro)

        # Big obvious ON/OFF switch (green = on, grey = off).
        self._rw_enable = QPushButton()
        self._rw_enable.setCheckable(True)
        self._rw_enable.setChecked(bool(self.cfg.get("reword_enabled", False)))

        def _rw_style():
            on = self._rw_enable.isChecked()
            self._rw_enable.setText("Rephrase mode:  ON" if on else "Rephrase mode:  OFF")
            self._rw_enable.setStyleSheet(
                "QPushButton{padding:10px 16px;border-radius:8px;font-weight:700;font-size:14px;%s}"
                % ("background:rgba(52,199,89,0.28);color:#1a7f37;"
                   "border:1px solid rgba(52,199,89,0.55);" if on else
                   "background:rgba(128,128,128,0.15);color:gray;"
                   "border:1px solid rgba(128,128,128,0.45);"))

        def on_rw_enable(checked):
            self.cfg["reword_enabled"] = bool(checked)
            mw.addonManager.writeConfig(__name__, self.cfg)
            _rw_style()
            try:
                from . import tray_nav
                tray_nav._refresh_toggles()   # re-tint the tray "Rephrase" entry (green)
            except Exception:
                pass
            if mw.state == "review":
                mw.reviewer._showQuestion()
        self._rw_enable.toggled.connect(on_rw_enable)
        _rw_style()
        imp_lay.addWidget(self._rw_enable)

        # ---- PRIMARY WAY: build rephrasings with any chat model, import the .rp -------------
        rp = QLabel("<b>Main way — build with any chat model.</b> Pick decks and copy a prompt, "
                    "paste it into Claude/ChatGPT/etc. — it hands back a janki-rephrase.rp file; "
                    "download it and use “Import rephrasings…”. If a model can't make files and "
                    "prints the JSON instead, “Import from clipboard” (or any text/.rtf file) works too. These pasted rephrasings are usually best quality.")
        rp.setWordWrap(True)
        rp.setStyleSheet("margin-top:8px;")
        imp_lay.addWidget(rp)

        btn_prompt = QPushButton("Copy rephrase prompt…")
        # Opens a separate window to CHECK which decks to pull from (like the qbank prompt tools).
        btn_prompt.clicked.connect(lambda: reword.copy_rephrase_prompt_dialog(parent=self))
        imp_lay.addWidget(btn_prompt)

        def _rw_import_report(imp, skip, reasons):
            if not skip:
                tooltip("Rephrasings imported: %d." % imp, period=3500)
                return
            top = sorted(reasons.items(), key=lambda kv: -kv[1])[:3]
            detail = "; ".join("%d %s" % (n, why) for why, n in top)
            tooltip("Imported %d · skipped %d — %s" % (imp, skip, detail), period=7000)

        import_row = QHBoxLayout()
        btn_import = QPushButton("Import rephrasings (.rp)…")

        def _rw_import():
            p = getFile(mw, "Import rephrasings", None, key="janki_rp",
                        filter="Rephrase / text files (*.rp *.json *.txt *.rtf *.md);;All files (*)")
            if not p:
                return
            p = p[0] if isinstance(p, (list, tuple)) else p
            try:
                imp, skip, reasons = reword.import_rp(p)
                _rw_import_report(imp, skip, reasons)
            except Exception as e:
                tooltip("Import failed: %s" % e)
        btn_import.clicked.connect(lambda: _rw_import())
        btn_import.setToolTip("Pick a .rp file — or just drag one onto this tab.")
        import_row.addWidget(btn_import, 1)
        self._install_rp_drop(_rw_import_report)

        btn_import_clip = QPushButton("Import from clipboard")

        def _rw_import_clip():
            raw = QApplication.clipboard().text()
            if not raw or not raw.strip():
                tooltip("Clipboard is empty — copy the model's reply first."); return
            try:
                imp, skip, reasons = reword.import_rp_text(raw)
                _rw_import_report(imp, skip, reasons)
            except Exception as e:
                tooltip("Import failed: %s" % e)
        btn_import_clip.clicked.connect(lambda: _rw_import_clip())
        import_row.addWidget(btn_import_clip, 1)
        imp_lay.addLayout(import_row)

        # Preview the current card's rewords, or browse every stored reword.
        view_row = QHBoxLayout()
        btn_prev = QPushButton("Preview current card…")

        def _rw_preview():
            card = getattr(mw.reviewer, "card", None) if mw.state == "review" else None
            if not card:
                tooltip("Open a card in the reviewer first."); return
            self._show_reword_preview(card)
        btn_prev.clicked.connect(lambda: _rw_preview())
        view_row.addWidget(btn_prev, 1)

        btn_view_all = QPushButton("View all rephrasings…")
        btn_view_all.clicked.connect(lambda: reword.view_all_rewords_dialog(parent=self))
        view_row.addWidget(btn_view_all, 1)
        imp_lay.addLayout(view_row)

        btn_clear = QPushButton("Clear stored rephrasings…")
        btn_clear.clicked.connect(lambda: reword.clear_rephrasings_dialog(parent=self))
        imp_lay.addWidget(btn_clear)

        # ================= MOBILE subtab =================
        mob_desc = QLabel(
            "Bakes your rephrasings into your note types so a small Original / Reworded "
            "button appears on AnkiMobile / AnkiDroid (like the Practice slide button). "
            "The data rides your normal sync inside your own notes — nothing is uploaded "
            "elsewhere. Re-run after importing new rephrasings. Adds a hidden field, so "
            "the next sync is a one-way full sync.")
        mob_desc.setWordWrap(True)
        mob_desc.setStyleSheet("color: gray;")
        mob_lay.addWidget(mob_desc)

        mob_row = QHBoxLayout()
        btn_mob_apply = QPushButton("Enable / update on mobile")
        btn_mob_remove = QPushButton("Remove from mobile")

        def _rw_mobile_apply():
            from ..features import reword_mobile
            try:
                nm, nn = reword_mobile.apply()
            except Exception as exc:
                tooltip("Mobile rephrasings failed: %s" % exc); return
            if nm == 0:
                tooltip("No rephrasings to sync yet — import or generate some first.")
            else:
                tooltip("Baked into %d note type(s), %d note(s). Now Sync." % (nm, nn))

        def _rw_mobile_remove():
            from ..features import reword_mobile
            try:
                n = reword_mobile.remove()
            except Exception as exc:
                tooltip("Remove failed: %s" % exc); return
            tooltip("Removed from %d note type(s). Sync to update devices." % n)

        btn_mob_apply.clicked.connect(lambda: _rw_mobile_apply())
        btn_mob_remove.clicked.connect(lambda: _rw_mobile_remove())
        mob_row.addWidget(btn_mob_apply, 1)
        mob_row.addWidget(btn_mob_remove, 1)
        mob_lay.addLayout(mob_row)

        self._rw_mob_hide = QCheckBox("Toggle Rephrase Button for Original Cards")
        self._rw_mob_hide.setToolTip(
            "When checked, cards with no rephrasing don't show the Original / Reworded "
            "button on mobile. Unchecked, they show a faint, inactive Original button.")
        self._rw_mob_hide.setChecked(bool(self.cfg.get("reword_mobile_hide_unrephrased", True)))

        def _rw_mob_hide_changed(*_a):
            self.cfg["reword_mobile_hide_unrephrased"] = bool(self._rw_mob_hide.isChecked())
            mw.addonManager.writeConfig(__name__, self.cfg)
            from ..features import reword_mobile
            if reword_mobile.is_applied():
                reword_mobile.restamp_templates()
                tooltip("Mobile rephrase button updated — Sync to push it to your devices.")
        self._rw_mob_hide.toggled.connect(_rw_mob_hide_changed)
        mob_lay.addWidget(self._rw_mob_hide)

        # ================= EXPERIMENTAL subtab =================
        if reword.on_device_available():
            self._rw_ondevice = QCheckBox("Generate on-device automatically (experimental, "
                                          "Apple Intelligence — lower quality than pasted AI)")
            self._rw_ondevice.setChecked(bool(self.cfg.get("reword_prefetch", False)))

            def on_ondevice(checked):
                self.cfg["reword_prefetch"] = bool(checked)
                mw.addonManager.writeConfig(__name__, self.cfg)
                if checked:
                    reword.warm_up()
            self._rw_ondevice.toggled.connect(on_ondevice)
            exp_lay.addWidget(self._rw_ondevice)

            od = QLabel("Runs Apple's on-device model in the background; nothing is uploaded. "
                        "Off by default — use the pasted-AI (Import) path for best results.")
            od.setWordWrap(True)
            od.setStyleSheet("color: gray;")
            exp_lay.addWidget(od)

            btn_now = QPushButton("Rephrase current card on-device (one-off)")

            def _rw_now():
                card = getattr(mw.reviewer, "card", None) if mw.state == "review" else None
                if not card:
                    tooltip("Open a card in the reviewer first."); return
                tooltip("Rephrasing on-device…")
                reword.regenerate_card_async(
                    card,
                    on_done=lambda n: (tooltip("Rephrase: %d side(s) stored." % n),
                                       mw.state == "review" and mw.reviewer._showQuestion()))
            btn_now.clicked.connect(lambda: _rw_now())
            exp_lay.addWidget(btn_now)
        else:
            od = QLabel("On-device generation needs macOS with Apple Intelligence. On other "
                        "systems, use the pasted-AI (Import) path — it's the main way anyway.")
            od.setWordWrap(True)
            od.setStyleSheet("color: gray;")
            exp_lay.addWidget(od)

    def _show_reword_preview(self, card):
        """A read-only dialog showing a card's original text and its stored rephrasings per
        side, with a Generate/regenerate button (on-device, macOS)."""
        from aqt.qt import QDialog, QVBoxLayout, QHBoxLayout, QTextEdit, QPushButton
        from aqt.utils import tooltip
        dlg = QDialog(self)
        dlg.setWindowTitle("Reword preview")
        dlg.resize(640, 480)
        v = QVBoxLayout(dlg)
        view = QTextEdit()
        view.setReadOnly(True)
        view.setStyleSheet("font-size:13px;")
        v.addWidget(view)

        def refresh():
            data = reword.get_card_rewords(card)
            parts = []
            def _ind(s, pad):
                return (s or "").replace("\n", "\n" + pad)
            for side, label in (("q", "Question"), ("a", "Answer")):
                orig, variants = data.get(side, ("", []))
                parts.append("══ %s ══" % label)
                parts.append("Original:\n  %s" % (_ind(orig, "  ") or "(empty)"))
                parts.append("Rewords:")
                if variants:
                    parts += ["  %d. %s" % (i, _ind(x, "     "))
                              for i, x in enumerate(variants, 1)]
                else:
                    parts.append("  (none stored — generate or import to add)")
                parts.append("")
            view.setPlainText("\n".join(parts))
        refresh()

        row = QHBoxLayout()
        if reword.on_device_available():
            gen = QPushButton("Generate / regenerate now")

            def _gen():
                tooltip("Rephrasing on-device…")
                reword.regenerate_card_async(
                    card, on_done=lambda n: (tooltip("Stored %d side(s)." % n), refresh()))
            gen.clicked.connect(lambda: _gen())
            row.addWidget(gen)
        clr = QPushButton("Clear this card")

        def _clr():
            reword.clear_card(card)
            refresh()
            tooltip("Cleared this card's rewords.")
        clr.clicked.connect(lambda: _clr())
        row.addWidget(clr)
        row.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(dlg.accept)
        row.addWidget(close)
        v.addLayout(row)
        dlg.show()

    def _update_color_swatch(self):
        c = self.cfg.get("tint_color", "#1e1e1e")
        self._color_btn.setText(c)
        self._color_btn.setStyleSheet(f"background-color: {c}; color: white;")

    def _pick_color(self):
        cur = QColor(self.cfg.get("tint_color", "#1e1e1e"))
        col = QColorDialog.getColor(cur, self, "Background color")
        if col.isValid():
            self.cfg["tint_mode"] = "custom"
            self.cfg["tint_color"] = col.name()
            self._update_color_swatch()
            diagnostics._live_apply(self.cfg)


_settings_instance = None            # the one open settings window (singleton)


def _cfg_raw_reload(cur):
    """Settings' cfg copy after another module wrote config (keeps unsaved-free sync)."""
    fresh = mw.addonManager.getConfig(__name__) or {}
    return fresh if fresh else cur


def _apply_settings_section(d, section):
    if section == "practice_qbank":
        try:
            for i in range(d._tabs.count()):
                if d._tabs.tabText(i) == "Practice":
                    d._tabs.setCurrentIndex(i)
                    break
            for j in range(d._prac_tabs.count()):
                if d._prac_tabs.tabText(j) == "Question Bank":
                    d._prac_tabs.setCurrentIndex(j)
                    break
        except Exception:
            pass
    elif section == "lectures":
        try:
            for i in range(d._tabs.count()):
                if d._tabs.tabText(i) == "Lectures":
                    d._tabs.setCurrentIndex(i)
                    break
        except Exception:
            pass


# Settings takes ~0.6 s to build (14 tabs). Build the next one ahead of time while Anki
# is idle on a menu screen, so opening it only has to show it. A prebuilt dialog is
# dropped if the config changed since it was built (e.g. a sync brought new settings).
_prebuilt = None
_prebuilt_sig = None


def _cfg_sig():
    import json
    try:
        c = _cfg_raw()
        return json.dumps({k: v for k, v in c.items() if not str(k).startswith("last_")},
                          sort_keys=True, default=str)
    except Exception:
        return None


def _take_prebuilt():
    global _prebuilt, _prebuilt_sig
    d, sig = _prebuilt, _prebuilt_sig
    _prebuilt = _prebuilt_sig = None
    if d is None:
        return None
    try:
        now = _cfg_sig()
        if sig is not None and sig == now:
            _pnote("settings: prebuilt used")
            return d
        try:
            import json
            a, b = json.loads(sig or "{}"), json.loads(now or "{}")
            _pnote("settings: prebuilt dropped, changed keys: %s"
                   % sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k)))
        except Exception:
            pass
        d.deleteLater()
    except Exception:
        pass
    return None


def _pnote(msg):
    try:
        from ..util import perf_probe
        perf_probe._w(msg)
    except Exception:
        pass


_idle_pos = None
_idle_misses = 0


def schedule_prebuild(ms=20000):
    if not sys.platform.startswith("win"):     # Windows only; macOS unchanged
        return
    from aqt.qt import QTimer
    QTimer.singleShot(ms, _prebuild)


def _user_idle() -> bool:
    """The pointer hasn't moved since the last check (~1.5 s): the user isn't mid-way
    through navigating, so a ~0.6 s build won't land on a click (it lagged the Calendar
    opening right after Settings closed)."""
    global _idle_pos
    try:
        from aqt.qt import QCursor
        pos = QCursor.pos()
        pos = (pos.x(), pos.y())
    except Exception:
        return True
    still = pos == _idle_pos
    _idle_pos = pos
    return still


def _prebuild():
    global _prebuilt, _prebuilt_sig, _settings_instance
    if _prebuilt is not None:
        return
    # A fade-closed Settings is hidden but never emits finished, so check visibility.
    cur = _settings_instance
    if cur is not None:
        try:
            if cur.isVisible():
                schedule_prebuild(2000)      # build the next one once it's closed
                return
        except Exception:
            pass
        _drop_closed(cur)
    # Only on a menu screen with no popup up — never mid-review (it's a ~0.6 s hitch).
    try:
        from aqt.qt import QApplication
        if getattr(mw, "state", None) not in ("deckBrowser", "overview")                 or QApplication.activeModalWidget() is not None                 or QApplication.mouseButtons().value:
            schedule_prebuild(3000)
            return
        # Prefer a still pointer (not mid-navigation), but give up waiting after ~4.5 s:
        # a constantly moving mouse kept it from ever building (Settings opened unbuilt).
        global _idle_misses
        if not _user_idle() and _idle_misses < 3:
            _idle_misses += 1
            schedule_prebuild(1500)
            return
        _idle_misses = 0
    except Exception as e:
        _pnote("settings: prebuild check failed %r" % (e,))
        schedule_prebuild(3000)
        return
    try:
        _pnote("settings: prebuilding")
        _prebuilt_sig = _cfg_sig()
        _prebuilt = GlassSettings()
    except Exception as e:
        import traceback
        _pnote("settings: prebuild FAILED %r\n%s" % (e, traceback.format_exc()))
        _prebuilt = _prebuilt_sig = None
        log("settings prebuild: %s" % e)


def _drop_closed(d):
    """Free a closed (hidden) Settings window — each open used to leave one behind."""
    global _settings_instance
    if _settings_instance is d:
        _settings_instance = None
    try:
        if d is not None and not d.isVisible():
            d.deleteLater()
    except Exception:
        pass


def _open_settings(section=None, float_above=False):
    global _settings_instance
    # Singleton: if a settings window is already open, just switch to the requested section
    # and refocus it instead of opening a second one.
    existing = _settings_instance
    if existing is not None:
        try:
            if existing.isVisible():
                _apply_settings_section(existing, section)
                from ..user import glass
                glass.bring_dialog_to_front(existing)
                return
        except Exception:
            existing = None                       # underlying window was destroyed
        _drop_closed(existing)
    d = _take_prebuilt()
    if d is None:
        _pnote("settings: no prebuilt, building now")
        d = GlassSettings()
    _settings_instance = d
    schedule_prebuild(2000)       # waits while this one is open, then builds the next
    try:
        from ..features import sfx as _sfx
        _sfx.play("settings")
    except Exception:
        pass

    def _forget(*_a):
        global _settings_instance
        if _settings_instance is d:
            _settings_instance = None
        schedule_prebuild(1500)
        try:
            from ..features import sfx as _sfx
            _sfx.play("close")
        except Exception:
            pass
    try:
        d.finished.connect(_forget)
    except Exception:
        pass

    _apply_settings_section(d, section)
    # Size it to the open tab BEFORE it appears — fitting after show made it jump.
    try:
        d.ensurePolished()
        d.layout().activate()
        fit = getattr(d, "_fit_tabs", None)
        if fit:
            fit()
    except Exception:
        pass
    # Keep the always-in-front main window from floating over this dialog.
    try:
        from ..user import glass
        glass.hold_dialog_above(d)
        glass.bring_dialog_to_front(d)
        glass.hide_titlebar_extras(d)            # close button only, no title text
        # Opened from the tray (main window hidden): float the dialog above the main
        # window so restoring the main window later can't cover it.
        if float_above:
            glass.float_dialog_above(d)
    except Exception:
        d.show()
