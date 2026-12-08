"""Statistics inside the main window.

Anki opens Statistics as its own opaque window. Janki instead shows the same graphs page
(Anki's own "graphs" SvelteKit page, in a StatsWebView) in a panel that swaps into the main
window's content area in place of the deck list / bottom bar — glassed and in the
Interface font. Esc or any main-window navigation (Decks, Practice, …) puts the
normal view back; clicking Stats again keeps you in Stats.

The panel is Janki's OWN widget, built once and only ever hidden/shown — never Anki's
NewDeckStats dialog reparented (that one deletes itself on close, which left dangling
references and crashed on the next open). Shift+Stats still opens Anki's legacy window.
"""

import json
import os

from aqt import mw, gui_hooks

from ..util.config import log, GLASS, _cfg

_panel = None            # the persistent stats panel (built on first open)
_web = None
_pick_btn = None
_popup = None
_mode = "col"            # "deck" (current deck) | "col" (whole collection). Default:
                         # Janki opens Statistics on the whole collection.
_installed = False


def _glass_on() -> bool:
    return bool(GLASS and _cfg().get("enabled", True))


def _page_css() -> str:
    from ..user import css as _css, glass as _glass
    light = _glass._tint_is_light()
    ink = "0,0,0" if light else "255,255,255"
    font = _css.ui_font_stack().replace("'", "\\'")
    rules = (
        # Page background → the window's glass; graph cards → faint translucent panels.
        # Anki re-declares its theme colours below :root (night-mode body/containers), so
        # the overrides go on EVERY element or those nested declarations win.
        ":root,html,body,*{--canvas:transparent!important;--window-bg:transparent!important;"
        "--frame-bg:transparent!important;--canvas-elevated:rgba(%(ink)s,0.06)!important;"
        "--canvas-inset:rgba(%(ink)s,0.04)!important;--border-subtle:rgba(%(ink)s,0.12)!important;"
        "--border:rgba(%(ink)s,0.16)!important;}"
        "html,body{background:transparent!important;background-color:transparent!important;}"
        # No deck/collection/search/time-range bar: stats always show the current deck
        # over the last 12 months (Anki's defaults). Its spacer goes too.
        ".range-box,.range-box-pad{display:none!important;}"
        # (No mask on the page: masking the scroller forced a full repaint every scroll
        # frame. The top-edge fade is per-card opacity from _ANIM_JS instead.)
        "div.container{will-change:opacity;}"
        # Graph colours. The Reviews graph (g.bars0..4 = Mature/Young/Relearn/Learn/Filtered)
        # becomes a single blue gradient instead of green/red/orange/purple; the 'learning'
        # orange used by other graphs (card counts, future due, buttons) is recoloured blue.
        # d3 sets these as fill PRESENTATION attributes, so a CSS `fill` rule overrides them.
        "g.bars0 rect{fill:#0d47a1!important;}"
        "g.bars1 rect{fill:#1769cc!important;}"
        "g.bars2 rect{fill:#2f8ae0!important;}"
        "g.bars3 rect{fill:#5aa8ee!important;}"
        "g.bars4 rect{fill:#8fc7f5!important;}"
        "svg rect[fill='#fd8d3c' i]{fill:#5aa8ee!important;}"
    ) % {"ink": ink}
    if _glass_on():
        rules += "html body,html body *{font-family:%s!important;}" % font
    return rules


def _page_js() -> str:
    css = _page_css().replace("\\", "\\\\").replace("'", "\\'")
    # Works at document creation too (no <head> yet → waits for the root element).
    return ("(function(){var s=document.getElementById('__janki_stats_glass');"
            "if(!s){s=document.createElement('style');s.id='__janki_stats_glass';"
            "var put=function(){var r=document.head||document.documentElement;"
            "if(r){r.appendChild(s);return true;}return false;};"
            "if(!put()){new MutationObserver(function(m,o){if(put())o.disconnect();})"
            ".observe(document,{childList:true,subtree:true});}}"
            "s.textContent='" + css + "';})();")


# Graph cards (Anki's TitledContainer → div.container) reveal one after another, top to
# bottom: each fades up from slightly below with a light blur. Cards render as their data
# arrives, so a (rAF-throttled) observer queues late ones too. Respects reduced motion; a
# safety timer reveals anything still hidden after 4 s.
_ANIM_JS = (
    "(function(){if(window.__jkAnim)return;window.__jkAnim=1;"
    "var reduce=!!(window.matchMedia&&matchMedia('(prefers-reduced-motion: reduce)').matches);"
    # Cards are HIDDEN BY CSS from the moment they exist (no frame where a finished card
    # shows before the reveal hides it), until reveal() marks them .jk-vis. Opacity +
    # transform only (compositor-driven). Scoped to Anki's graph cards via :has().
    "var st=document.createElement('style');"
    "st.textContent=reduce?'':'div.container:has(> .position-relative):not(.jk-vis)"
    "{opacity:0!important;transform:translate3d(0,14px,0);}"
    ".jk-in{transition:opacity .42s ease-out,transform .5s cubic-bezier(.2,.8,.2,1);"
    "will-change:opacity,transform;}';"
    "function addStyle(){var r=document.head||document.documentElement;if(r){r.appendChild(st);"
    "return true;}return false;}"
    "if(!addStyle()){new MutationObserver(function(m,o){if(addStyle())o.disconnect();})"
    ".observe(document,{childList:true,subtree:true});}"
    # Top-edge fade: a card fades out over its last 180px as it scrolls up past the top
    # (opacity only; window scrolling stays on the compositor path). rAF-throttled,
    # written only when a card's value changes.
    "var tk=false;function fade(){tk=false;var cs=document.querySelectorAll('div.container');"
    "for(var i=0;i<cs.length;i++){var el=cs[i];var r=el.getBoundingClientRect();var o=1;"
    "if(r.top<0){o=Math.max(0,Math.min(1,r.bottom/Math.min(r.height,180)));}"
    "o=Math.round(o*20)/20;if(el.__jko!==o){el.__jko=o;el.style.opacity=o===1?'':String(o);}}}"
    "window.addEventListener('scroll',function(){if(!tk){tk=true;requestAnimationFrame(fade);}},"
    "{passive:true});"
    "var q=[],timer=null,safety=null,seen=new WeakSet(),pend=false,shown=0,warm=false;"
    "function reveal(el){el.classList.add('jk-in');el.classList.add('jk-vis');"
    "setTimeout(function(){el.classList.remove('jk-in');},650);}"
    # Stagger the first 6 cards; everything after joins the 6th.
    "function flush(){var el=q.shift();if(!el){timer=null;return;}reveal(el);shown++;"
    "if(shown>=6){while(q.length)reveal(q.shift());timer=null;return;}"
    "timer=setTimeout(flush,60);}"
    # Held (loaded in the background / panel closed): cards stay hidden until a replay.
    # Fresh load: a short beat for the graphs to draw; a replay goes on the next frame.
    "function kick(){if(window.__jkHold||!q.length)return;"
    "if(!timer)timer=setTimeout(function(){requestAnimationFrame(flush);},warm?0:50);"
    "if(safety)clearTimeout(safety);safety=setTimeout(function(){if(window.__jkHold)return;"
    "document.querySelectorAll('div.container:not(.jk-vis)').forEach(reveal);},3000);}"
    # (Re)queue a card: back to hidden instantly — no transition (jk-in dropped + reflow).
    "function add(el){if(seen.has(el))return;seen.add(el);if(reduce){el.classList.add('jk-vis');"
    "return;}el.classList.remove('jk-in');el.classList.remove('jk-vis');void el.offsetHeight;"
    "q.push(el);kick();}"
    "function scan(){pend=false;document.querySelectorAll('div.container').forEach(function(el){"
    "if(el.querySelector(':scope > .position-relative'))add(el);});}"
    "function reset(){if(timer){clearTimeout(timer);timer=null;}seen=new WeakSet();q=[];shown=0;}"
    "window.__jkHide=function(){window.__jkHold=true;reset();scan();};"
    "window.__jkReplay=function(){window.__jkHold=false;warm=true;reset();scan();kick();};"
    "function init(){scan();new MutationObserver(function(){if(!pend){pend=true;"
    "requestAnimationFrame(scan);}}).observe(document.body,{childList:true,subtree:true});}"
    "if(document.body)init();else document.addEventListener('DOMContentLoaded',init);"
    "})();"
)


def _animate(web) -> None:
    if web is None:
        return
    try:
        # Loaded while the panel is closed (background preload) → hold the cards hidden
        # until the next open replays them.
        web.eval("window.__jkHold=%s;" % ("false" if is_open() else "true") + _ANIM_JS)
    except Exception:
        pass


def _style_web(web) -> None:
    if not _glass_on() or web is None:
        return
    try:
        from aqt.qt import QColor, Qt
        web.page().setBackgroundColor(QColor(Qt.GlobalColor.transparent))
    except Exception:
        pass
    try:
        web.eval(_page_js())
    except Exception:
        pass


def _stat_titles():
    """(today, reviews) graph titles in the collection's language, for matching the
    cards to reorder. Falls back to English if tr isn't available."""
    try:
        tr = mw.col.tr
        return tr.statistics_today_title(), tr.statistics_reviews_title()
    except Exception:
        return "Today", "Reviews"


def _reorder_js(today_title, reviews_title):
    """Move the 'Reviews' graph card to sit right after 'Today' (i.e. where 'Future Due'
    is), and keep it there across the page's re-renders. Cards are Anki's div.container
    with the title in an <h1>; matched by that text so it works in any language."""
    import json as _json
    t = _json.dumps(today_title)
    r = _json.dumps(reviews_title)
    return (
        "(function(){var TODAY=" + t + ",REV=" + r + ";"
        "function h1(el){var h=el.querySelector(':scope > .position-relative > h1')||"
        "el.querySelector('h1');return h?(h.textContent||'').trim():'';}"
        "var moving=false;"
        "function reorder(){if(moving)return;"
        "var cs=document.querySelectorAll('div.container'),today=null,rev=null;"
        "for(var i=0;i<cs.length;i++){var t=h1(cs[i]);"
        "if(!today&&t===TODAY)today=cs[i];else if(!rev&&t===REV)rev=cs[i];}"
        "if(!today||!rev)return;"
        "if(today.nextElementSibling===rev)return;"          # already in place
        "moving=true;try{today.parentNode.insertBefore(rev,today.nextSibling);}"
        "catch(e){}moving=false;}"
        "if(window.__jkReorder){window.__jkReorder();return;}"   # observer already set
        "window.__jkReorder=reorder;reorder();"
        "var pend=false;new MutationObserver(function(){if(pend)return;pend=true;"
        "requestAnimationFrame(function(){pend=false;reorder();});})"
        ".observe(document.body||document.documentElement,{childList:true,subtree:true});"
        "})();")


def _reorder(web) -> None:
    if web is None:
        return
    try:
        web.eval(_reorder_js(*_stat_titles()))
    except Exception as exc:
        log("stats reorder: %s" % exc)


def _rolling_js(on: bool, window: int) -> str:
    """Inject a 'Rolling avg' checkbox into the Reviews graph's range-radio row and draw a
    rolling-average line over the bars when it's on. Daily total = top of the stacked bars;
    the y-scale is linear, so averaging the bar-top pixel positions gives the averaged
    total's position. State lives on window.__jkRoll (read live by the single observer, so
    re-injection never leaves a stale copy erasing the line). Persists via pycmd."""
    return (
        "(function(){"
        "window.__jkRoll=window.__jkRoll||{};"
        "window.__jkRoll.on=" + ("true" if on else "false") + ";"
        "window.__jkRoll.w=" + str(int(window)) + ";"
        "function grp(){var b=document.querySelector('g.bars0');return b?b.parentNode:null;}"
        "function draw(){var g=grp();if(!g)return;var old=g.querySelector('path.jk-rollavg');"
        "if(!window.__jkRoll.on){if(old)old.remove();return;}"
        "var rs=g.querySelectorAll('g.bars0 rect,g.bars1 rect,g.bars2 rect,g.bars3 rect,g.bars4 rect');"
        "if(!rs.length){if(old)old.remove();return;}"
        # Only bars with real height define a day. Changing the range leaves d3 EXIT rects
        # (height 0 at the baseline) briefly in the DOM; counting those added phantom low
        # points that dragged the averaged line down (and it stayed low on the way back).
        "var by={};"
        "for(var i=0;i<rs.length;i++){var r=rs[i];"
        "var h=parseFloat(r.getAttribute('height'))||0;if(h<=0.5)continue;"
        "var x=parseFloat(r.getAttribute('x'))||0,y=parseFloat(r.getAttribute('y'))||0;"
        "var w=parseFloat(r.getAttribute('width'))||0;"
        "var k=Math.round(x);if(!by[k])by[k]={x:x,w:w,top:y};"
        "if(y<by[k].top)by[k].top=y;if(w>by[k].w)by[k].w=w;}"
        "var days=[];for(var k in by)days.push(by[k]);days.sort(function(a,b){return a.x-b.x;});"
        "if(days.length<2){if(old)old.remove();return;}"
        "var W=window.__jkRoll.w||7,pts=[];"
        "for(var i=0;i<days.length;i++){var sm=0,c=0;"
        "for(var j=Math.max(0,i-W+1);j<=i;j++){sm+=days[j].top;c++;}"
        "pts.push([days[i].x+days[i].w/2,sm/c]);}"
        "var d='M'+pts.map(function(p){return p[0].toFixed(1)+' '+p[1].toFixed(1);}).join(' L');"
        "var NS='http://www.w3.org/2000/svg';"
        "var path=old||document.createElementNS(NS,'path');path.setAttribute('class','jk-rollavg');"
        "path.setAttribute('d',d);path.setAttribute('fill','none');"
        "path.setAttribute('stroke','rgba(90,168,238,0.6)');path.setAttribute('stroke-width','2');"
        "path.setAttribute('stroke-dasharray','3 4');"
        "path.setAttribute('stroke-linejoin','round');path.setAttribute('stroke-linecap','round');"
        "path.setAttribute('pointer-events','none');if(!old)g.appendChild(path);}"
        "function inject(){var g=grp();if(!g)return;var card=g.closest('div.container');if(!card)return;"
        "if(card.querySelector('.jk-roll-cb'))return;"                 # already there
        "var radio=card.querySelector('input[type=radio]');if(!radio)return;"
        "var lbl=radio.closest('label');var box=lbl?lbl.parentNode:null;if(!box)return;"
        "var wrap=document.createElement('label');wrap.style.marginLeft='14px';"
        "var cb=document.createElement('input');cb.type='checkbox';cb.className='jk-roll-cb';"
        "cb.checked=!!window.__jkRoll.on;"
        "cb.addEventListener('change',function(){window.__jkRoll.on=cb.checked;draw();"
        "try{pycmd('jankiRoll:'+(cb.checked?'1':'0'));}catch(e){}});"
        "wrap.appendChild(cb);wrap.appendChild(document.createTextNode(' Rolling avg'));"
        "box.appendChild(wrap);}"
        "window.__jkRollDraw=draw;"
        "if(window.__jkRollObs){inject();draw();return;}window.__jkRollObs=1;"
        # Observe the whole document, not just the Reviews card: changing the range rebuilds
        # that card (a new node), which detached a card-scoped observer so the line/checkbox
        # never refreshed when you switched back. Debounced to one redraw per frame; a
        # settle timer redraws once more after the bar transition finishes.
        "var pend=false,settle=null;function tick(){inject();draw();"
        "if(settle)clearTimeout(settle);settle=setTimeout(function(){inject();draw();},350);}"
        # Watch bar geometry only (NOT our own path's 'd', which would retrigger us).
        "new MutationObserver(function(){if(pend)return;pend=true;"
        "requestAnimationFrame(function(){pend=false;tick();});})"
        ".observe(document.body||document.documentElement,{childList:true,subtree:true,"
        "attributes:true,attributeFilter:['x','y','height','width']});"
        # Self-heal: changing the range rebuilds the Reviews card in ways an observer can
        # miss; a light interval re-injects the checkbox and redraws the line from the
        # current bars (reads a few rects — negligible). Runs once.
        "if(!window.__jkRollTimer)window.__jkRollTimer=setInterval(function(){"
        "if(document.querySelector('g.bars0'))tick();},500);"
        "tick();"
        "})();")


def _apply_rolling(web) -> None:
    if web is None:
        return
    try:
        c = _cfg()
        web.eval(_rolling_js(bool(c.get("stats_rolling_avg", False)),
                             int(c.get("stats_rolling_window", 7) or 7)))
    except Exception as exc:
        log("stats rolling avg: %s" % exc)


def _on_bridge_cmd(cmd: str) -> bool:
    # Rolling-average checkbox (in the Reviews graph): persist its state.
    if isinstance(cmd, str) and cmd.startswith("jankiRoll:"):
        try:
            cur = mw.addonManager.getConfig(__name__) or {}
            cur["stats_rolling_avg"] = cmd.endswith(":1")
            mw.addonManager.writeConfig(__name__, cur)
        except Exception as exc:
            log("stats rolling toggle: %s" % exc)
        return False
    # Same as NewDeckStats: clicking a graph element searches the Browser.
    if isinstance(cmd, str) and cmd.startswith("browserSearch"):
        try:
            import aqt
            _, query = cmd.split(":", 1)
            aqt.dialogs.open("Browser", mw).search_for(query)
        except Exception as exc:
            log("stats browserSearch: %s" % exc)
    return False


def _build():
    """Create the panel once and slot it (hidden) into the main layout next to mw.web."""
    global _panel, _web
    from aqt.qt import QWidget, QVBoxLayout, QShortcut, QKeySequence, Qt
    from aqt.webview import StatsWebView
    lay = getattr(mw, "mainLayout", None)
    if lay is None or getattr(mw, "web", None) is None:
        raise RuntimeError("main layout not found")
    panel = QWidget(mw.form.centralwidget)
    panel.setObjectName("jankiStatsPanel")
    panel.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    panel.setAutoFillBackground(False)
    v = QVBoxLayout(panel)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(0)
    web = StatsWebView(parent=panel)
    web.set_bridge_command(_on_bridge_cmd, panel)
    web.loadFinished.connect(lambda _ok: (_style_web(_web), _reorder(_web), _apply_rolling(_web), _animate(_web), _apply_mode()))
    # Deck picker (replaces the page's own hidden deck/collection bar): a button that opens
    # a glass popup of top-level decks; subdecks stay folded until you press their "+".
    from aqt.qt import QHBoxLayout, QPushButton
    top = QHBoxLayout()
    top.setContentsMargins(12, 14, 12, 12)
    btn = QPushButton()
    btn.setMinimumWidth(280)
    btn.setMaximumWidth(460)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.clicked.connect(_show_picker)
    top.addStretch()
    top.addWidget(btn)
    top.addStretch()
    v.addLayout(top)
    v.addWidget(web, 1)
    esc = QShortcut(QKeySequence("Escape"), panel)
    esc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
    esc.activated.connect(fade_close)
    idx = lay.indexOf(_main_host())
    lay.insertWidget(idx if idx >= 0 else 1, panel, 1)
    panel.hide()
    try:
        from ..user import css as _css, glass as _glass
        if _glass_on():
            panel.setStyleSheet(_glass._glass_dialog_qss(_glass._tint_is_light())
                                + "QWidget#jankiStatsPanel { background: transparent; }")
            _glass.register_glass_host(panel)       # panel lives forever → safe to keep
        _css.apply_widget_ui_font(panel)
    except Exception as exc:
        log("stats panel style: %s" % exc)
    _install_layout_guard(panel)
    _panel, _web, globals()["_pick_btn"] = panel, web, btn


def _deck_label(did) -> str:
    try:
        return mw.col.decks.name(int(did)).replace("::", " \u203a ")
    except Exception:
        return "Deck"


def _fill_decks() -> None:
    """Update the picker button's label to the current selection."""
    if _pick_btn is None:
        return
    if _mode == "col":
        text = "Whole collection"
    else:
        try:
            text = _deck_label(mw.col.decks.current()["id"])
        except Exception:
            text = "Deck"
    fm = _pick_btn.fontMetrics()
    from aqt.qt import Qt
    text = fm.elidedText(text, Qt.TextElideMode.ElideMiddle, _pick_btn.maximumWidth() - 44)
    _pick_btn.setText(text + "  \u25be")


def _deck_tree():
    """{name: {"id": did, "kids": {...}}} of all decks, nested by '::'."""
    root = {}
    try:
        decks = mw.col.decks.all_names_and_ids(skip_empty_default=True)
    except Exception:
        decks = []
    for d in decks:
        node, parts = None, d.name.split("::")
        level = root
        for part in parts:
            node = level.setdefault(part, {"id": None, "kids": {}})
            level = node["kids"]
        node["id"] = int(d.id)
    return root


def _show_picker() -> None:
    """Glass popup under the button: Whole collection + top-level decks; "+" unfolds a
    deck's subdecks (built lazily, so huge trees open instantly)."""
    global _popup
    from aqt.qt import (QFrame, QVBoxLayout, QHBoxLayout, QScrollArea, QWidget, QPushButton,
                        QToolButton, Qt, QPoint)
    from ..user import glass as _glass, css as _css
    light = _glass._tint_is_light()
    ink = "0,0,0" if light else "255,255,255"
    fg = "#1c1c1e" if light else "#f2f2f7"
    # Light tint only — the native rounded blur behind the popup does the frosting (a heavy
    # tint here read as a solid dark panel).
    bg = "rgba(246,246,248,0.30)" if light else "rgba(24,25,30,0.26)"
    try:
        cur = int(mw.col.decks.current()["id"])
    except Exception:
        cur = None

    pop = QFrame(_pick_btn, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
    pop.setObjectName("jkDeckPopup")
    pop.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    pop.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    pop.setStyleSheet((
        "QFrame#jkDeckPopup { background: %(bg)s; border: 1px solid rgba(%(ink)s,0.14);"
        " border-radius: 10px; }"
        "QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }"
        "QPushButton#deckItem { background: transparent; border: none; text-align: left;"
        " padding: 4px 8px; color: %(fg)s; border-radius: 6px; }"
        "QPushButton#deckItem:hover { background: rgba(%(ink)s,0.12); }"
        "QPushButton#deckItem[current=\"true\"] { font-weight: bold; }"
        "QToolButton { background: transparent; border: none; color: rgba(%(ink)s,0.70);"
        " font-weight: bold; border-radius: 4px; }"
        "QToolButton:hover { background: rgba(%(ink)s,0.12); }"
        "QScrollBar:vertical { width: 6px; background: transparent; margin: 4px 2px; }"
        "QScrollBar::handle:vertical { background: rgba(%(ink)s,0.22); border-radius: 3px;"
        " min-height: 24px; }"
        "QScrollBar::add-line, QScrollBar::sub-line { height: 0; }"
    ) % {"bg": bg, "fg": fg, "ink": ink})
    outer = QVBoxLayout(pop)
    outer.setContentsMargins(5, 5, 5, 5)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    host = QWidget()
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(1)
    scroll.setWidget(host)
    outer.addWidget(scroll)

    def _pick(did):
        pop.close()
        _choose(did)

    def _row(label, did, kids, depth, into):
        row = QHBoxLayout()
        row.setContentsMargins(depth * 16, 0, 0, 0)
        row.setSpacing(2)
        if kids:
            plus = QToolButton()
            plus.setText("+")
            plus.setFixedSize(20, 20)
            plus.setCursor(Qt.CursorShape.PointingHandCursor)
            row.addWidget(plus)
        else:
            plus = None
            row.addSpacing(22)
        item = QPushButton(label)
        item.setObjectName("deckItem")
        item.setCursor(Qt.CursorShape.PointingHandCursor)
        item.setProperty("current", "true" if (did is not None and did == cur and _mode == "deck")
                         or (did == "col" and _mode == "col") else "false")
        item.clicked.connect(lambda _c=False, d=did: _pick(d))
        row.addWidget(item, 1)
        into.addLayout(row)
        if plus is not None:
            sub = QWidget()
            sl = QVBoxLayout(sub)
            sl.setContentsMargins(0, 0, 0, 0)
            sl.setSpacing(1)
            sub.setVisible(False)
            into.addWidget(sub)
            built = {"done": False}

            def _toggle(_c=False, sub=sub, plus=plus, kids=kids, sl=sl, built=built):
                if not built["done"]:
                    for name in sorted(kids, key=str.lower):
                        k = kids[name]
                        _row(name, k["id"], k["kids"], depth + 1, sl)
                    built["done"] = True
                show = not sub.isVisible()
                sub.setVisible(show)
                plus.setText("\u2212" if show else "+")
                QTimerSafe(_fit)
            plus.clicked.connect(_toggle)

    _row("Whole collection", "col", None, 0, lay)
    tree = _deck_tree()
    for name in sorted(tree, key=str.lower):
        n = tree[name]
        _row(name, n["id"], n["kids"], 0, lay)
    lay.addStretch()
    try:
        _css.apply_widget_ui_font(pop)
    except Exception:
        pass

    def _fit():
        host.adjustSize()
        h = min(host.sizeHint().height() + 12, 12 * 28 + 12)
        pop.resize(max(_pick_btn.width(), 320), h)

    _fit()
    pos = _pick_btn.mapToGlobal(QPoint(0, _pick_btn.height() + 4))
    pos.setX(pos.x() + (_pick_btn.width() - pop.width()) // 2)
    pop.move(pos)
    try:
        if _glass_on():
            if _glass._popup_filter is None:
                _glass._popup_filter = _glass._GlassPopupShow()
            pop.installEventFilter(_glass._popup_filter)   # rounded native glass on show
    except Exception:
        pass
    _popup = pop
    pop.show()


def QTimerSafe(fn) -> None:
    try:
        from aqt.qt import QTimer
        QTimer.singleShot(0, fn)
    except Exception:
        pass


def _search_query() -> str:
    """The graphs page search for the current selection. A deck uses its id + all subdeck
    ids (did: is exact-deck-only, and ids avoid quoting/wildcard issues in deck names)."""
    if _mode == "col":
        return ""
    try:
        did = int(mw.col.decks.current()["id"])
        ids = mw.col.decks.deck_and_child_ids(did)
        return "did:" + ",".join(str(int(x)) for x in ids)
    except Exception:
        return "deck:current"


def _refresh_data() -> None:
    """Re-query the already-loaded graphs page through its (hidden) search box — the page
    re-fetches only the data; no page reload. A trailing space forces a re-query when the
    search text is unchanged (e.g. refreshing after reviews)."""
    global _loaded_key
    if _web is None:
        return
    q = _search_query()
    js = ("(function(q){var n=0;(function t(){"
          "var i=document.querySelector('.range-box input:not([type=radio])');"
          "if(i){if(i.value===q)q=q+' ';i.value=q;"
          "i.dispatchEvent(new Event('input',{bubbles:true}));"
          "i.dispatchEvent(new Event('change',{bubbles:true}));return;}"
          "if(++n<50)setTimeout(t,100);})();})(%s);" % json.dumps(q))
    try:
        _web.eval(js)
        _loaded_key = _load_key()
    except Exception as exc:
        log("stats refresh: %s" % exc)


def _apply_mode() -> None:
    """After a full page load: point the page at the current selection (the page itself
    starts on deck:current, which already matches deck mode)."""
    if _mode == "col":
        _refresh_data()


def _choose(data) -> None:
    global _mode
    if data == "col":
        _mode = "col"
        _fill_decks()
        _refresh_data()
        return
    if data is None:
        return
    _mode = "deck"

    def _after(_r=None):
        _fill_decks()
        _ensure_loaded()
    try:
        from aqt.operations.deck import set_current_deck
        from anki.decks import DeckId
        set_current_deck(parent=mw, deck_id=DeckId(int(data))).success(
            _after).run_in_background()
    except Exception as exc:
        log("stats deck pick: %s" % exc)


def is_open() -> bool:
    return _panel is not None and _panel.isVisible() and _panel.maximumHeight() > 0


# Hiding a QWebEngineView and showing it again makes Chromium rebuild its surface, which
# resets the page to an OPAQUE background — the deck list came back without glass. So the
# views are never hidden: the one not in use is collapsed to zero height instead, and the
# native glass is re-asserted (in a few passes, as Chromium settles) after every swap.
_saved_heights = {}


def _web_views(w):
    """w itself if it's a web view, plus any nested in it (add-ons may wrap mw.web)."""
    try:
        from aqt.qt import QWebEngineView
        out = [w] if isinstance(w, QWebEngineView) else []
        return out + list(w.findChildren(QWebEngineView))
    except Exception:
        return []


def _set_page_visible(w, on: bool) -> None:
    """A collapsed (0 px) web view still counts as visible, so Chromium kept scheduling
    frames for it — with the 120 Hz flag (no frame-rate limit) its compositor thread then
    spun a whole core for as long as Anki ran once Stats had been opened. Tell Chromium a
    collapsed view is hidden; on expand, visible again (and re-clear the page background,
    which a visibility change can reset to opaque)."""
    for v in _web_views(w):
        try:
            pg = v.page()
            if hasattr(pg, "setVisible") and pg.isVisible() != on:
                pg.setVisible(on)
            if on and _glass_on():
                from aqt.qt import QColor, Qt
                pg.setBackgroundColor(QColor(Qt.GlobalColor.transparent))
        except Exception as exc:
            log("stats page visibility: %s" % exc)


def _collapse(w) -> None:
    if w is None:
        return
    if w not in _saved_heights:
        _saved_heights[w] = (w.minimumHeight(), w.maximumHeight())
    w.setFixedHeight(0)
    _set_page_visible(w, False)


def _expand(w) -> None:
    if w is None:
        return
    mn, mx = _saved_heights.pop(w, (0, 16777215))
    w.setMinimumHeight(mn)
    w.setMaximumHeight(mx)
    _set_page_visible(w, True)


def _reglass() -> None:
    """Keep the swapped views' page backgrounds transparent (Chromium can reset a view to
    its opaque default when its surface is rebuilt). Only that — re-applying the whole
    native window glass (tint/blur/corners) several times visibly flickered the window, and
    isn't needed since the views are collapsed, never hidden."""
    try:
        from aqt.qt import QTimer
        from ..user import glass as _glass
        for d in (0, 250):
            QTimer.singleShot(d, _glass._clear_existing_webviews)
    except Exception as exc:
        log("stats reglass: %s" % exc)


def _main_host():
    """The widget that actually sits in the main layout around mw.web. Usually mw.web itself,
    but other add-ons can wrap it (e.g. a sidebar splitter) — collapsing only mw.web then
    left the wrapper holding half the window."""
    w = mw.web
    central = mw.form.centralwidget
    try:
        while w is not None and w.parentWidget() is not None and w.parentWidget() is not central:
            w = w.parentWidget()
    except Exception:
        return mw.web
    return w if w is not None else mw.web


def _collapse_others() -> None:
    """Give the stats panel the whole content area: collapse whatever holds the deck list
    (re-resolved each time — add-ons like AMBOSS may wrap mw.web later) and the bottom bar,
    and set the stretch factors."""
    if _panel is None:
        return
    others = [w for w in (_main_host(), getattr(mw, "bottomWeb", None)) if w is not None]
    for w in others:
        _collapse(w)
    _expand(_panel)
    try:
        lay = mw.mainLayout
        lay.setStretchFactor(_panel, 1)
        for w in others:
            lay.setStretchFactor(w, 0)
        lay.invalidate()
        lay.activate()
    except Exception:
        pass


def _install_layout_guard(panel) -> None:
    """While stats is open, something can re-grow the deck list area underneath (a deck
    list redraw resizes the bottom bar; AMBOSS resizes its wrapper), leaving stats half
    height. Re-assert the collapse whenever that happens (cheap check, 250 ms)."""
    from aqt.qt import QTimer
    t = QTimer(panel)
    t.setInterval(250)

    def _tick():
        if not is_open():
            return
        try:
            for w in (_main_host(), getattr(mw, "bottomWeb", None)):
                if w is not None and (w.height() > 0 or w.maximumHeight() != 0):
                    _collapse_others()
                    break
        except Exception:
            pass
    t.timeout.connect(_tick)
    t.start()


_RESET_JS = ("(function(){var b=document.body;if(b){b.style.transition='';"
             "b.style.opacity='';b.style.transform='';}"
             "document.documentElement.style.removeProperty('visibility');})();")   # (fade_then from review)


def open_stats() -> None:
    if _panel is None:
        _build()
    _collapse_others()
    try:
        # The deck list was faded out on the way here; now that it's hidden behind Stats,
        # restore it — otherwise leaving Stats revealed a still-invisible list (a "dead"
        # first click on Decks) until a redraw replaced it.
        mw.web.eval(_RESET_JS)
    except Exception:
        pass
    if not _panel.isVisible():
        _panel.show()                            # first open only; afterwards it stays shown
    try:                                         # undo a previous fade-out on this page
        _web.eval(_RESET_JS)
    except Exception:
        pass
    global _mode
    _mode = "col"            # always open on the whole collection (user can pick a deck)
    _fill_decks()
    if not _ensure_loaded():
        # Page already current (preloaded, or nothing changed since) → instant; just replay
        # the reveal from the top.
        # Wait for the panel's resize to land first, so the page lays out at full height.
        def _replay():
            try:
                _web.eval("window.scrollTo(0,0);"
                          "window.__jkReplay&&window.__jkReplay();")
            except Exception:
                pass
        try:
            from aqt.qt import QTimer
            QTimer.singleShot(16, _replay)
        except Exception:
            _replay()
    _style_web(_web)
    _web.setFocus()
    _reglass()


_loaded_key = None


def _load_key():
    try:
        return (_mode, int(mw.col.decks.current()["id"]), int(mw.col.mod))
    except Exception:
        return None


_page_ready = False       # the graphs page has been fully loaded at least once


# ↑ at the top of Stats hands the keyboard to the toolbar (keep moving between pages).
_UP_TO_TOOLBAR_JS = ("document.addEventListener('keydown',function(e){"
                     "if(e.key!=='ArrowUp'||e.metaKey||e.ctrlKey||e.altKey)return;"
                     "var t=e.target;if(t&&/INPUT|TEXTAREA|SELECT/.test(t.tagName))return;"
                     "if((window.scrollY||document.documentElement.scrollTop)>2)return;"
                     "e.preventDefault();var f=window.pycmd||window.bridgeCommand;"
                     "if(f)f('janki:toolbar');},true);")


def _pad_js() -> str:
    """The same controller → key reader the deck list uses (so ↑ etc. work in Stats)."""
    try:
        from ..user import css as _css
        return _css._pad_nav_js()
    except Exception:
        return ""


def _install_page_script() -> None:
    """Inject the glass CSS + reveal script at DOCUMENT CREATION (before the page paints),
    so a fresh load never flashes Anki's opaque canvas or finished cards first. Rebuilt
    before each full load (tint/font may have changed; hold = panel closed)."""
    try:
        from aqt.qt import QWebEngineScript
        scripts = _web.page().scripts()
        for old in scripts.find("janki-stats"):
            scripts.remove(old)
        src = ("window.__jkHold=%s;" % ("false" if is_open() else "true")
               + (_page_js() if _glass_on() else "") + _ANIM_JS + _UP_TO_TOOLBAR_JS
               + _pad_js())
        sc = QWebEngineScript()
        sc.setName("janki-stats")
        sc.setSourceCode(src)
        sc.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        sc.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        sc.setRunsOnSubFrames(False)
        scripts.insert(sc)
    except Exception as exc:
        log("stats page script: %s" % exc)


def _ensure_loaded(force: bool = False) -> bool:
    """Bring the page up to date. Full SvelteKit load only the first time (or when forced);
    afterwards a changed selection / collection just re-queries the data in place.
    Returns True if a FULL load was started."""
    global _loaded_key, _page_ready
    key = _load_key()
    if force or not _page_ready:
        _loaded_key = key
        _page_ready = True
        _install_page_script()
        _web.load_sveltekit_page("graphs")
        return True
    if key is None or key != _loaded_key:
        _refresh_data()
    return False


def _preload() -> None:
    """Build the panel and load the graphs page in the background after startup, so the
    first Stats click shows it instantly instead of spinning up a web page."""
    try:
        if not _cfg().get("stats_in_main", True) or getattr(mw, "col", None) is None:
            return
        from ..util import compat
        if compat.onigiri_on():          # Onigiri uses Anki's own Stats window
            return
        if _panel is None:
            _build()
        global _mode
        _mode = "col"
        _ensure_loaded()
    except Exception as exc:
        log("stats preload: %s" % exc)


# A short fade + drop-in for the deck list / Practice view when you switch to it (Stats has
# its own staggered card reveal). Runs in the page itself (Qt opacity effects blank or
# de-glass a web view); skipped under reduced motion; nothing lingers after it ends.
_DROP_JS = ("(function(){try{var b=document.body;if(!b)return;b.style.transition='';"
            "b.style.opacity='';b.style.transform='';"
            "if(window.matchMedia&&matchMedia('(prefers-reduced-motion: reduce)')"
            ".matches)return;if(!b.animate)return;"
            "document.documentElement.animate([{opacity:0,transform:'translateY(-8px)'},"
            "{opacity:1,transform:'none'}],{duration:200,easing:'cubic-bezier(.2,.8,.2,1)'});"
            "}catch(e){}})();")
_animate_next_deck = False

# The outgoing view fades out (and dips slightly) while the switch happens.
_FADE_OUT_JS = ("(function(){try{if(window.matchMedia&&matchMedia('(prefers-reduced-motion: "
                "reduce)').matches)return;var b=document.body;if(!b)return;"
                "b.style.transition='opacity .14s ease-out,transform .14s ease-out';"
                "b.style.opacity='%s';b.style.transform='translateY(3px)';}catch(e){}})();")


def _page_sfx(name="page"):
    try:
        from . import sfx
        sfx.play(name)
    except Exception:
        pass


def fade_then(fn, web=None, ms: int = 0, to: float = 0.35, sound: str = "page") -> None:
    """Fade the current view out and run `fn` (the actual switch). Page switches start at
    once (ms=0): the old page fades WHILE the new one builds, instead of waiting for the
    fade and then for the build. Instant panel swaps (Stats) pass a short delay so their
    fade-out is still seen."""
    _page_sfx(sound)
    try:
        if web is None and getattr(mw, "state", None) == "review":
            # a card (its own scroll layer) fading under the page fade left its top
            # edge behind as a white bar until the next page drew — hide it outright
            mw.web.eval("document.documentElement.style.setProperty('visibility','hidden','important')")
        else:
            (web or mw.web).eval(_FADE_OUT_JS % to)
    except Exception:
        pass
    try:
        from aqt.qt import QTimer
        QTimer.singleShot(max(0, int(ms)), fn)
    except Exception:
        fn()


_defer_close = False      # Stats is fading out; don't let navigation close it instantly
_opening = False          # a Stats open is scheduled (ignore repeat clicks meanwhile)


def close_soon(ms: int = 70, timeout: int = 1500, sound: str = "page") -> None:
    """Leave Stats for another page. The stats page fades out while the deck list behind it
    is redrawn, and Stats is only removed once that NEW page has loaded (at least `ms` for
    the fade, at most `timeout`). Revealing the collapsed list any earlier showed its last
    painted frame — the old deck list or Practice view — for a moment."""
    global _defer_close
    if not is_open():
        return
    _defer_close = True
    _page_sfx(sound)
    try:
        from ..util import perf_probe as _pp
        _pp.begin("leave Stats (close_soon)")
    except Exception:
        _pp = None
    try:
        _web.eval("(function(){try{var b=document.body;if(!b)return;b.style.transition="
                  "'opacity .07s ease-out,transform .07s ease-out';b.style.opacity='0.35';"
                  "b.style.transform='translateY(4px)';}catch(e){}})();")
    except Exception:
        pass
    import time as _time
    from aqt.qt import QTimer
    t0 = _time.monotonic()
    state = {"done": False}

    def _done(why="load"):
        global _defer_close
        if state["done"]:
            return
        state["done"] = True
        if _pp:
            _pp.mark("stats closes (%s)" % why)
        try:
            mw.web.loadFinished.disconnect(_on_load)
        except Exception:
            pass
        _defer_close = False
        global _held_drop
        held, _held_drop = _held_drop, False
        close(animate=False)
        if held:                                 # the new page's own drop-in, once
            try:
                mw.web.eval("document.documentElement.classList.add('jk-go');")
            except Exception:
                pass
        else:
            drop_in(mw.web)                      # the new list is ready → drop it in

    def _on_load(_ok=True):
        if _pp:
            _pp.mark("new page loadFinished")
        wait = int(ms - (_time.monotonic() - t0) * 1000)
        QTimer.singleShot(max(0, wait), _done)

    try:
        mw.web.loadFinished.connect(_on_load)
    except Exception:
        pass
    QTimer.singleShot(timeout, lambda: _done("TIMEOUT"))   # no page load came → close anyway


def fade_close() -> None:
    """Stats → deck list with the fade: stats page fades out, then the list drops in."""
    if is_open():
        fade_then(close, _web, 50)


def drop_in(web=None) -> None:
    try:
        (web or mw.web).eval(_DROP_JS)
    except Exception:
        pass


def fast_deck_redraw() -> bool:
    """Redraw the deck list re-using the deck tree Anki already has (skips the background
    database query — the slow part of a switch). Only when the list isn't stale (reviews /
    edits since set _refresh_needed). Returns False when a full refresh is needed."""
    try:
        db = mw.deckBrowser
        if getattr(mw, "state", None) != "deckBrowser" or getattr(db, "_refresh_needed", True) \
                or getattr(db, "_render_data", None) is None:
            return False
        db._renderPage(reuse=True)
        return True
    except Exception as exc:
        log("fast deck redraw: %s" % exc)
        return False


def animate_next_deck_render() -> None:
    """The next deck-list render (Practice ↔ Decks switch) plays the drop-in."""
    global _animate_next_deck
    _animate_next_deck = True


# Baked into the deck list's own HTML when a switch is pending, so the drop-in starts on the
# page's FIRST paint instead of waiting for the load to finish + a JS round trip (the full
# deck list takes longer to build than the Practice view, so that wait was noticeable).
# On <html> (not <body>): Janki's own deck-list fade (html.glass-fading body{animation})
# would otherwise override it; on the root the two simply combine.
# Starts at the level the outgoing page faded to (.35), so the switch is one continuous
# dip instead of fade-out → blank → fade-in; the generic page fade stands down for it
# (the two multiplied back to a blank first frame).
# Held on its first frame until the page has actually painted (two rAFs): started at
# style time, its first ~100 ms ran while the Calendar was still laying out, so the
# fade-in visibly jumped ahead instead of easing in.
_DROP_CSS = ("<style>html.glass-fading body{animation:none!important;}"
             "@media (prefers-reduced-motion: no-preference){html{animation:"
             "jkDrop .32s cubic-bezier(.2,.8,.2,1) both;}"
             "html:not(.jk-drop-go){animation-play-state:paused;}}"
             "@keyframes jkDrop{from{opacity:.35;transform:translateY(-6px);}"
             "to{opacity:1;transform:none;}}</style>"
             "<script>(function(){var d=document.documentElement,g=function(){d.classList.add('jk-drop-go');};"
             "requestAnimationFrame(function(){requestAnimationFrame(g);});setTimeout(g,250);})();</script>")


# Leaving Stats: the new page loads BEHIND the stats panel, so its drop-in waits,
# paused on its first (invisible) frame, and plays once Stats is gone (close_soon adds
# .jk-go). Playing it hidden and then again on reveal made the list blink.
_DROP_CSS_HELD = ("<style>html.glass-fading body{animation:none!important;}"
                  "html{animation:jkDropH .32s cubic-bezier(.2,.8,.2,1) both paused;}"
                  "html.jk-go{animation-play-state:running;}"
                  "@media (prefers-reduced-motion: reduce){html{animation:none;}}"
                  "@keyframes jkDropH{from{opacity:.35;transform:translateY(-6px);}"
                  "to{opacity:1;transform:none;}}</style>")
_held_drop = False


def _on_will_set_content(web_content, context) -> None:
    global _animate_next_deck, _held_drop
    try:
        from aqt.deckbrowser import DeckBrowser
        if _animate_next_deck and isinstance(context, DeckBrowser):
            _animate_next_deck = False
            if is_open() and _defer_close:
                _held_drop = True
                web_content.head += _DROP_CSS_HELD
            else:
                web_content.head += _DROP_CSS
            from ..platform import IS_WIN
            if IS_WIN:
                # Windows: opacity only, and quicker — moving the whole page (the
                # 6 px drop) redraws all of it each frame, which stuttered there
                web_content.head += ("<style>@keyframes jkDrop{from{opacity:.35}to{opacity:1}}"
                                     "@keyframes jkDropH{from{opacity:.35}to{opacity:1}}"
                                     "html{animation-duration:.2s!important}</style>")
    except Exception:
        pass


def close(animate: bool = True) -> None:
    if not is_open():
        return
    _collapse(_panel)
    try:
        _web.eval("window.__jkHide&&window.__jkHide();")   # hidden, ready for the next open
    except Exception:
        pass
    # Restore EVERYTHING that was collapsed (the host may have changed while open).
    for w in [w for w in list(_saved_heights) if w is not _panel]:
        try:
            _expand(w)
        except Exception:
            _saved_heights.pop(w, None)
    try:
        mw.web.setFocus()
    except Exception:
        pass
    if animate and not _animate_next_deck:     # a pending re-render animates instead
        drop_in(mw.web)
    _reglass()
    # Idle CPU: once Stats had been opened, a kept (collapsed, even page-hidden) Stats
    # view made Chromium's compositor spin a full core for the rest of the session with
    # the 120 Hz flag (measured ~100 % → ~4 % once freed). So the closed view is freed;
    # the next open builds a fresh one (~0.4 s). Config stats_free_on_close: false keeps it.
    if _cfg().get("stats_free_on_close", True):
        from aqt.qt import QTimer
        QTimer.singleShot(600, _free_panel)


def _free_panel() -> None:
    global _panel, _web, _page_ready, _loaded_key
    if _panel is None or is_open() or _defer_close or _opening:
        return
    old = _panel
    try:
        mw.mainLayout.removeWidget(old)
    except Exception:
        pass
    _saved_heights.pop(old, None)
    _panel = _web = None
    _page_ready = False
    _loaded_key = None
    try:
        old.hide()
        old.deleteLater()
    except Exception:
        pass
    try:
        from ..util import perf_probe
        perf_probe._w("stats view freed after close")
    except Exception:
        pass


def _on_state_change(new_state=None, *_a) -> None:
    # Any navigation in the main window (toolbar Decks, opening a deck, …) leaves stats —
    # unless a fade-out close is already under way (close_soon).
    if is_open() and not _defer_close:
        close()
    # Back on the deck list after reviews: refresh the (hidden) graphs quietly, so the next
    # Stats click shows current numbers instantly. Skipped while studying.
    if new_state == "deckBrowser" and _page_ready and _web is not None:
        try:
            from aqt.qt import QTimer

            def _bg():
                if is_open() or getattr(mw, "state", None) != "deckBrowser":
                    return
                global _mode
                _mode = "col"
                if _load_key() != _loaded_key:
                    _refresh_data()
            _when_idle(_bg, 2500)
        except Exception:
            pass


def _patched_on_stats(orig):
    def onStats(*a, **k):
        try:
            from aqt.utils import KeyboardModifiersPressed
            shift = KeyboardModifiersPressed().shift
        except Exception:
            shift = False
        if shift or not _cfg().get("stats_in_main", True):
            return orig(*a, **k)
        # Onigiri: Anki's own Stats window. The in-window page clashed with Onigiri's
        # chrome (from the reviewer its back button sat over the graphs).
        try:
            from ..util import compat
            if compat.onigiri_on():
                return orig(*a, **k)
        except Exception:
            pass
        try:
            if not mw._selectedDeck():
                return None
            # Clicking Stats while it's open (or already opening — e.g. a double-click) keeps
            # you in Stats; leave with Esc or another toolbar button.
            global _opening
            if is_open() or _opening:
                return None
            _opening = True

            def _go():
                global _opening
                _opening = False
                open_stats()
            # Fade the list fully out: it's hidden while Stats is up, and its last frame
            # is what flashes when Stats closes — it has to be blank.
            return fade_then(_go, None, 110, to=0.0, sound="stats")
        except Exception as exc:
            log("stats panel failed, using the window: %s" % exc)
            return orig(*a, **k)
    return onStats


# Background stats work (preload / quiet refresh) runs a backend graphs query; while it
# runs, a Decks/Practice click waits behind it. So it only starts once you've paused:
# any navigation or deck-list render pushes it back.
_idle = {"timer": None, "jobs": [], "ms": 0}


def _when_idle(fn, ms) -> None:
    from aqt.qt import QTimer
    if _idle["timer"] is None:
        t = QTimer(mw)
        t.setSingleShot(True)

        def _run():
            # Never while you're about to study or studying: the stats page shares the
            # renderer with the card, and its load stalled the first card's typing.
            if getattr(mw, "state", None) in ("overview", "review"):
                return                        # the next return to the deck list re-queues
            jobs, _idle["jobs"] = _idle["jobs"], []
            for j in jobs:
                try:
                    j()
                except Exception as exc:
                    log("stats idle job: %s" % exc)
        t.timeout.connect(_run)
        _idle["timer"] = t
    if fn not in _idle["jobs"]:
        _idle["jobs"].append(fn)
    _idle["ms"] = max(ms, _idle["ms"] if _idle["timer"].isActive() else 0)
    _idle["timer"].start(_idle["ms"])


def _bump_idle(*_a) -> None:
    t = _idle["timer"]
    if t is None:
        return
    if t.isActive():
        t.start(max(_idle["ms"], 2500))          # still busy → wait again
    elif _idle["jobs"] and getattr(mw, "state", None) == "deckBrowser":
        t.start(max(_idle["ms"], 2500))          # held back during study → run later


def _on_main_window_init() -> None:
    _fit_bottom_on_load()
    _trace_progress()
    # The toolbar's Stats link calls mw.onStats at click time; the "T" shortcut was bound
    # when the window was built, so rebind it to the patched handler as well.
    orig = mw.onStats
    mw.onStats = _patched_on_stats(orig)
    try:
        from aqt.qt import QTimer
        # Preloading the graphs page costs a whole web renderer (~100–200 MB) for as
        # long as Anki runs; it's built on the first Stats click unless you opt in.
        if _cfg().get("stats_preload", False):
            _when_idle(_preload, 6000)           # after launch settles + you pause
    except Exception:
        pass
    try:
        from aqt.qt import QShortcut, QKeySequence
        for sc in mw.findChildren(QShortcut):
            if sc.key() == QKeySequence("t"):
                try:
                    sc.activated.disconnect()
                except Exception:
                    pass
                sc.activated.connect(lambda: mw.onStats())
    except Exception as exc:
        log("stats shortcut: %s" % exc)


def _wrap_toolbar_links(links, toolbar) -> None:
    """Toolbar "Decks" while Stats is open: fade Stats out, then switch — the deck list
    drops in from its first frame (baked CSS). Plain Anki navigation closed Stats
    instantly, so the animation got lost in the page swap."""
    try:
        lh = getattr(toolbar, "link_handlers", None)
        if not isinstance(lh, dict) or "decks" not in lh:
            return
        cur = lh["decks"]
        if getattr(cur, "_janki_stats_wrapped", False):
            return

        def _decks(*a, **k):
            # the page sound on EVERY Decks click (it only played leaving Calendar,
            # Practice or Stats; from an overview or a review it was silent). Those
            # paths play it again a moment later, which sfx.play merges into one.
            _page_sfx("page")
            if getattr(mw, "state", None) == "review":
                # Card fades out, then the deck list builds. In 3 steps, not a smooth
                # fade: on the software-drawn glass every frame of a whole-page fade
                # (a big image especially) is a full redraw, and a continuous one
                # uncapped at 120 Hz hung; 3 frames cost next to nothing.
                try:
                    mw.web.eval("(function(){var d=document.documentElement;"
                                "if(d.animate&&!(window.matchMedia&&matchMedia("
                                "'(prefers-reduced-motion: reduce)').matches))"
                                "d.animate([{opacity:1},{opacity:0}],{duration:90,"
                                "easing:'steps(3,jump-end)',fill:'forwards'});})()")
                    # …and the switch waits for it: building the deck list holds the
                    # thread that draws frames, which froze the fade half-way
                    from aqt.qt import QTimer
                    QTimer.singleShot(90, lambda: cur(*a, **k))
                    return None
                except Exception:
                    pass
            if is_open():
                animate_next_deck_render()
                close_soon()                  # stats fades out while the list builds
                if fast_deck_redraw():
                    return None
                return cur(*a, **k)
            return cur(*a, **k)
        _decks._janki_stats_wrapped = True
        lh["decks"] = _decks
    except Exception as exc:
        log("stats decks wrap: %s" % exc)


# Starting a study session: the page on screen fades out fast, then the first card
# fades in over the empty window (user/css.py, first_card_fade). Short, so the gap
# between the two stays small.
STUDY_FADE_JS = ("(function(){try{if(window.matchMedia&&matchMedia('(prefers-reduced-motion: "
                 "reduce)').matches)return;var b=document.body;if(!b)return;"
                 "b.style.transition='opacity .08s ease-out';b.style.opacity='0';}catch(e){}})();")
STUDY_FADE_MS = 80


def study_fade_then(fn) -> None:
    try:
        mw.web.eval(STUDY_FADE_JS)
    except Exception:
        fn()
        return
    from aqt.qt import QTimer
    QTimer.singleShot(STUDY_FADE_MS, fn)


_PROF_FLAG = os.path.expanduser("~/.janki_studyprof")


def _profiled_study(fn):
    """Diagnostics (only while ~/.janki_studyprof exists): profile the switch into review
    up to the first card's show, written to ~/.janki_studyprof.txt."""
    if not os.path.exists(_PROF_FLAG):
        return fn()
    import cProfile, pstats, io, time
    pr, t0, ts = cProfile.Profile(), time.perf_counter(), []

    def shown(*_a):
        ts.append(time.perf_counter())
    gui_hooks.reviewer_did_show_question.append(shown)
    pr.enable()
    try:
        fn()
    finally:
        pr.disable()
        t1 = time.perf_counter()
        try:
            gui_hooks.reviewer_did_show_question.remove(shown)
        except Exception:
            pass
        out = io.StringIO()
        st = pstats.Stats(pr, stream=out)
        st.sort_stats("cumulative").print_stats(50)
        st.print_callers("_build_lecture_map|_get_map|match_event")
        with open(_PROF_FLAG + ".txt", "a") as f:
            f.write("switch call %.0f ms, question shown at %s ms\n\n" % (
                (t1 - t0) * 1000, ["%.0f" % ((t - t0) * 1000) for t in ts]))
            f.write(out.getvalue())


def _wrap_overview_study():
    """Study Now on a deck's overview (click, or Enter on the focused button) fades the
    overview out first. Overview.show() binds _linkHandler fresh each time, so the class
    patch reaches the existing overview too."""
    from aqt.overview import Overview
    if getattr(Overview, "_jk_study_fade", False):
        return
    Overview._jk_study_fade = True
    o_link = Overview._linkHandler
    pending = [False]

    def later(fn, hide=True):
        if pending[0]:
            return                               # a second press before the switch
        pending[0] = True

        def go():
            pending[0] = False
            try:
                import time as _tt
                from ..user.css import _prof_note
                _prof_note("py: switch start %d" % (_tt.time() * 1000))
            except Exception:
                pass
            if getattr(mw, "state", None) == "overview":
                _profiled_study(fn)
            # the hide must not outlive the overview: a page swapped in place (no
            # reload) kept it, and the first card stayed invisible until the 3 s safety
            try:
                mw.web.eval("document.body&&document.body.style.removeProperty('visibility')")
            except Exception:
                pass
        # the page already hid itself on the click (user/css.py, _OVERVIEW_KEYS_JS);
        # this covers a Study that came another way. Then switch straight away.
        from aqt.qt import QTimer
        try:
            from ..util import compat
            oni = compat.onigiri_on()
        except Exception:
            oni = False
        if hide and oni:
            # Onigiri's deck preview: a quick fade out, then the review
            try:
                mw.web.eval("(function(){var b=document.body;if(!b)return;"
                            "if(window.matchMedia&&matchMedia('(prefers-reduced-motion: reduce)')"
                            ".matches){b.style.setProperty('visibility','hidden','important');return;}"
                            "b.animate([{opacity:getComputedStyle(b).opacity},{opacity:0}],"
                            "{duration:120,easing:'ease-out',fill:'forwards'});})()")
            except Exception:
                pass
            QTimer.singleShot(120, go)
            return
        if hide:
            try:
                mw.web.eval("document.body&&document.body.style.setProperty("
                            "'visibility','hidden','important')")
            except Exception:
                pass
        QTimer.singleShot(0, go)

    def link(self, url):
        fading = url == "jkstudy"          # the page is fading itself out (css.py)
        if fading:
            url = "study"
        if url == "study":
            try:
                import time as _tt
                from ..user.css import _prof_note
                _prof_note("py: study received %d" % (_tt.time() * 1000))
            except Exception:
                pass
            if not pending[0]:
                _page_sfx("open")             # same sound by click or key, as from the Calendar
            return later(lambda: o_link(self, url), hide=not fading)
        return o_link(self, url)
    Overview._linkHandler = link


_IMG_SRC_RE = None


def _preload_next_cards(*_a) -> None:
    """On a deck's overview, load + decode the images of the next few cards in the
    background. Anki holds each card back until its images load (and the first
    card of a session found none cached), so Study Now's first card can show at once.
    Read-only: the queue is only peeked (get_queued_cards is idempotent)."""
    global _IMG_SRC_RE
    import re
    if _IMG_SRC_RE is None:
        _IMG_SRC_RE = re.compile(r"""<img[^>]+?src\s*=\s*["']([^"']+)["']""", re.I)

    def op(col):
        urls = []
        for qc in col.sched.get_queued_cards(fetch_limit=3).cards:
            try:
                html = col.get_card(qc.card.id).question()
            except Exception:
                continue
            for u in _IMG_SRC_RE.findall(html):
                if u not in urls and not u.startswith("data:"):
                    urls.append(u)
        return urls[:12]

    def done(urls):
        try:
            from ..user.css import _prof_note
            _prof_note("overview preload: %d image(s)" % len(urls or []))
        except Exception:
            pass
        if not urls or getattr(mw, "state", None) != "overview":
            return
        try:
            mw.web.eval("(function(U){window.__jkPre=window.__jkPre||[];U.forEach(function(u){"
                        "var i=new Image();i.decoding='async';i.src=u;window.__jkPre.push(i);"
                        "if(i.decode)i.decode().catch(function(){});});})(%s);" % json.dumps(urls))
        except Exception:
            pass
    # The review page's own scripts/styles, fetched into the cache now: the first
    # review after launch spent ~0.8 s loading its page before the card could show.
    try:
        base = mw.serverURL() + "_anki/"
        mw.web.eval("(function(U){U.forEach(function(u){try{fetch(u,{cache:'force-cache'})"
                    ".catch(function(){});}catch(e){}});})(%s);" % json.dumps(
                        [base + p for p in ("js/reviewer.js", "css/reviewer.css",
                                            "js/reviewer-bottom.js", "css/reviewer-bottom.css",
                                            "css/toolbar-bottom.css", "js/vendor/jquery.min.js")]))
    except Exception:
        pass
    # …and compiled: a cold first review spent ~0.4 s compiling Anki's 500 KB
    # reviewer.js. Run it once in a hidden throwaway frame (its own window, so the
    # overview is untouched); the browser keeps the compiled code for this session's
    # review page. Once per launch.
    if not getattr(mw, "_jk_rv_warm", False):
        mw._jk_rv_warm = True
        try:
            mw.web.eval(
                "(function(u){try{var f=document.createElement('iframe');"
                "f.setAttribute('aria-hidden','true');f.tabIndex=-1;"
                "f.style.cssText='position:fixed;width:0;height:0;border:0;left:-9999px;visibility:hidden';"
                "f.srcdoc='<script src=\"'+u+'\"><\\/script>';"
                "f.onload=function(){setTimeout(function(){f.remove();},300);};"
                "document.body.appendChild(f);}catch(e){}})(%s);"
                % json.dumps(mw.serverURL() + "_anki/js/reviewer.js"))
        except Exception:
            mw._jk_rv_warm = False
    # main thread: rendering runs other add-ons' card hooks, which may touch the GUI
    # (3 renders, a few ms, after the overview has drawn)
    if getattr(mw, "state", None) != "overview" or getattr(mw, "col", None) is None:
        return
    try:
        done(op(mw.col))
    except Exception as exc:
        log("preload next cards: %s" % exc)


_FIT_JS = ("(function(){var b=document.body;if(!b)return 0;"
           # deck/overview strips are a flex row centred in a body of height:100%, so
           # anything measured from the page (Anki's offsetHeight, element edges) follows
           # the strip's CURRENT height and never shrinks. Size from the buttons instead.
           "if(getComputedStyle(b).display!=='flex')return -1;"
           "var m=0;b.querySelectorAll('button').forEach(function(e){"
           "var r=e.getBoundingClientRect();if(r.height>m)m=r.height;});"
           "return m?Math.ceil(m+42):0;})()")


def _fit_bottom(web):
    """Size the bottom strip to its buttons (Anki's own measure can't shrink, and often
    reads the previous strip). Only the newest measure applies. Then tells the page
    (__jkShow, set by a swap after a review) once it has the new size."""
    gen = getattr(web, "_jk_fit_gen", 0) + 1
    web._jk_fit_gen = gen

    def _set(h, gen=gen):
        if gen != web._jk_fit_gen:
            return
        if h == -1:                       # not a deck/overview strip: Anki's measure
            web.evalWithCallback("document.documentElement.offsetHeight",
                                 lambda v: v and gen == web._jk_fit_gen and web.setFixedHeight(int(v)))
            return
        if h:
            web.setFixedHeight(int(h))
            web.eval("(function(H){var n=0;(function go(){"
                     "if(innerHeight!==H&&n++<20)return requestAnimationFrame(go);"
                     "window.__jkShow&&window.__jkShow();})();})(%d)" % int(h))
    try:
        web.evalWithCallback(_FIT_JS, _set)
    except Exception:
        pass


_BTN_LOOK_JS = ("(function(){var b=document.querySelector('body button:not(.jk-sp)');"
                # a strip already carrying the copied look must not be measured again
                "if(!b||document.getElementById('jk-strip-rev')||"
                "getComputedStyle(document.body).display!=='flex')return null;"
                "var c=getComputedStyle(b);return JSON.stringify({fs:c.fontSize,lh:c.lineHeight,"
                "ff:c.fontFamily,fw:c.fontWeight,h:b.getBoundingClientRect().height,"
                "bs:c.boxSizing});})()")


def _note_strip_button(web):
    """Remember how a button looks on a fresh deck/overview strip, so buttons moved into
    the Show Answer bar's page (after a review) can match it exactly — that page's own
    sheets made them shorter."""
    if getattr(web, "_jk_rev_page", False):
        return

    def got(v):
        try:
            if v:
                mw._jk_strip_btn = json.loads(v)
        except Exception:
            pass
    try:
        web.evalWithCallback(_BTN_LOOK_JS, got)
    except Exception:
        pass


def _strip_btn_css():
    d = getattr(mw, "_jk_strip_btn", None)
    if not d:
        return ""
    return ("<style>html body button:not(.jk-sp){font-size:%s!important;line-height:%s!important;"
            "font-family:%s!important;font-weight:%s!important;}</style>"
            # (no height: a measured border-box height set as a content-box height
            # added the padding again on every copy — buttons grew each time)
            % (d["fs"], d["lh"], d["ff"], d["fw"]))


def _strip_probe():
    """TEMP diagnostics: when the bottom strip's buttons are missing after launch (seen
    once on the Mac, not reproduced), record why to ~/.janki_strip_probe.txt."""
    web = getattr(mw, "bottomWeb", None)
    if web is None:
        return
    js = ("(function(){var b=document.body;if(!b)return 'nobody';var c=getComputedStyle(b);"
          "var q=b.querySelector('button');var o={url:location.href.slice(-40),bodyOp:c.opacity,"
          "bodyVis:c.visibility,disp:c.display,html:b.innerHTML.length,"
          "anims:b.getAnimations().map(function(a){return a.animationName||'waapi';}).join(','),"
          "ih:innerHeight,iw:innerWidth,htmlCls:document.documentElement.className};"
          "if(q){var r=q.getBoundingClientRect(),qc=getComputedStyle(q);o.btn=[r.top,r.bottom,r.width,"
          "qc.opacity,qc.visibility,qc.display,q.textContent.trim()].join('|');}"
          "return JSON.stringify(o);})()")

    def got(v):
        try:
            d = json.loads(v) if v and v.startswith("{") else {}
            btn = (d.get("btn") or "").split("|")
            ok = (web.isVisible() and d.get("bodyOp") == "1" and d.get("bodyVis") == "visible"
                  and len(btn) > 4 and btn[3] == "1" and btn[4] == "visible")
            if ok:
                return                      # only a broken strip is worth recording
            with open(os.path.expanduser("~/.janki_strip_probe.txt"), "a") as f:
                f.write("%s state=%s visible=%s geo=%s %s\n" % (
                    __import__("time").strftime("%H:%M:%S"), mw.state, web.isVisible(),
                    web.geometry().getRect(), v))
        except Exception:
            pass
    web.evalWithCallback(js, got)


def _fit_bottom_on_load():
    """Refit the main bottom strip whenever a new strip page finishes loading."""
    try:
        from aqt.qt import QTimer
        web = mw.bottomWeb
        if getattr(web, "_jk_fit_hooked", False):
            return
        web._jk_fit_hooked = True
        def _loaded(ok, web=web):
            _fit_bottom(web)
            QTimer.singleShot(200, lambda: _note_strip_button(web))
            QTimer.singleShot(150, lambda: _fit_bottom(web))   # after webfonts settle
        web.loadFinished.connect(_loaded)
        web.adjustHeightToFit = lambda web=web: _fit_bottom(web)
        std = web.stdHtml

        def stdHtml(*a, web=web, **k):
            web._jk_bar_ctx = None        # any new page: no in-place swaps until our draw
            return std(*a, **k)
        web.stdHtml = stdHtml
        # …and its buttons were built before Janki's hooks too (no Load Lectures)
        def _redraw_launch_strip():
            try:
                if mw.state == "deckBrowser":
                    mw.deckBrowser._drawButtons()
            except Exception:
                pass
        QTimer.singleShot(0, _redraw_launch_strip)
        # the launch deck list's strip loaded BEFORE this hook existed (main window
        # init comes after the first render), so it kept Anki's misfit height
        _fit_bottom(web)
        QTimer.singleShot(150, lambda: _fit_bottom(web))
        QTimer.singleShot(600, lambda: _fit_bottom(web))
        QTimer.singleShot(700, lambda: _note_strip_button(web))
        for _d in (3000, 8000):
            QTimer.singleShot(_d, _strip_probe)
    except Exception as exc:
        log("bottom fit: %s" % exc)


def _note_bottom_page(web_content, context):
    """Any new bottom-strip page not built by our draw (the Show Answer bar) ends
    in-place swaps: swapping deck buttons into it left the Show Answer bar on the
    deck list. (Reliable for every page load, unlike wrapping the view's stdHtml.)"""
    try:
        from aqt.reviewer import ReviewerBottomBar
        if isinstance(context, ReviewerBottomBar):
            mw.bottomWeb._jk_bar_ctx = None
            mw.bottomWeb._jk_rev_page = True
        else:
            # only other STRIP pages count: the deck list's own page (mw.web) also
            # passes through here, just before its strip is drawn, and cleared the flag
            from aqt.deckbrowser import DeckBrowserBottomBar
            from aqt.overview import OverviewBottomBar
            from aqt.toolbar import BottomToolbar
            if isinstance(context, (DeckBrowserBottomBar, OverviewBottomBar, BottomToolbar)):
                mw.bottomWeb._jk_rev_page = False
    except Exception:
        pass


# Leaving review: a fresh deck/overview strip page takes ~0.5 s to load, so its buttons
# came well after the page above. Instead the buttons go straight into the Show Answer
# bar's page, with this style giving them the deck strip's layout (same rules as
# user/css.py's deck/overview strip, prefixed to outrank the reviewer bar's own).
_STRIP_IN_REVIEW_CSS = (
    "<style>html,html body{overflow:hidden!important;margin:0!important;}html{height:100%!important;}"
    "html body{display:flex!important;justify-content:center!important;align-items:flex-end!important;"
    "gap:6px!important;height:100%!important;padding:0 0 18px 0!important;box-sizing:border-box!important;"
    "visibility:visible!important;}"
    "html body #outer,html body #header,html body #header tbody,html body #header tr,"
    "html body #header td,html body #innertable,html body #innertable tbody,html body #innertable tr,"
    "html body #innertable td,html body #middle,html body #middle center,html body #middle table,"
    "html body #middle tbody,html body #middle tr,html body #middle td{display:contents!important;}"
    "html body button{padding:6px 14px!important;min-width:0!important;white-space:nowrap!important;}"
    "</style>")


def _leave_review_bar(new_state, old_state):
    """Leaving review: the next strip takes ~0.5 s to load, and until then the Show
    Answer bar stayed up on the deck list. Hide it at once."""
    if old_state != "review" or new_state == "review":
        return
    try:
        # hidden at once, not faded: the deck list renders on the main thread right
        # after this, which froze a fade at ~30 % for a third of a second (recording)
        mw.bottomWeb.eval("document.body&&document.body.style.setProperty("
                          "'visibility','hidden','important')")
    except Exception:
        pass


def _dedupe_bottom_draws():
    """Bottom strip (Get Shared… / Study Progress / Options…): Anki rebuilds it as a
    whole new page on every draw, which takes ~0.5 s on the glass window — the buttons
    vanished and came back half a second after the page above had switched. When the
    strip's context type is unchanged (same head/CSS), swap just its buttons in place
    (instant, with a short fade-in); identical redraws are skipped."""
    import time
    from aqt.toolbar import BottomBar
    if getattr(BottomBar.draw, "_jk_dedupe", False):
        return
    orig = BottomBar.draw
    last = {"web": None, "ctx": None, "buf": None, "t": 0.0}

    def draw(self, buf="", web_context=None, link_handler=None):
        ctx = type(web_context).__name__ if web_context is not None else None
        # the deck list and overview strips get the same styling (css.py), so moving
        # between them swaps buttons in place instead of reloading the strip
        if ctx in ("DeckBrowserBottomBar", "OverviewBottomBar"):
            ctx = "strip"        # Practice too: its relabel is applied to swaps (_swap_html)
        now = time.monotonic()
        # the strip's current page must be one OUR draw built with this context; the
        # reviewer (and others) load the strip with stdHtml directly, and swapping
        # buttons into that page (Show Answer bar, hidden until a card shows) made
        # them never appear
        same_page = (ctx is not None and getattr(self.web, "_jk_bar_ctx", None) == ctx
                     and last["web"] is self.web and last["ctx"] == ctx)
        # compare what would be SHOWN: Decks and Practice get the same raw buttons from
        # Anki and differ only by our transform, so a Decks strip was "identical" to the
        # Practice one and the switch was skipped
        key = _swap_html(self, buf, web_context)
        # same buttons already showing: nothing to do (expanding/collapsing a deck
        # redraws the deck list and its strip; the swap made the buttons flicker)
        if same_page and key == last["buf"]:
            if link_handler is not None:          # still route clicks to the newest handler
                try:
                    self.web.set_bridge_command(link_handler, web_context)
                except Exception:
                    pass
            return
        # (never DURING review: a late overview redraw — its counts arrive
        # asynchronously — swapped Options… over a freshly loaded Show Answer bar)
        if getattr(mw, "state", None) == "review" and self.web is mw.bottomWeb:
            return
        review_page = (ctx == "strip" and link_handler is not None and self.web is mw.bottomWeb
                       and getattr(self.web, "_jk_bar_ctx", None) is None
                       and getattr(self.web, "_jk_rev_page", False))
        if (review_page or same_page) and link_handler is not None:
            try:
                self.web.set_bridge_command(link_handler, web_context)
                if review_page:
                    self.web.eval("window.__jkBtnCss=%s" % json.dumps(_strip_btn_css()))
                self.web.eval(_SWAP_JS % (json.dumps(key), "true" if review_page else "false"))
                if review_page:
                    self.web._jk_bar_ctx = ctx
                    self.web._jk_rev_page = False
                last.update(web=self.web, ctx=ctx, buf=key, t=now)
                return
            except Exception as exc:
                log("strip swap: %s" % exc)
        last.update(web=self.web, ctx=ctx, buf=key, t=now)
        r = orig(self, buf=buf, web_context=web_context, link_handler=link_handler)
        self.web._jk_bar_ctx = ctx        # set after orig: its stdHtml clears it
        return r
    draw._jk_dedupe = True
    BottomBar.draw = draw


def _trace_progress():
    """Diagnostics (only while ~/.janki_studyprof exists): log who opens Anki's
    progress window ("Processing…") to ~/.janki_studyprof.txt with a short stack."""
    if not os.path.exists(_PROF_FLAG):
        return
    import traceback

    def note(what):
        try:
            st = "".join(traceback.format_stack(limit=12)[:-2])
            with open(_PROF_FLAG + ".txt", "a") as f:
                f.write("== progress: %s\n%s\n" % (what, st))
        except Exception:
            pass
    try:
        pm = mw.progress
        orig_start = pm.start

        def start(*a, **k):
            note("progress.start label=%r" % (k.get("label"),))
            return orig_start(*a, **k)
        pm.start = start
        tm = mw.taskman
        orig_wp = tm.with_progress

        def with_progress(*a, **k):
            note("taskman.with_progress label=%r" % (k.get("label"),))
            return orig_wp(*a, **k)
        tm.with_progress = with_progress
    except Exception as exc:
        log("progress trace: %s" % exc)


def _swap_html(bar, buf, web_context):
    """What a fresh strip page would hold: the hook-added buttons too (Load Lectures),
    which a page swap otherwise skipped."""
    html = bar._centerBody % buf
    try:
        from aqt.deckbrowser import DeckBrowserBottomBar
        if isinstance(web_context, DeckBrowserBottomBar):
            from ..user.css import deck_strip_extras, practice_strip
            from . import practice
            html = practice_strip(html) if getattr(practice, "_practice_view", False) \
                else deck_strip_extras(html)
    except Exception:
        pass
    return html


# Swap new buttons into the strip page already on screen and fade them in (100 ms).
# rev: the page is the Show Answer bar's (just back from a review) — it gets the deck
# strip's stylesheet and layout, and stays hidden until resized to the new buttons
# (_fit_bottom → __jkShow; 0.4 s safety), or they showed clipped for a frame.
_SWAP_JS = (
    "(function(h,rev){var b=document.body;if(!b)return;"
    "var M=window.matchMedia&&matchMedia('(prefers-reduced-motion: reduce)').matches;"
    "function fade(){if(!M&&b.animate)b.animate([{opacity:0},{opacity:1}],{duration:100,easing:'ease-out'});}"
    "function fit(){try{pycmd('janki:stripfit');}catch(e){}}"
    "b.getAnimations().forEach(function(a){a.cancel();});"
    "if(rev){var L=document.querySelector('link[href*=\"reviewer-bottom\"]');"
    " if(L){var T=document.createElement('link');T.rel='stylesheet';"
    "  T.href=L.getAttribute('href').replace('reviewer-bottom','toolbar');"
    "  T.onload=fit;L.parentNode.replaceChild(T,L);}"
    " var R=document.getElementById('jk-rev-layout');if(R)R.remove();"
    " document.documentElement.classList.add('jk-bar-on');"
    # in <head>: later swaps replace the body
    " var X=document.createElement('div');X.id='jk-strip-rev';X.style.display='none';document.head.appendChild(X);"
    " X.innerHTML=%s+(window.__jkBtnCss||'');"
    " b.style.setProperty('visibility','hidden','important');"
    " window.__jkShow=function(){window.__jkShow=null;b.style.removeProperty('visibility');fade();};"
    " setTimeout(function(){window.__jkShow&&window.__jkShow();},400);}"
    "b.innerHTML=h;"
    "if(!rev){b.style.removeProperty('visibility');fade();fit();}"
    # (% in the CSS — height:100% — doubled for the per-swap % formatting)
    "})(%%s,%%s);" % json.dumps(_STRIP_IN_REVIEW_CSS).replace("%", "%%"))


def _quiet_deck_open():
    """Clicking a deck runs Anki's set_current_deck as a CollectionOp, which shows the
    "Processing…" window if it waits past ~0.5 s. Right after launch it queues behind
    the collection work started then (traced: deckbrowser.set_current_deck), so the
    window popped up on the first deck opened. Same op and undo/refresh handling,
    just no progress window."""
    from aqt.deckbrowser import DeckBrowser
    if getattr(DeckBrowser.set_current_deck, "_jk_quiet", False):
        return

    def set_current_deck(self, deck_id):
        from aqt.operations import on_op_finished
        m = self.mw

        def op():
            return m.col.decks.set_current(deck_id)

        def done(fut):
            try:
                res = fut.result()
            except Exception:
                return orig(self, deck_id)          # fall back to Anki's own
            try:
                m.onOverview()
            finally:
                on_op_finished(m, res, self)
        try:
            m.taskman.run_in_background(op, done, uses_collection=True)
        except TypeError:                            # older taskman signature
            m.taskman.run_in_background(op, done)
    orig = DeckBrowser.set_current_deck
    set_current_deck._jk_quiet = True
    DeckBrowser.set_current_deck = set_current_deck


def install() -> None:
    global _installed
    if _installed:
        return
    _installed = True
    try:
        _quiet_deck_open()
    except Exception as exc:
        log("quiet deck open: %s" % exc)
    try:
        _dedupe_bottom_draws()
        gui_hooks.webview_will_set_content.append(_note_bottom_page)
        gui_hooks.state_will_change.append(_leave_review_bar)
    except Exception as exc:
        log("bottom dedupe: %s" % exc)
    try:
        _wrap_overview_study()
    except Exception as exc:
        log("study fade: %s" % exc)
    try:
        from aqt.qt import QTimer
        def _schedule_preload(*_a):
            # under Onigiri the deck preview brightens in over ~0.24 s; image decodes
            # and the reviewer.js warm-up on the same thread made it stutter, so they
            # wait until it's done
            try:
                from ..util import compat
                delay = 450 if compat.onigiri_on() else 120
            except Exception:
                delay = 120
            QTimer.singleShot(delay, _preload_next_cards)
        gui_hooks.overview_did_refresh.append(_schedule_preload)
    except Exception as exc:
        log("preload hook: %s" % exc)
    try:
        gui_hooks.main_window_did_init.append(_on_main_window_init)
        gui_hooks.state_did_change.append(_on_state_change)
        gui_hooks.state_did_change.append(_bump_idle)
        gui_hooks.deck_browser_did_render.append(_bump_idle)
        gui_hooks.webview_will_set_content.append(_on_will_set_content)
        gui_hooks.top_toolbar_did_init_links.append(_wrap_toolbar_links)
    except Exception as exc:
        log("stats embed: %s" % exc)
