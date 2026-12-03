"""BlueLink cadaver photos → the Janki 3D anatomy cards, locally.

The user picks their own BlueLink Atlas .apkg (an Image Occlusion deck). For each occlusion card the hidden
label is cropped from the photo and read with macOS's on-device text recognition (the slide importer's OCR
helper), matched to a 3D card's Structure, and the photo is copied into the user's own media folder. The
3D note's hidden "Cadaver" field gets <img src data-b data-all> tags: the label box to quiz on and every
label box on that photo (all covered on the front). Nothing is uploaded; the public deck never contains
BlueLink material. Photos © B. Kathleen Alsup & Glenn M. Fox (BlueLink, University of Michigan).
"""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import zipfile

from aqt import mw
from aqt.qt import QFileDialog, QImage, QRect, Qt
from aqt.utils import showInfo, tooltip

from ..util.config import log

PER_STRUCTURE = 6          # photos kept per structure
_AB = {'m': 'muscle', 'mm': 'muscles', 'n': 'nerve', 'nn': 'nerves', 'a': 'artery', 'aa': 'arteries', 'v': 'vein',
       'vv': 'veins', 'br': 'branch', 'brs': 'branches', 'lig': 'ligament', 'ligs': 'ligaments', 'lat': 'lateral',
       'med': 'medial', 'ant': 'anterior', 'post': 'posterior', 'sup': 'superior', 'inf': 'inferior', 'proc': 'process',
       'r': '', 'l': '', 'mn': 'muscle'}
_DROP = re.compile(r',\s*(reflected|cut|removed|retracted|cut end|stump|reflected (up|down|back|medially|laterally)|'
                   r'long head|short head|lateral head|medial head|tendon|belly)\b.*', re.I)


def _norm(s):
    s = s.lower().replace('&', 'and').replace('’', "'")
    s = _DROP.sub('', s)
    s = re.sub(r'\([^)]*\)', '', s)
    w = [_AB.get(t.strip('.'), t.strip('.')) for t in re.split(r'[\s,/]+', s) if t.strip('.')]
    return ' '.join(t for t in w if t and t not in ('muscle', 'the', 'of', 'tendon'))


def _structures():
    """norm(name) → Structure, from the 3D notes (both versions), plus a few spelled-out forms."""
    from . import anatomy3d as a3
    out = {}
    for model in (a3.MODEL_NAME, a3.LITE["MODEL_NAME"]):
        for nid in mw.col.find_notes('"note:%s"' % model):
            st = mw.col.get_note(nid)["Structure"]
            out.setdefault(_norm(st), st)
            base = re.sub(r'\s*\(.*?\)\s*', ' ', st).strip()      # "Hip bone (os coxae)" → also "hip bone"
            out.setdefault(_norm(base), st)
    for alias, st in (("cuneiform", "Cuneiforms"), ("medial cuneiform", "Cuneiforms"), ("middle cuneiform", "Cuneiforms"),
                      ("lateral cuneiform", "Cuneiforms")):
        if _norm(st) in out:
            out.setdefault(alias, out[_norm(st)])
    return out


def _rects(svg):
    """(W, H, [(x, y, w, h, is_question)]) from an Image Occlusion mask svg."""
    m = re.search(r'width="([\d.]+)"\s+height="([\d.]+)"', svg)
    if not m:
        return None
    W, H = float(m.group(1)), float(m.group(2))
    out = []
    for r in re.findall(r'<rect[^>]*>', svg):
        g = lambda k: float((re.search(k + r'="([-\d.]+)"', r) or [0, 0])[1])
        out.append((g('x'), g('y'), g('width'), g('height'), 'qshape' in r))
    return W, H, out


def _read_apkg(path, tmp):
    with zipfile.ZipFile(path) as z:
        z.extractall(tmp)
    db = next((os.path.join(tmp, n) for n in ("collection.anki21", "collection.anki2") if os.path.exists(os.path.join(tmp, n))), None)
    mp = os.path.join(tmp, "media")
    if not db or not os.path.exists(mp):
        raise RuntimeError("This file isn't an older-format Anki package Janki can read. Export the BlueLink deck from Anki "
                           "with 'Support older Anki versions' ticked, then try again.")
    try:
        media = json.load(open(mp))
    except Exception:
        raise RuntimeError("This package's media list is in the new format. Export the BlueLink deck from Anki with "
                           "'Support older Anki versions' ticked, then try again.")
    inv = {v: os.path.join(tmp, k) for k, v in media.items()}
    c = sqlite3.connect(db)
    models = json.loads(c.execute("select models from col").fetchone()[0])
    notes = []
    for mid, flds in c.execute("select mid, flds from notes"):
        mm = models.get(str(mid))
        if not mm:
            continue
        names = [f["name"] for f in mm["flds"]]
        fs = flds.split("\x1f")
        get = lambda n: fs[names.index(n)] if n in names else ""
        img = re.search(r'src="([^"]+)"', get("Image"))
        q = re.search(r'src="([^"]+)"', get("Question Mask"))
        o = re.search(r'src="([^"]+)"', get("Original Mask"))
        if img and q and img.group(1) in inv and q.group(1) in inv:
            notes.append((inv[img.group(1)], inv[q.group(1)], inv.get(o.group(1)) if o else None))
    c.close()
    return notes


def _work(path, S, mdir):
    """Background: unpack, crop the quizzed label of every card, OCR, match. → (matches, stats)."""
    from ..integrations import qbank
    qbank._boost_thread_qos()
    ocr = qbank._ocr_binary()
    tmp = tempfile.mkdtemp(prefix="jkbl_")
    try:
        notes = _read_apkg(path, tmp)
        crops, meta = [], []
        cache = {}
        for i, (imgp, qp, op) in enumerate(notes):
            r = _rects(open(qp, encoding="utf-8", errors="ignore").read())
            if not r:
                continue
            W, H, rects = r
            q = [x for x in rects if x[4]] or rects[:1]
            if not q:
                continue
            im = cache.get(imgp) or QImage(imgp)
            cache = {imgp: im}
            if im.isNull():
                continue
            sx, sy = im.width() / W, im.height() / H
            x, y, w, h, _ = q[0]
            cr = im.copy(QRect(int(x * sx), int(y * sy), max(4, int(w * sx)), max(4, int(h * sy))))
            cr = cr.scaled(cr.width() * 2, cr.height() * 2, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            cp = os.path.join(tmp, "crop_%05d.png" % i)
            cr.save(cp)
            allr = []
            if op:
                ro = _rects(open(op, encoding="utf-8", errors="ignore").read())
                if ro:
                    allr = [(a[0] / ro[0], a[1] / ro[1], a[2] / ro[0], a[3] / ro[1]) for a in ro[2]]
            crops.append(cp)
            meta.append((imgp, (x / W, y / H, w / W, h / H), allr))
        texts = {}
        import subprocess
        for k in range(0, len(crops), 200):
            r = subprocess.run([ocr] + crops[k:k + 200], capture_output=True, text=True)
            for line in r.stdout.splitlines():
                try:
                    o = json.loads(line)
                    texts[o["path"]] = " ".join(o.get("lines") or [])
                except Exception:
                    pass
        keys = list(S)
        import difflib
        found = {}
        for cp, (imgp, box, allr) in zip(crops, meta):
            t = texts.get(cp, "").strip()
            if not t:
                continue
            n = _norm(t)
            st = S.get(n)
            if not st:
                g = difflib.get_close_matches(n, keys, 1, 0.9)
                st = S[g[0]] if g else None
            if not st:
                continue
            lst = found.setdefault(st, [])
            if len(lst) < PER_STRUCTURE and all(x[0] != imgp for x in lst):
                lst.append((imgp, box, allr))
        # copy the matched photos into the media folder (named by content hash: re-imports don't duplicate)
        out = {}
        for st, lst in found.items():
            tags = []
            for imgp, box, allr in lst:
                data = open(imgp, "rb").read()
                ext = os.path.splitext(imgp)[1].lower() or ".png"
                if ext not in (".png", ".jpg", ".jpeg"):
                    ext = ".png"
                fn = "jkbl_%s%s" % (hashlib.sha1(data).hexdigest()[:16], ext)
                dst = os.path.join(mdir, fn)
                if not os.path.exists(dst):
                    with open(dst, "wb") as f:
                        f.write(data)
                tags.append('<img src="%s" data-b="%s" data-all="%s">' % (
                    fn, ",".join("%.4f" % v for v in box), ";".join(",".join("%.4f" % v for v in a) for a in allr)))
            out[st] = "".join(tags)
        return out, {"cards": len(notes), "read": len(texts), "structures": len(out)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _apply(out):
    from . import anatomy3d as a3
    n = 0
    for model in (a3.MODEL_NAME, a3.LITE["MODEL_NAME"]):
        if not mw.col.models.by_name(model):
            continue
        for nid in mw.col.find_notes('"note:%s"' % model):
            note = mw.col.get_note(nid)
            if "Cadaver" not in note:
                continue
            v = out.get(note["Structure"], "")
            if note["Cadaver"] != v:
                note["Cadaver"] = v
                mw.col.update_note(note)
                n += 1
    return n


def choose_apkg(parent=None):
    path, _ = QFileDialog.getOpenFileName(parent or mw, "Choose your BlueLink Atlas deck (.apkg)",
                                          os.path.expanduser("~/Downloads"), "Anki deck package (*.apkg)")
    return path or None


def import_bluelink(path=None):
    from . import anatomy3d as a3
    if mw.col is None:
        return
    path = path or choose_apkg()
    if not path:
        return
    try:
        a3._ensure_model()          # adds the Cadaver field / template if missing
    except Exception as exc:
        log("bluelink: ensure model: %s" % exc)
    tooltip("Reading the BlueLink photos… (on this Mac, a minute or two)", period=6000)

    def done(fut):
        try:
            out, st = fut.result()
        except Exception as exc:
            showInfo("BlueLink import didn't work:\n\n%s" % exc)
            return
        n = _apply(out)
        try:
            a3.build_cadaver_deck()      # the photo cards as their own (syncing) filtered deck
        except Exception as exc:
            log("bluelink: cadaver deck: %s" % exc)
        showInfo("BlueLink: read %d of %d labels, matched %d structures, updated %d cards.\n\n"
                 "Open a 3D anatomy card → Imaging → Cadaver. Photos stay on your devices only "
                 "(they sync through your own AnkiWeb account like any of your media)." % (st["read"], st["cards"], st["structures"], n))
    S, mdir = _structures(), mw.col.media.dir()   # (collection reads on the main thread)
    mw.taskman.run_in_background(lambda: _work(path, S, mdir), done)
