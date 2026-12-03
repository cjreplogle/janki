"""Build the real-CT sets from NLM's own Visible Human CT slices, on this computer.

The user downloads the plain CT PNGs from NLM (Male: …/Male-Images/PNG_format/radiological/normalCT, cvm####f.png;
Female: …/Female-Images/PNG_format/radiological/normalCT, cvf####f.png), as a folder or a .zip. Nothing from NLM
ships with Janki: only the small settings in assets/anatomy3d/realct/*.json (grid, crop, per-slice pixel size from
NLM's headers, alignment anchors). The maths runs as JavaScript in a hidden web view (assets/anatomy3d/realct.js;
Anki's Python has no numpy) and gives byte-identical output to tools/anatomy3d/vhp/pack_vhm.py / pack_vhf.py.
CT only: no cryosections or MRI (the cards hide those views for a set built this way).
"""
import base64
import json
import os
import re
import zipfile

from aqt.qt import QProgressDialog, Qt, QTimer, QUrl

_ASSETS = os.path.join(os.path.dirname(__file__), "..", "..", "assets", "anatomy3d")
_SLICE = re.compile(r"(?:^|/)cv([mf])(\d{4})f\.png$", re.I)
SETS = {"m": "vhm", "f": "vhf"}
NLM_URL = {"vhm": "https://data.lhncbc.nlm.nih.gov/public/Visible-Human/Male-Images/PNG_format/radiological/normalCT/index.html",
           "vhf": "https://data.lhncbc.nlm.nih.gov/public/Visible-Human/Female-Images/PNG_format/radiological/normalCT/index.html"}


def spec(s):
    with open(os.path.join(_ASSETS, "realct", s + ".json"), encoding="utf-8") as f:
        return json.load(f)


class Source:
    """NLM CT slices found in a folder or a .zip: {set: {slice number: reader}}."""

    def __init__(self, path):
        self.zip = None
        self.found = {}
        if path.lower().endswith(".zip"):
            self.zip = zipfile.ZipFile(path)
            for name in self.zip.namelist():
                m = _SLICE.search(name)
                if m:
                    self.found.setdefault(SETS[m.group(1).lower()], {})[int(m.group(2))] = ("z", name)
        else:
            folder = path if os.path.isdir(path) else os.path.dirname(path)
            for name in os.listdir(folder):
                m = _SLICE.search(name)
                if m:
                    self.found.setdefault(SETS[m.group(1).lower()], {})[int(m.group(2))] = ("f", os.path.join(folder, name))

    def read(self, ref):
        kind, where = ref
        if kind == "z":
            return self.zip.read(where)
        with open(where, "rb") as f:
            return f.read()

    def missing(self, s):
        have = self.found.get(s, {})
        return [n for n in spec(s)["meta"]["fresh"]["slices"] if n not in have]

    def close(self):
        if self.zip:
            self.zip.close()


_DRIVER = r"""
window.JKB={st:'idle',err:null,res:null};
JKB.start=function(c){JKB.b=new JKRealCT.Builder(c);JKB.res=null;JKB.st='idle';};
JKB.feed=function(b64,px){JKB.st='busy';var s=atob(b64),u=new Uint8Array(s.length);
 for(var i=0;i<s.length;i++)u[i]=s.charCodeAt(i);
 JKB.b.slice(u,px).then(function(){JKB.st='idle';},function(e){JKB.err=String(e&&e.message||e);JKB.st='err';});};
JKB.finish=function(){JKB.st='busy';JKB.b.finish().then(function(r){JKB.res=r;JKB.st='done';},
 function(e){JKB.err=String(e&&e.message||e);JKB.st='err';});};
JKB.size=function(k){return JKB.res&&JKB.res[k]?JKB.res[k].length:0;};
JKB.take=function(k,o,n){var a=JKB.res[k].subarray(o,o+n),b='';
 for(var i=0;i<a.length;i+=32768)b+=String.fromCharCode.apply(null,a.subarray(i,i+32768));return btoa(b);};
"""

_CHUNK = 4 << 20


class Build:
    """Runs one or more sets through the converter; calls done(built_sets, error_or_None) on the main thread."""

    def __init__(self, parent, src, sets, done):
        from aqt.qt import QWebEngineView
        self.src, self.sets, self.done_cb = src, list(sets), done
        self.built, self.cancelled = [], False
        self.total = sum(len(spec(s)["meta"]["fresh"]["slices"]) for s in self.sets)
        self.progress = QProgressDialog("Preparing…", "Cancel", 0, self.total + 2 * len(self.sets), parent)
        self.progress.setWindowTitle("Real CT images")
        self.progress.setWindowModality(Qt.WindowModality.WindowModal)
        self.progress.setMinimumDuration(0)
        self.progress.canceled.connect(self._cancel)
        self.count = 0
        self.view = QWebEngineView()
        with open(os.path.join(_ASSETS, "realct.js"), encoding="utf-8") as f:
            code = f.read()
        self.view.loadFinished.connect(self._loaded)
        self.view.setHtml("<!doctype html><html><body><script>" + code + _DRIVER + "</script></body></html>",
                          QUrl("about:blank"))

    # ---- plumbing
    def _js(self, code, cb=None):
        if cb is None:
            self.view.page().runJavaScript(code)
        else:
            self.view.page().runJavaScript(code, cb)

    def _wait(self, then):
        """Poll JKB.st until the page is idle / done; then(state)."""
        def check(st):
            if self.cancelled:
                return
            if st in ("busy", None):
                QTimer.singleShot(5, lambda: self._js("JKB.st", check))
            elif st == "err":
                self._js("JKB.err", lambda e: self._finish("The converter stopped: %s" % e))
            else:
                then(st)
        self._js("JKB.st", check)

    def _cancel(self):
        if self.cancelled:
            return
        self.cancelled = True
        self._cleanup()
        self.done_cb(self.built, None)

    def _cleanup(self):
        try:
            self.progress.canceled.disconnect(self._cancel)   # closing the dialog would emit canceled
        except Exception:
            pass
        try:
            self.progress.close()
        except Exception:
            pass
        try:
            self.view.deleteLater()
        except Exception:
            pass
        try:
            self.src.close()
        except Exception:
            pass

    def _finish(self, err=None):
        if self.cancelled:
            return
        self._cleanup()
        self.done_cb(self.built, err)

    # ---- per set
    def _loaded(self, ok):
        if not ok:
            self._finish("Couldn't start the converter.")
            return
        self._next_set()

    def _next_set(self):
        if self.cancelled:
            return
        if not self.sets:
            self._finish()
            return
        self.cur = self.sets.pop(0)
        sp = spec(self.cur)
        f = sp["meta"]["fresh"]
        cfg = {"G": sp["G"], "NG": sp["NG"], "lo": f["lo"], "hi": f["hi"], "crop": f.get("crop", [0, 0]),
               "nx": f["nx"], "ny": f["ny"], "half": bool(sp.get("half"))}
        self.queue = list(f["slices"])
        self.px = sp["px"]
        self.pxd = sp.get("px_default", 0.9375)
        self.spec = sp
        self.progress.setLabelText("Building the %s CT (%d slices)…" % (
            "male" if self.cur == "vhm" else "female", len(self.queue)))
        self._js("JKB.start(%s)" % json.dumps(cfg))
        self._wait(lambda st: self._feed())

    def _feed(self):
        if self.cancelled:
            return
        if not self.queue:
            self._js("JKB.finish()")
            self._wait(lambda st: self._collect())
            return
        n = self.queue.pop(0)
        try:
            data = self.src.read(self.src.found[self.cur][n])
        except Exception as exc:
            self._finish("Couldn't read slice %d: %s" % (n, exc))
            return
        px = self.px.get(str(n), self.pxd)
        self._js("JKB.feed('%s',%r)" % (base64.b64encode(data).decode("ascii"), float(px)))
        self.count += 1
        self.progress.setValue(self.count)
        self._wait(lambda st: self._feed())

    def _collect(self):
        self.parts = {"full": [], "half": []}
        self.keys = ["full"] + (["half"] if self.spec.get("half") else [])
        self._take_next()

    def _take_next(self):
        if self.cancelled:
            return
        if not self.keys:
            self._write()
            return
        k = self.keys[0]

        def got_size(n):
            self.sz = int(n or 0)
            self.off = 0
            self._pull(k)
        self._js("JKB.size('%s')" % k, got_size)

    def _pull(self, k):
        if self.off >= self.sz:
            self.keys.pop(0)
            self._take_next()
            return

        def got(b64):
            if not b64:
                self._finish("The converter returned nothing.")
                return
            self.parts[k].append(base64.b64decode(b64))
            self.off += _CHUNK
            self._pull(k)
        self._js("JKB.take('%s',%d,%d)" % (k, self.off, _CHUNK), got)

    def _write(self):
        s, sp = self.cur, self.spec
        d = os.path.join(_ASSETS, s)
        os.makedirs(d, exist_ok=True)
        meta = sp["meta"]
        try:
            with open(os.path.join(d, "_jk3d_%s_%s" % (s, meta["fresh"]["file"])), "wb") as f:
                f.write(b"".join(self.parts["full"]))
            if "fresh2" in meta and self.parts["half"]:
                with open(os.path.join(d, "_jk3d_%s_%s" % (s, meta["fresh2"]["file"])), "wb") as f:
                    f.write(b"".join(self.parts["half"]))
            else:
                meta = {k: v for k, v in meta.items() if k != "fresh2"}
            with open(os.path.join(d, "_jk3d_%s.json" % s), "w", encoding="utf-8") as f:
                json.dump(meta, f, separators=(",", ":"))
            # Janki's own structure labels for this CT (TotalSegmentator output + model fit; no scan data),
            # made for exactly this crop, so they line up with the CT built here
            import shutil
            for extra in ("_jk3d_%s_seg.json" % s, "_jk3d_%s_seg.bin.gz" % s):
                src_x = os.path.join(_ASSETS, "realct", extra)
                if os.path.isfile(src_x):
                    shutil.copyfile(src_x, os.path.join(d, extra))
        except OSError as exc:
            self._finish("Couldn't save the CT: %s" % exc)
            return
        self.parts = None
        self.built.append(s)
        self.count += 2
        self.progress.setValue(self.count)
        self._next_set()


def has_full_set(s):
    """A full set (cryosections etc., e.g. built with the tools/ scripts) is already here: don't overwrite it."""
    try:
        with open(os.path.join(_ASSETS, s, "_jk3d_%s.json" % s), encoding="utf-8") as f:
            return bool(json.load(f).get("cryo"))
    except (OSError, ValueError):
        return False


# ---- download NLM's CT slices straight from NLM (the original source), then build
_NLM_BASE = "https://data.lhncbc.nlm.nih.gov/public/Visible-Human/"


def download_mb(s):
    return {"vhm": 109, "vhf": 414}.get(s, 0)


def cache_dir(s):
    import tempfile
    return os.path.join(tempfile.gettempdir(), "janki-nlm-ct", s)


class Download:
    """Fetch every CT slice of set s from NLM into a temp folder (resumes; 8 at a time), then done(folder, err)."""

    def __init__(self, parent, s, done):
        from aqt import mw
        sp = spec(s)
        self.s, self.done_cb, self.cancelled = s, done, False
        self.dir = cache_dir(s)
        os.makedirs(self.dir, exist_ok=True)
        pre = sp["nlm_prefix"]
        self.names = ["%s%df.png" % (pre, n) for n in sp["meta"]["fresh"]["slices"]]
        self.url = _NLM_BASE + sp["nlm_folder"] + "/"
        self.progress = QProgressDialog("Downloading the %s CT from NLM (about %d MB)…" % (
            "male" if s == "vhm" else "female", download_mb(s)), "Cancel", 0, len(self.names), parent)
        self.progress.setWindowTitle("Real CT images")
        self.progress.setWindowModality(Qt.WindowModality.WindowModal)
        self.progress.setMinimumDuration(0)
        self.progress.canceled.connect(self._cancel)
        self.got = 0
        mw.taskman.run_in_background(self._run, self._finished)

    def _cancel(self):
        self.cancelled = True

    def _tick(self):
        if not self.cancelled:
            try:
                self.progress.setValue(self.got)
            except Exception:
                pass

    def _one(self, name):
        import urllib.request
        dst = os.path.join(self.dir, name)
        if os.path.exists(dst) and os.path.getsize(dst) > 1000:
            return
        last = None
        for _ in range(4):
            if self.cancelled:
                return
            try:
                req = urllib.request.Request(self.url + name, headers={"User-Agent": "Janki (Anki add-on)"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    data = r.read()
                if not data.startswith(b"\x89PNG"):
                    raise ValueError("not a PNG")
                with open(dst + ".part", "wb") as f:
                    f.write(data)
                os.replace(dst + ".part", dst)
                return
            except Exception as exc:
                last = exc
        raise RuntimeError("%s: %s" % (name, last))

    def _run(self):
        from concurrent.futures import ThreadPoolExecutor
        from aqt import mw
        with ThreadPoolExecutor(8) as ex:
            for _ in ex.map(self._one, self.names):
                self.got += 1
                if self.got % 8 == 0 or self.got == len(self.names):
                    mw.taskman.run_on_main(self._tick)
                if self.cancelled:
                    break

    def _finished(self, fut):
        try:
            self.progress.canceled.disconnect(self._cancel)
        except Exception:
            pass
        try:
            self.progress.close()
        except Exception:
            pass
        if self.cancelled:
            self.done_cb(None, None)
            return
        try:
            fut.result()
        except Exception as exc:
            self.done_cb(None, "Download from NLM failed (%s). Try again later; finished files are kept, so it "
                               "resumes." % exc)
            return
        self.done_cb(self.dir, None)


def remove_cache(s):
    import shutil
    shutil.rmtree(cache_dir(s), ignore_errors=True)
