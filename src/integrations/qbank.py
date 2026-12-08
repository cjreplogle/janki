"""Question banks (.qb) — import bundled banks and retrieve practice questions
related to the card being reviewed.

Runtime is 100% local: no network, no AI. Banks are authored offline (tagged)
and shared internally as a `.qb` file (a renamed zip). A `.qb` contains:

    manifest.json          # id, name, family (aj|ak|huc), match, count
    questions.json | .jsonl # array OR one-object-per-line (auto-detected)
    media/                  # optional images (reserved; not rendered in v1)

Imported banks are extracted into  <addon>/user_files/qbanks/<id>/  (user_files
survives add-on updates) and tracked in registry.json. Matching reuses the
lecture engine's concept-leaf normalisation so questions line up with the same
#AK/AJ/Hutch tags the cards already carry; an untagged bank falls back to plain
text-token overlap against the card's content.
"""

import os
import re
import math
import json
import shutil
import difflib
import zipfile
import collections

from aqt import mw

from ..util.config import log

# In-memory cache of parsed bank questions, keyed by dir → (mtime, [questions]).
_Q_CACHE = {}


# ---------------------------------------------------------------------------
# Paths / registry
# ---------------------------------------------------------------------------
def _qbanks_dir():
    root = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))  # → addon root
    d = os.path.join(root, "user_files", "qbanks")
    os.makedirs(d, exist_ok=True)
    return d


def _registry_path():
    return os.path.join(_qbanks_dir(), "registry.json")


def _load_registry():
    try:
        with open(_registry_path(), encoding="utf-8") as f:
            reg = json.load(f)
        reg.setdefault("banks", {})
        return reg
    except Exception:
        return {"banks": {}}


def _save_registry(reg):
    try:
        with open(_registry_path(), "w", encoding="utf-8") as f:
            json.dump(reg, f, indent=2)
    except Exception as e:
        log("qbank registry save: %s" % e)


def _safe(s):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(s)) or "bank"


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------
def import_qb(path, build_deck=False, enrich=True, sync_deck=True):
    """Validate + extract a .qb into user_files/qbanks/<id>/ and register it.
    Re-importing the same id replaces it (an update). Returns the manifest.
    build_deck: also load it into Anki as Practice::<bank> even when no Practice
    deck exists yet (used by .jank / Finder imports, which should just work)."""
    with zipfile.ZipFile(path) as z:
        try:
            man = json.loads(z.read("manifest.json"))
        except KeyError:
            raise ValueError("Not a .qb package (no manifest.json).")
        bid = man.get("id")
        if not bid or "qb_format" not in man:
            raise ValueError("Invalid .qb: manifest needs 'id' and 'qb_format'.")
        dir_name = _safe(bid)
        dest = os.path.join(_qbanks_dir(), dir_name)
        if os.path.isdir(dest):
            shutil.rmtree(dest, ignore_errors=True)
        z.extractall(dest)

    reg = _load_registry()
    reg["banks"][bid] = {
        "name": man.get("name", bid),
        "family": (man.get("family") or "").lower(),
        "match": (man.get("match") or "tags").lower(),
        "version": man.get("version", ""),
        "dir": dir_name,
        "count": man.get("count", 0),
        "enabled": True,
    }
    _save_registry(reg)
    _Q_CACHE.pop(dir_name, None)
    # Deterministic (no-AI) enrichment so the bank matches review cards without
    # anyone pasting questions into an AI: lecture tags from headers + concept
    # mining from answer/explanation text.
    if enrich:
        try:
            assign_deck_tags_from_headers()
            mine_concepts_from_banks()
            assign_content_tags()
            _Q_CACHE.pop(dir_name, None)
        except Exception as e:
            log("qbank import enrich: %s" % e)
    # Keep the Practice deck in sync: if one already exists, fold this (new or
    # re-imported) bank into it right away.
    if sync_deck and (build_deck or _practice_deck_exists()):
        try:
            convert_bank_to_deck(bid)
            mw.reset()
        except Exception as e:
            log("auto-sync practice deck on import: %s" % e)
            if build_deck:   # a Finder / .jank open: say so instead of "Imported" with no deck
                raise RuntimeError("The bank was saved, but building its Practice deck failed: %s" % e)
    return man


def _practice_deck_exists():
    try:
        return mw.col.decks.by_name("Practice") is not None
    except Exception:
        return False


def _remove_bank_deck(name):
    """Delete a bank's Practice::<name> deck plus its lecture subdecks and cards."""
    try:
        target = "Practice::" + (name or "").replace("::", "-")
        dids = [d.id for d in mw.col.decks.all_names_and_ids()
                if d.name == target or d.name.startswith(target + "::")]
        if dids:
            mw.col.decks.remove(dids)
    except Exception as e:
        log("remove bank deck: %s" % e)


def remove_bank(bid):
    reg = _load_registry()
    meta = reg["banks"].pop(bid, None)
    if meta:
        shutil.rmtree(os.path.join(_qbanks_dir(), meta["dir"]), ignore_errors=True)
        _Q_CACHE.pop(meta["dir"], None)
        _save_registry(reg)
        # Also drop its cards from the Practice deck so the queue stays in sync.
        try:
            _remove_bank_deck(meta.get("name") or bid)
            mw.reset()
        except Exception as e:
            log("remove bank deck sync: %s" % e)


# ---------------------------------------------------------------------------
# Deleting a bank's cards in Anki (the Practice tab / deck list / Browser) removes
# the bank too, so the two never drift apart (Settings → Remove already deletes the
# deck). Keyed on the cards themselves (QID = <bid>_<n>), NOT the deck name, so
# renaming/moving a Practice deck never counts as a delete. A removed bank goes to
# a trash folder first: if Undo brings its cards back, the bank is restored; the
# trash is emptied on the next profile load.
# ---------------------------------------------------------------------------
_banks_seen = None          # bids that had Practice cards at the last check


def _trash_dir():
    return os.path.join(_qbanks_dir(), ".trash")


_later_pending = set()


def _reconcile_later_cb(*_a):
    reconcile_names()


def _later(fn, ms=1200):
    """Run fn(None, None) once, ms from now (repeat calls in that time merge)."""
    if fn in _later_pending:
        return
    _later_pending.add(fn)

    def go():
        _later_pending.discard(fn)
        try:
            fn(None, None)
        except TypeError:
            fn()
        except Exception as e:
            log("qbank later: %s" % e)
    from aqt.qt import QTimer
    QTimer.singleShot(ms, go)


def _banks_with_cards():
    """Set of bank ids that currently have at least one Janki Practice note."""
    m = mw.col.models.by_name(_MODEL_NAME)
    if not m:
        return set()
    names = [f["name"] for f in m["flds"]]
    if "QID" not in names:
        return set()
    qi = names.index("QID")
    out = set()
    for flds in mw.col.db.list("select flds from notes where mid=?", m["id"]):
        parts = flds.split("\x1f")
        if qi < len(parts) and "_" in parts[qi]:
            out.add(parts[qi].rsplit("_", 1)[0])
    return out


def _bank_key_map():
    """_safe(bid) → bid for installed banks (QIDs carry the _safe()'d id)."""
    return {_safe(b): b for b in _load_registry()["banks"]}


def _trash_bank(bid):
    reg = _load_registry()
    meta = reg["banks"].pop(bid, None)
    if not meta:
        return
    t = _trash_dir()
    os.makedirs(t, exist_ok=True)
    src = os.path.join(_qbanks_dir(), meta["dir"])
    dst = os.path.join(t, meta["dir"])
    shutil.rmtree(dst, ignore_errors=True)
    try:
        if os.path.isdir(src):
            shutil.move(src, dst)
        with open(dst + ".meta.json", "w", encoding="utf-8") as f:
            json.dump({"bid": bid, "meta": meta}, f)
    except Exception as e:
        log("qbank trash: %s" % e)
    _Q_CACHE.pop(meta["dir"], None)
    _save_registry(reg)
    log("qbank: bank %s removed (its Practice cards were deleted)" % bid)


def _restore_bank(key):
    """Bring a trashed bank back (its cards reappeared — e.g. Undo)."""
    t = _trash_dir()
    if not os.path.isdir(t):
        return
    for fn in os.listdir(t):
        if not fn.endswith(".meta.json"):
            continue
        try:
            with open(os.path.join(t, fn), encoding="utf-8") as f:
                rec = json.load(f)
        except Exception:
            continue
        bid, meta = rec.get("bid"), rec.get("meta") or {}
        if _safe(bid) != key or not meta.get("dir"):
            continue
        reg = _load_registry()
        src = os.path.join(t, meta["dir"])
        if bid not in reg["banks"] and os.path.isdir(src):
            dst = os.path.join(_qbanks_dir(), meta["dir"])
            if not os.path.exists(dst):
                shutil.move(src, dst)
                reg["banks"][bid] = meta
                _save_registry(reg)
                log("qbank: bank %s restored (its cards came back)" % bid)
        try:
            os.remove(os.path.join(t, fn))
        except OSError:
            pass
        shutil.rmtree(src, ignore_errors=True)


_deferred = []


def _defer_from_review(fn) -> bool:
    """While reviewing, queue `fn` to run once the reviewer is left (coalesced)."""
    try:
        from aqt import mw, gui_hooks
        if getattr(mw, "state", None) != "review":
            return False
        if fn not in _deferred:
            _deferred.append(fn)
        if not getattr(mw, "_janki_review_defer_hooked", False):
            def _flush(new, old):
                if new != "review" and _deferred:
                    fns = list(_deferred); _deferred.clear()
                    for f in fns:
                        try:
                            f()
                        except Exception as e:
                            log("deferred %s: %s" % (getattr(f, "__name__", f), e))
            gui_hooks.state_did_change.append(_flush)
            mw._janki_review_defer_hooked = True
        return True
    except Exception:
        return False


def sync_banks_with_cards(changes=None, handler=None):
    """operation_did_execute hook: drop banks whose cards were all deleted, and
    restore trashed banks whose cards came back. Only banks that HAD cards count
    — an installed bank not yet loaded into Anki is never touched."""
    global _banks_seen
    if changes is not None and not (getattr(changes, "deck", False)
                                    or getattr(changes, "note", False)):
        return
    # Deck-only change (opening / closing subdecks writes each deck's collapsed flag):
    # check a moment later, once, not on the click — the scan held up the deck list
    if changes is not None and not getattr(changes, "note", False):
        _later(sync_banks_with_cards)
        return
    # Answering a card fires this too (deck counts change) and the full card scan
    # stalled the next card ~40ms+. Banks can't vanish mid-review, so catch up once
    # you leave the reviewer instead.
    if changes is not None and _defer_from_review(sync_banks_with_cards):
        return
    try:
        now = _banks_with_cards()
    except Exception as e:
        log("qbank sync check: %s" % e)
        return
    prev, _banks_seen = _banks_seen, now
    if prev is None:
        return
    keys = _bank_key_map()
    for key in prev - now:
        if key in keys:
            _trash_bank(keys[key])
    for key in now - prev:
        if key not in keys:
            _restore_bank(key)


_TRASH_KEEP_DAYS = 7


def _prune_trash():
    """Forget trashed banks older than _TRASH_KEEP_DAYS. (Emptying the whole trash on
    every launch made a deleted bank unrecoverable after a restart.)"""
    import time
    t = _trash_dir()
    if not os.path.isdir(t):
        return
    cutoff = time.time() - _TRASH_KEEP_DAYS * 86400
    for fn in os.listdir(t):
        if not fn.endswith(".meta.json"):
            continue
        meta_p = os.path.join(t, fn)
        try:
            if os.path.getmtime(meta_p) < cutoff:
                shutil.rmtree(os.path.join(t, fn[:-len(".meta.json")]), ignore_errors=True)
                os.remove(meta_p)
        except OSError:
            pass


def install_bank_sync():
    """Hook bank↔card sync (idempotent) and prune old entries from the trash."""
    global _banks_seen
    from aqt import gui_hooks
    _prune_trash()
    _banks_seen = None
    sync_banks_with_cards()                      # baseline snapshot
    if sync_banks_with_cards not in gui_hooks.operation_did_execute._hooks:
        gui_hooks.operation_did_execute.append(sync_banks_with_cards)


def reorder_banks(ordered_bids):
    """Persist a new registry/display order for installed banks. Any bank not named
    in `ordered_bids` keeps its old relative position at the end."""
    reg = _load_registry()
    banks = reg.get("banks", {})
    new = {}
    for bid in ordered_bids:
        if bid in banks and bid not in new:
            new[bid] = banks[bid]
    for bid, meta in banks.items():
        if bid not in new:
            new[bid] = meta
    reg["banks"] = new
    _save_registry(reg)


def rename_bank(bid, new_name):
    """Rename an installed bank (registry) and, if its Practice deck is built, rename
    that deck subtree to match."""
    new_name = (new_name or "").strip()
    if not new_name:
        raise ValueError("Name cannot be empty.")
    reg = _load_registry()
    meta = reg["banks"].get(bid)
    if not meta:
        raise ValueError("Bank not found.")
    old_name = meta.get("name") or bid
    if new_name == old_name:
        return
    meta["name"] = new_name
    _save_registry(reg)
    try:
        old_base = "Practice::" + old_name.replace("::", "-")
        new_base = "Practice::" + new_name.replace("::", "-")
        deck = mw.col.decks.by_name(old_base)
        if deck:
            mw.col.decks.rename(deck, new_base)   # renames its subdecks too
            mw.reset()
    except Exception as e:
        log("rename bank deck: %s" % e)


def merge_banks(bids, new_name):
    """Merge several installed banks into ONE new bank, keeping each original bank as
    a subbank: every question's `lecture` is prefixed with its source bank's name
    ("<origbank>::<origlecture>"), so the built Practice deck nests as
    Practice::<merged>::<origbank>[::<origlecture>]. Media are copied (de-collided).
    The source banks are removed afterward. Returns the new bank id."""
    import time
    new_name = (new_name or "").strip()
    if not new_name:
        raise ValueError("Name cannot be empty.")
    bids = [b for b in (bids or []) if b]
    if len(bids) < 2:
        raise ValueError("Select at least two banks to merge.")
    reg = _load_registry()
    banks = reg.get("banks", {})
    for b in bids:
        if b not in banks:
            raise ValueError("Bank not found: %s" % b)

    new_bid = _safe("merged_%d" % int(time.time()))
    while new_bid in banks or os.path.exists(os.path.join(_qbanks_dir(), _safe(new_bid))):
        new_bid += "_x"
    new_dir = _safe(new_bid)
    dest = os.path.join(_qbanks_dir(), new_dir)
    dest_media = os.path.join(dest, "media")
    os.makedirs(dest_media, exist_ok=True)

    merged_qs = []
    families = set()
    for b in bids:
        meta = banks[b]
        bname = meta.get("name") or b
        bdir = meta.get("dir", "")
        if meta.get("family"):
            families.add(meta.get("family"))
        src_media = os.path.join(_qbanks_dir(), bdir, "media")
        for q in _bank_questions(bdir):
            if not isinstance(q, dict):
                continue
            q = dict(q)
            origlec = (q.get("lecture") or "").strip()
            q["lecture"] = bname + ("::" + origlec if origlec else "")
            media = q.get("media") or []
            if media:
                new_media = []
                for name in media:
                    sp = os.path.join(src_media, name)
                    arc = name
                    dp = os.path.join(dest_media, arc)
                    if os.path.exists(dp):           # collision → prefix with bank id
                        arc = "%s_%s" % (_safe(b), name)
                        dp = os.path.join(dest_media, arc)
                    if os.path.isfile(sp):
                        try:
                            shutil.copyfile(sp, dp)
                        except Exception:
                            pass
                    new_media.append(arc)
                q["media"] = new_media
            sl = q.get("slide")
            if sl:
                sp = os.path.join(src_media, sl); arc = sl
                dp = os.path.join(dest_media, arc)
                if os.path.exists(dp):
                    arc = "%s_%s" % (_safe(b), sl); dp = os.path.join(dest_media, arc)
                if os.path.isfile(sp):
                    try:
                        shutil.copyfile(sp, dp)
                    except Exception:
                        pass
                q["slide"] = arc
            merged_qs.append(q)

    with open(os.path.join(dest, "questions.jsonl"), "w", encoding="utf-8") as f:
        f.write("\n".join(json.dumps(q, ensure_ascii=False) for q in merged_qs))
    family = sorted(families)[0] if len(families) == 1 else ""
    man = {"qb_format": 1, "id": new_bid, "name": new_name, "family": family,
           "match": "tags", "version": "", "count": len(merged_qs)}
    with open(os.path.join(dest, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(man, f, ensure_ascii=False, indent=2)

    reg = _load_registry()
    reg["banks"][new_bid] = {
        "name": new_name, "family": family, "match": "tags", "version": "",
        "dir": new_dir, "count": len(merged_qs), "enabled": True,
    }
    _save_registry(reg)
    _Q_CACHE.pop(new_dir, None)

    for b in bids:                       # sources are now folded into the merged bank
        remove_bank(b)

    if _practice_deck_exists():
        try:
            convert_bank_to_deck(new_bid)
            mw.reset()
        except Exception as e:
            log("merge convert: %s" % e)
    return new_bid


def nest_bank(src_bid, dest_bid):
    """Fold one bank INTO another (drag src onto dest): src's questions are appended
    to dest with their `lecture` prefixed by src's name, so src becomes a subbank
    (Practice::<dest>::<src>[::<lecture>]). dest keeps its own identity and its
    existing cards/scheduling; src is removed. Returns dest_bid."""
    if not src_bid or not dest_bid or src_bid == dest_bid:
        return dest_bid
    reg = _load_registry()
    banks = reg.get("banks", {})
    src = banks.get(src_bid)
    dest = banks.get(dest_bid)
    if not src or not dest:
        raise ValueError("Bank not found.")
    src_name = src.get("name") or src_bid
    src_dir = src.get("dir", "")
    dest_dir = dest.get("dir", "")
    src_media = os.path.join(_qbanks_dir(), src_dir, "media")
    dest_media = os.path.join(_qbanks_dir(), dest_dir, "media")
    os.makedirs(dest_media, exist_ok=True)

    dest_qs = [q for q in _bank_questions(dest_dir) if isinstance(q, dict)]
    for q in _bank_questions(src_dir):
        if not isinstance(q, dict):
            continue
        q = dict(q)
        origlec = (q.get("lecture") or "").strip()
        q["lecture"] = src_name + ("::" + origlec if origlec else "")
        media = q.get("media") or []
        if media:
            new_media = []
            for name in media:
                sp = os.path.join(src_media, name)
                arc = name
                dp = os.path.join(dest_media, arc)
                if os.path.exists(dp):               # collision → prefix with src id
                    arc = "%s_%s" % (_safe(src_bid), name)
                    dp = os.path.join(dest_media, arc)
                if os.path.isfile(sp):
                    try:
                        shutil.copyfile(sp, dp)
                    except Exception:
                        pass
                new_media.append(arc)
            q["media"] = new_media
        sl = q.get("slide")
        if sl:
            sp = os.path.join(src_media, sl); arc = sl
            dp = os.path.join(dest_media, arc)
            if os.path.exists(dp):
                arc = "%s_%s" % (_safe(src_bid), sl); dp = os.path.join(dest_media, arc)
            if os.path.isfile(sp):
                try:
                    shutil.copyfile(sp, dp)
                except Exception:
                    pass
            q["slide"] = arc
        dest_qs.append(q)

    _rewrite_bank(dest_dir, dest_qs)                  # writes questions.jsonl
    count = sum(1 for q in dest_qs if q.get("stem") or q.get("incomplete"))
    reg = _load_registry()
    if dest_bid in reg["banks"]:
        reg["banks"][dest_bid]["count"] = count
        _save_registry(reg)
    try:                                              # keep dest manifest count current
        mp = os.path.join(_qbanks_dir(), dest_dir, "manifest.json")
        if os.path.isfile(mp):
            with open(mp, encoding="utf-8") as f:
                man = json.load(f)
            man["count"] = count
            with open(mp, "w", encoding="utf-8") as f:
                json.dump(man, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log("nest manifest: %s" % e)

    remove_bank(src_bid)                              # src folded into dest now
    if _practice_deck_exists():
        try:
            convert_bank_to_deck(dest_bid)
            mw.reset()
        except Exception as e:
            log("nest convert: %s" % e)
    return dest_bid


def reconcile_names():
    """Keep registry bank names in sync with their Practice decks, so renaming a
    bank's deck in Anki's main window is reflected in the settings manager. Each bank
    records its built deck id (`did`); if that deck's name changed, adopt the new
    leaf name. Also back-fills `did` for banks built before this existed. Returns True
    if anything changed."""
    try:
        reg = _load_registry()
    except Exception:
        return False
    changed = False
    for bid, meta in reg.get("banks", {}).items():
        did = meta.get("did")
        if not did:                       # back-fill from the current name
            try:
                base = "Practice::" + (meta.get("name") or bid).replace("::", "-")
                deck = mw.col.decks.by_name(base)
            except Exception:
                deck = None
            if deck:
                meta["did"] = int(deck["id"])
                changed = True
            continue
        try:
            deck = mw.col.decks.get(int(did), default=False)
        except Exception:
            deck = None
        if not deck:
            continue
        name = deck.get("name", "")
        if not name.startswith("Practice::"):
            continue                      # moved out of Practice:: — leave the name be
        leaf = name.split("::", 1)[1]
        # Compare against the current name's deck-leaf form ("::" → "-" on build).
        if leaf and leaf != (meta.get("name") or "").replace("::", "-"):
            meta["name"] = leaf
            changed = True
    if changed:
        _save_registry(reg)
    return changed


def export_bank(bid, out_path):
    """Write an installed bank back out as a shareable .qb (a zip of its
    manifest.json + questions + media). Returns the output path."""
    meta = list_banks().get(bid)
    if not meta:
        raise ValueError("Bank not found.")
    bdir = os.path.join(_qbanks_dir(), meta.get("dir", ""))
    if not os.path.isdir(bdir):
        raise ValueError("Bank files are missing on disk.")
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        for root, _dirs, files in os.walk(bdir):
            for fn in files:
                fp = os.path.join(root, fn)
                z.write(fp, os.path.relpath(fp, bdir))
    return out_path


def list_banks():
    return _load_registry().get("banks", {})


def bank_subtree(bid):
    """The nested subbank/lecture structure of a bank, from its questions' `lecture`
    paths (split on "::"). Returns a list of nodes, each
    {"name": str, "count": int, "children": [...]}. Lecture-less questions aren't
    nested. Used to expand a bank in the settings manager."""
    meta = list_banks().get(bid)
    if not meta:
        return []
    root = {}

    def _node(container, name):
        n = container.get(name)
        if n is None:
            n = {"name": name, "count": 0, "children": {}}
            container[name] = n
        return n

    for q in _bank_questions(meta.get("dir", "")):
        if not isinstance(q, dict) or not (q.get("stem") or q.get("incomplete")):
            continue
        segs = [s.strip() for s in (q.get("lecture") or "").split("::") if s.strip()]
        cont = root
        for seg in segs:
            n = _node(cont, seg)
            n["count"] += 1
            cont = n["children"]

    def _to_list(container):
        return [{"name": n["name"], "count": n["count"],
                 "children": _to_list(n["children"])} for n in container.values()]

    return _to_list(root)


def questions_for_bank(bid):
    """All normalized questions in one installed bank (for previewing)."""
    meta = list_banks().get(bid)
    if not meta:
        return []
    return [_normalize_q(q) for q in _bank_questions(meta.get("dir", ""))
            if isinstance(q, dict) and q.get("stem")]


def _rewrite_bank(dir_name, qs):
    _QTOK.clear()
    p = os.path.join(_qbanks_dir(), dir_name, "questions.jsonl")
    with open(p, "w", encoding="utf-8") as f:
        f.write("\n".join(json.dumps(q, ensure_ascii=False) for q in qs))
    _Q_CACHE.pop(dir_name, None)


# Folder-style AnKing leaves that name no concept; as a bare tag they'd link a question to
# every card filed under any "…::Extra".
_GENERIC_LEAVES = {"extra", "extras", "misc", "miscellaneous", "other", "others",
                   "general", "notes", "review"}


def _clean_leaf(s):
    """Strip search syntax off a tag/leaf: quotes, and brackets only when unbalanced
    (so 'Treatment_Resistant_(Clozapine)' survives but 'Extra")' → 'Extra')."""
    s = str(s or "").strip().strip("\"'").strip()
    while s.startswith("(") and s.count("(") > s.count(")"):
        s = s[1:].strip().strip("\"'").strip()
    while s.endswith(")") and s.count(")") > s.count("("):
        s = s[:-1].strip().strip("\"'").strip()
    return s


def _leaves_from_searches(searches):
    """Recover the concept-leaf tokens (last ::-segment) from a lecture's Anki
    search fragments (e.g. 'tag:B&B::…::DNA_Structure OR tag:*DNA_Structure*', or
    the AnKing form '("tag:#AK…::DNA_Structure" OR "tag:#AK…::Extra")')."""
    out = set()
    for frag in searches or []:
        for part in str(frag).split(" OR "):
            part = _clean_leaf(part)
            if ":" in part:                       # drop tag:/deck: prefix
                part = part.split(":", 1)[1]
            leaf = _clean_leaf(part.strip().strip("*").split("::")[-1]).strip("*")
            if leaf and " " not in leaf and leaf.lower() not in _GENERIC_LEAVES:
                out.add(leaf)
    return out


def clean_stored_tags():
    """One-off repair for banks tagged before _leaves_from_searches handled quoted
    searches: clean every stored tag and drop bare generic leaves. Rewrites only banks
    that change, then refreshes those banks' Practice notes (their tags come from the
    bank) and forgets the broken tag names. Returns the bank ids repaired."""
    # once a scan finds nothing to fix, skip the (startup-time) rescan for a week
    import time as _t
    flag = os.path.join(os.path.dirname(_registry_path()), ".tags_clean")
    try:
        if _t.time() - os.path.getmtime(flag) < 7 * 86400:
            return []
    except Exception:
        pass
    fixed, junk = [], set()
    for bid, meta in list_banks().items():
        dir_name = meta.get("dir", "")
        qs = _bank_questions(dir_name)
        changed = False
        for q in qs:
            if not isinstance(q, dict):
                continue
            for fld in ("tags", "mined_tags"):
                cur = q.get(fld)
                if not cur:
                    continue
                new = []
                for t in cur:
                    c = _clean_leaf(t)
                    if not c or ("::" not in c and c.lower() in _GENERIC_LEAVES):
                        c = ""
                    if c != t:
                        junk.add(str(t))
                    if c and c not in new:
                        new.append(c)
                if new != list(cur):
                    q[fld] = sorted(new)
                    changed = True
        if changed:
            _rewrite_bank(dir_name, qs)
            fixed.append(bid)
    if fixed and _practice_deck_exists():
        for bid in fixed:
            try:
                convert_bank_to_deck(bid)          # re-stamps the notes' tags from the bank
            except Exception as e:
                log("tag repair convert %s: %s" % (bid, e))
        try:
            gone = [t for t in junk if not mw.col.find_notes(
                "tag:" + t.replace('"', '\\"').replace("(", "\\(").replace(")", "\\)"))]
            if gone:
                mw.col.tags.remove(" ".join(gone))   # drop the now-unused broken names
        except Exception as e:
            log("tag repair cleanup: %s" % e)
    if fixed:
        log("qbank: repaired tags in %s" % ", ".join(fixed))
    if not fixed:
        try:
            open(flag, "w").close()               # clean: don't rescan for a week
        except Exception:
            pass
    return fixed


_MAX_Q_TAGS = 60      # more tags than this on one question = noise, not a topic


def retag_from_lecture_map():
    """Stamp concept tags onto every imported question by resolving its stored
    `lecture` against the Lectures feature's lecture→tag map (fuzzy). Local, no
    model. Returns (questions_tagged, questions_total)."""
    lec = _lectures()
    if lec is None:
        return (0, 0)
    try:
        m, keys, _opts = lec._get_map(lec._enabled_families())
    except Exception as e:
        log("qbank retag: map load failed: %s" % e)
        return (0, 0)
    cutoff = float(lec._cfg().get("fuzzy_cutoff", 0.5))
    tagged = total = 0
    for bid, meta in list_banks().items():
        dir_name = meta.get("dir", "")
        qs = _bank_questions(dir_name)
        changed = False
        for q in qs:
            if not isinstance(q, dict) or not q.get("stem"):
                continue
            total += 1
            lecture = q.get("lecture")
            if not lecture:
                continue
            nk = lec._norm(lecture)
            ek = nk if nk in m else lec._fuzzy_match(lecture, nk, keys, m, cutoff)
            if not ek or ek not in m:
                continue
            leaves = _leaves_from_searches(m[ek].get("searches"))
            # A lecture whose map entry expands to a huge tag list (a broad wildcard /
            # whole-subject search) says nothing specific — stamping it made those
            # questions "match" nearly every card (19k tags on Gene Regulation). Skip
            # it, and ADD tags rather than replacing what the import/tag map gave.
            if leaves and len(leaves) <= _MAX_Q_TAGS:
                new = sorted(set(t for t in (q.get("tags") or []) if len(q.get("tags") or []) <= _MAX_Q_TAGS) | leaves)
                if new != (q.get("tags") or []):
                    q["tags"] = new
                    changed = True
                tagged += 1
        if changed:
            _rewrite_bank(dir_name, qs)
    return (tagged, total)


# ---------------------------------------------------------------------------
# Question loading (JSON or JSONL, auto-detected)
# ---------------------------------------------------------------------------
def load_questions_text(raw):
    raw = (raw or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)                       # whole file parses → JSON
        return data if isinstance(data, list) else list(data.values())
    except json.JSONDecodeError:                     # → JSONL (one per line)
        out = []
        for ln in raw.splitlines():
            ln = ln.strip()
            if ln:
                try:
                    out.append(json.loads(ln))
                except json.JSONDecodeError:
                    pass
        return out


def _bank_questions(dir_name):
    bd = os.path.join(_qbanks_dir(), dir_name)
    for fn in ("questions.jsonl", "questions.json"):
        p = os.path.join(bd, fn)
        if os.path.isfile(p):
            mtime = os.path.getmtime(p)
            cached = _Q_CACHE.get(dir_name)
            if cached and cached[0] == mtime:
                return cached[1]
            with open(p, encoding="utf-8") as f:
                qs = load_questions_text(f.read())
            _Q_CACHE[dir_name] = (mtime, qs)
            return qs
    return []


# ---------------------------------------------------------------------------
# Matching (reuses the lecture engine's leaf normalisation)
# ---------------------------------------------------------------------------
def _lectures():
    try:
        from . import lectures
        return lectures
    except Exception:
        return None


def _leaf_keys(tags):
    """Concept-leaf keys for a list of tags (last ::-segment, normalised)."""
    lec = _lectures()
    out = set()
    for t in tags or []:
        if not t:
            continue
        if str(t).startswith("deck:"):             # deck lecture: match the exact deck
            out.add(str(t).lower())
            continue
        seg = str(t).split("::")[-1]
        k = lec._leaf_key(seg) if lec is not None else seg.strip().lower()
        if k:
            out.add(k)
    return out


_STOP = set("the a an of to and or in on for with is are be this that as by from "
            "at it its was were which what when who whom into than then also may "
            "can will not but has have had does do".split())


def _stem(w):
    """Crude plural stemmer so 'cells'↔'cell', 'anemias'↔'anemia', 'bodies'↔'body'
    collapse to one token. Deliberately conservative (no Porter) — just the plural
    endings that otherwise split obvious medical synonyms."""
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith("sses"):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _tokens_list(text):
    """Ordered, stemmed word tokens. Uses the lecture engine's camelCase-aware
    tokeniser + synonym folding when available, so question text, card text and
    concept-leaf names all normalise the same way (order kept for phrase matching)."""
    # Rendered card HTML carries the note type's <style>/<script> (mobile theme JS, the
    # reword toggle) — code identifiers swamped the real words (a one-line card came out
    # as ~280 tokens), so card↔question text matching almost never fired. Drop them.
    text = re.sub(r"(?is)<(script|style|template)\b.*?</\1>", " ", text or "")
    text = re.sub(r"(?is)<!--.*?-->", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"&\w+;", " ", text)
    lec = _lectures()
    if lec is not None:
        raw = lec._match_tokens(text)
    else:
        raw = re.findall(r"[a-z0-9]+", text.lower())
    return [_stem(w) for w in raw if len(w) > 2 and w not in _STOP]


def _tokens(text):
    return set(_tokens_list(text))


# --- IDF weighting (rare medical terms outrank filler) ------------------------
# Document frequency of each token across the collection's notes, so a shared
# "schistocyte" counts for far more than a shared "patient". Read locally, never
# uploaded. Built ONCE per session (lazily, only when text-fallback matching
# actually needs it) and NOT keyed on col.mod — answering/suspending cards changes
# col.mod constantly, and re-scanning the whole collection on every practice
# trigger was the source of the long load. reset_caches() refreshes it per profile.
_IDF = {"df": None, "n": 0}


def reset_caches():
    """Drop the session-cached matching tables so a newly-opened profile rebuilds
    them lazily. Call on profile open — never mid-review (that would re-thrash)."""
    _IDF["df"] = None
    _IDF["n"] = 0
    _CONCEPT_IDX["idx"] = None
    _CONCEPT_IDX["mod"] = None
    _QTOK.clear()


_IDF_SAMPLE = 8000       # DF is a coarse weight; a sample keeps the build sub-second


def _idf_table():
    if _IDF["df"] is not None:
        return _IDF["df"], _IDF["n"]
    df = collections.Counter()
    n = 0
    try:
        for flds in mw.col.db.list(
                "select flds from notes limit ?", _IDF_SAMPLE):
            n += 1
            for t in _tokens(flds):
                df[t] += 1
    except Exception as e:
        log("qbank idf: %s" % e)
    _IDF["df"] = df
    _IDF["n"] = n
    return df, n


def _idf(tok):
    df, n = _idf_table()
    if not n:
        return 1.0
    return math.log((n + 1.0) / (df.get(tok, 0) + 1.0)) + 1.0


def _weighted_overlap(a, b):
    """IDF-weighted coverage of set `b` (the question) by set `a` (the card/window):
    Σidf(shared) / Σidf(b). 0..1; distinctive shared terms dominate."""
    if not a or not b:
        return 0.0
    denom = sum(_idf(t) for t in b)
    if denom <= 0:
        return 0.0
    return sum(_idf(t) for t in (a & b)) / denom


# --- Deterministic concept detection (the AI-free bridge) ---------------------
# A vignette rarely names its concept, but its ANSWER/EXPLANATION usually does
# ("This is hereditary spherocytosis…"). We mine the collection's own concept-leaf
# names (AnKing #Subjects vocabulary) out of that text — no AI, no upload. Only
# multi-word concepts are mined (single words like "Anemia" are too broad).
_CONCEPT_IDX = {"mod": None, "idx": None}


def _concept_phrase_index():
    """[(leaf_display, key_token_set, phrase)] for multi-word #Subjects concept
    leaves. `phrase` is the leaf's words in order for a contiguous match; the token
    set allows an order-independent all-words-present match. Cached by col mtime."""
    try:
        mod = mw.col.mod
    except Exception:
        mod = None
    if _CONCEPT_IDX["idx"] is not None and _CONCEPT_IDX["mod"] == mod:
        return _CONCEPT_IDX["idx"]
    seen, idx = set(), []
    for t in _concept_tags():
        leaf = t.split("::")[-1].lstrip("*")
        if leaf in seen:
            continue
        seen.add(leaf)
        wl = _tokens_list(leaf.replace("_", " "))
        if len(wl) < 2:                    # skip broad single-word concepts
            continue
        idx.append((leaf, set(wl), " ".join(wl)))
    _CONCEPT_IDX.update(mod=mod, idx=idx)
    return idx


def _concepts_in_text(text):
    """Concept-leaf display names whose name appears in `text` — either as a
    contiguous phrase or with all of its distinctive words present."""
    idx = _concept_phrase_index()
    if not idx or not text:
        return set()
    tl = _tokens_list(text)
    toks = set(tl)
    hay = " " + " ".join(tl) + " "
    hits = set()
    for leaf, words, phrase in idx:
        if (" " + phrase + " ") in hay or words <= toks:
            hits.add(leaf)
    return hits


def _normalize_q(q):
    ch = q.get("choices")
    return {
        "stem": q.get("stem", ""),
        "choices": list(ch) if ch else None,
        "answer": q.get("answer"),
        "explanation": q.get("explanation") or "",
        "tags": q.get("tags") or [],
        "lecture": q.get("lecture", ""),
        "source": q.get("source", "bank"),
        "media": q.get("media") or [],
        "slide": q.get("slide") or "",
        "ans_slide": q.get("ans_slide") or "",
        "slide_no": q.get("slide_no") or "",
        "figure_only": bool(q.get("figure_only")),
        "incomplete": q.get("incomplete") or "",
    }


_FUZZY_LEAF_MIN = 0.6


def _leaf_words(leaf):
    if (leaf or "").startswith("deck:"):
        return frozenset()     # decks match exactly only (paths share "sfom", "biweekly", …)
    return frozenset(w for w in re.split(r"[_\s]+", leaf or "") if w)


def _fuzzy_leaf_score(card_word_sets, qleaves):
    """Word-set (Jaccard) overlap between the card's leaf-key words and each
    question leaf's words — catches tag variants like 'DNA_Structure' vs
    'Structure_of_DNA'. Cheap set ops (no difflib) so it stays fast in the review
    hot path. Returns Σ of each question leaf's best match ≥ cutoff, else 0."""
    if not card_word_sets or not qleaves:
        return 0.0
    total = 0.0
    for ql in qleaves:
        qw = _leaf_words(ql)
        if not qw:
            continue
        best = 0.0
        for cw in card_word_sets:
            if not cw:
                continue
            j = len(qw & cw) / len(qw | cw)
            if j > best:
                best = j
        if best >= _FUZZY_LEAF_MIN:
            total += best
    return total


def _q_match_text(q):
    """The question text used for the fallback: stem + choices + answer + the
    explanation (the explanation/answer usually names the concept)."""
    parts = [q.get("stem") or ""]
    ch = q.get("choices") or []
    if ch:
        parts.extend(str(c) for c in ch)
    a = q.get("answer")
    if isinstance(a, str):
        parts.append(a)
    parts.append(q.get("explanation") or "")
    return " ".join(parts)


_QTOK = {}      # (bank dir, ordinal, stem length) → question token set (text relevance)


def _q_tokens(dir_name, ordinal, q):
    k = (dir_name, ordinal, len(q.get("stem") or ""))
    t = _QTOK.get(k)
    if t is None:
        t = _tokens(_q_match_text(q))
        _QTOK[k] = t
    return t


def _card_cover(tokens, qtok):
    """Share of the CARD's distinctive (IDF-weighted) words that the question contains.
    Too weak to decide IF a question matches (a card is one short fact, a question a
    vignette), but good for ORDERING questions that already match by tag/deck."""
    if not tokens or not qtok:
        return 0.0
    den = sum(_idf(t) for t in tokens)
    return (sum(_idf(t) for t in (tokens & qtok)) / den) if den > 0 else 0.0


def _rank_questions(leaves, tokens, use_text_fallback=True, exclude_qids=None,
                    leaf_weights=None, relaxed=False, exact_only=False):
    """Rank complete questions across ENABLED banks by relevance to concept-leaf
    `leaves` (tag match wins decisively), then fuzzy leaf match, then IDF-weighted
    text overlap of `tokens`. Returns question dicts best-first, each annotated with
    `_bid`/`_ordinal`/`_qid` so a caller can resolve it back to its Practice card
    (the qid mirrors convert_bank_to_deck's `bid_ordinal` numbering exactly).

    `leaves`/`tokens` are sets. `leaf_weights` (optional) is a {leaf: weight} map so
    concepts seen more often recently rank higher. Incomplete questions never match.
    Mined concepts (deterministically detected from each question's answer/
    explanation text) count as tag matches — this is the AI-free card↔question
    bridge for banks that ship without concept tags."""
    exclude_qids = exclude_qids or set()
    lw = leaf_weights or {}

    def _w(ls):
        return sum(lw.get(l, 1.0) for l in ls)

    card_word_sets = [_leaf_words(l) for l in leaves]   # precomputed once for fuzzy
    # The card's deck path(s) (from its deck: keys): a question FILED under a lecture
    # whose path is that deck's tail (the Practice subdeck mirrors it — set by the
    # .docx subdeck mapping / tag map) is an explicit deck match even without a
    # deck: tag on the question (banks imported before those were stored).
    card_decks = [l[5:] for l in leaves if l.startswith("deck:")]
    # Names the card is filed/tagged under (deck leaf + tag leaves): a question whose
    # lecture HEADER agrees with one of them is about the same lecture. Breaks ties
    # inside a tier — e.g. a urea-cycle question that content-matching mis-tagged
    # "TCA" no longer beats the real "TCA Cycle and Ox Phos" questions for a TCA card.
    lec_mod = _lectures()
    topic_names = set()
    for cd in card_decks:
        topic_names.add(cd.split("::")[-1])
    topic_names |= {l for l in leaves if not l.startswith("deck:")}
    topic_names = [t for t in topic_names if len(t) >= 4]
    _hdr_cache = {}

    def _hdr(header):
        if not header or lec_mod is None or not topic_names:
            return 0.0
        h = _hdr_cache.get(header)
        if h is None:
            seg = header.split("::")[-1]
            try:
                h = max(max(_match_score(lec_mod, t, seg), _match_score(lec_mod, seg, t))
                        for t in topic_names)
            except Exception:
                h = 0.0
            _hdr_cache[header] = h
        return h
    scored = []
    for bid, meta in list_banks().items():
        if not meta.get("enabled", True):
            continue
        ordinal = 0
        for q in _bank_questions(meta.get("dir", "")):
            if not isinstance(q, dict):
                continue
            # Mirror convert_bank_to_deck: the ordinal advances for every question
            # that becomes a card (has a stem OR is incomplete) so the qid lines up.
            if not q.get("stem") and not q.get("incomplete"):
                continue
            ordinal += 1
            if not q.get("stem") or q.get("incomplete"):
                continue    # only complete questions are matchable
            qid = _safe("%s_%d" % (bid, ordinal))
            if qid in exclude_qids:
                continue
            score = 0.0
            # Explicit keys (the bank's / tag map's tags and mapped decks) outrank keys
            # Janki inferred from the text (mined concepts, content-assigned lectures).
            raw_tags = q.get("tags") or []
            if len(raw_tags) > _MAX_Q_TAGS:
                # bloated (old over-broad lecture-map stamp): keep only its deck keys
                own = _leaf_keys([t for t in raw_tags if str(t).startswith("deck:")])
            else:
                own = _leaf_keys(raw_tags)
            inferred = _leaf_keys(q.get("mined_tags")) | _leaf_keys(q.get("content_tags"))
            qleaves = own | inferred
            inter_own = leaves & own
            lec = (q.get("lecture") or "").strip().lower()
            if card_decks and lec and len(lec) >= 4 and q.get("src_lecture"):
                for cd in card_decks:
                    if cd == lec or cd.endswith("::" + lec):
                        inter_own = inter_own | {"deck:" + cd}
                        break
            inter = leaves & qleaves
            # Among questions that match by tag/deck, rank the ones about THIS card's
            # content first: every card in a deck shares the same deck match, so on a
            # tie the bank's first question won for every card.
            rel = _card_cover(tokens, _q_tokens(meta.get("dir", ""), ordinal, q)) \
                if (inter or tokens) else 0.0
            # Tiers are far apart (weights capped) so no amount of word similarity or
            # inferred hits can lift a question over one matching by real tag/deck.
            hb = 6.0 * _hdr(q.get("lecture") or q.get("src_lecture") or "") \
                if (inter or rel) else 0.0
            if inter_own:
                score = 100.0 + min(_w(inter_own) + 0.5 * _w(inter - inter_own), 30.0) \
                    + 4.0 * rel + hb                  # matched tag / deck: decisive
            elif inter:
                concept = {l for l in inter if not l.startswith("deck:")}
                if concept:                       # inferred concept / lecture tag
                    score = 50.0 + min(_w(concept), 30.0) + 4.0 * rel + hb
                else:                             # only a content-GUESSED deck: weakest
                    score = 35.0 + min(_w(inter), 4.0) + 4.0 * rel + hb
            elif not exact_only:
                fuzz = _fuzzy_leaf_score(card_word_sets, qleaves)
                if fuzz > 0:
                    score = 20.0 + min(fuzz, 10.0) + 2.0 * rel   # near-miss tag variant
                elif use_text_fallback and tokens:
                    ov = _weighted_overlap(tokens, _q_tokens(meta.get("dir", ""), ordinal, q))
                    if ov >= 0.30:
                        score = ov                   # IDF-weighted text (0..1)
                    elif relaxed and rel > 0:
                        score = 0.01 * rel           # last resort: most shared card words
            if score > 0:
                qa = dict(q)
                qa["_bid"] = bid
                qa["_ordinal"] = ordinal
                qa["_qid"] = qid
                scored.append((score, qa))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [q for _s, q in scored]


# --- Borrowed tags for UNTAGGED cards --------------------------------------------
# An untagged card (e.g. a deck-organised "cobo" card) borrows the concept/lecture tags
# its most similar TAGGED cards agree on. Card↔card text comparison works (both are
# short facts in the same style) where card↔question doesn't; the borrowed tags then
# match questions through the normal tag matching. Benchmarked on hidden-tag Hutch
# cards: 32% top-1 right lecture vs 8% for text fallback. Index built once per session
# in the background (~2 s); ~1 ms per card after, cached. Local only.
_BORROW = {"inv": None, "idf": None, "norm": None, "nids": None, "tags": None, "cache": {}}
_BORROW_K = 5           # nearest tagged cards to consult
_BORROW_VOTE = 0.25     # keep a tag once its similarity-weighted votes reach this × best
_BORROW_DF_CAP = 800    # skip words common to more notes than this (no signal, slow)


def _borrow_pool_families():
    fams = list(_ct_families())
    return tuple(fams) + ("#AK_Step1",)


def _borrow_rows(col):
    """Collection part of the index build (QueryOp): only the tagged notes in the pool
    families. Kept short — it's the only part that holds the collection."""
    fams = _borrow_pool_families()
    out = []
    for nid, tags, flds in col.db.execute(
            "select id, tags, flds from notes where tags != ''"):
        ts = tags.split()
        if any(t.startswith(f) for t in ts for f in fams):
            out.append((nid, ts, flds))
    return out


# Anki quitting: stop a borrow-index build in progress. It runs on Anki's task pool, and
# Python waits for those threads before the app can exit — a build started ~15 s after
# launch kept Anki open 3-4 s after Quit. (It's rebuilt when next needed.)
_BORROW_QUIT = [False]


def _borrow_stop(*_a):
    _BORROW_QUIT[0] = True


try:
    from aqt import gui_hooks as _bq_gh
    _bq_gh.profile_will_close.append(_borrow_stop)
    # a profile switch also closes the profile: the next one may build again
    _bq_gh.profile_did_open.append(lambda: _BORROW_QUIT.__setitem__(0, False))
except Exception:
    pass


def build_borrow_index(col=None, raw=None):
    """Build the tagged-card similarity index from `raw` rows (see _borrow_rows).

    Compact on purpose (it used to add ~180 MB at launch): note ids as positions in one
    array, each word's postings as a packed int array. Pure-Python tokenizing of every
    tagged note holds the GIL, which starved the main thread (it also paints the card's
    text-scroll animation) — so it runs off the collection and yields every few rows."""
    import math, time
    from array import array
    if raw is None:
        raw = _borrow_rows(col or mw.col)
    toks = []
    for k, (nid, ts, flds) in enumerate(raw):
        if k % 40 == 39:
            if _BORROW_QUIT[0]:
                raise RuntimeError("quitting")       # see _BORROW_QUIT
            time.sleep(0.012 if getattr(mw, 'state', '') == 'review' else 0.002)   # let the main thread paint (and answer) — longer gaps mid-review
        tk = set(_ct_tokens(flds.replace("\x1f", " ")))
        if tk:
            toks.append((nid, ts, tk))
    del raw
    df = collections.Counter()
    for _nid, _ts, tk in toks:
        df.update(tk)
    n = len(toks)
    idf = {w: math.log((n + 1) / (d + 0.5)) for w, d in df.items()}
    keep = {w for w, d in df.items() if d < _BORROW_DF_CAP}
    del df
    nids, norms, tags_l = array("q"), array("d"), []
    inv = {}
    for k, (nid, ts, tk) in enumerate(toks):
        if k % 200 == 199:
            if _BORROW_QUIT[0]:
                raise RuntimeError("quitting")
            time.sleep(0.008 if getattr(mw, 'state', '') == 'review' else 0.001)
        i = len(nids)
        nids.append(nid)
        norms.append(math.sqrt(sum(idf[w] ** 2 for w in tk)) or 1.0)
        tags_l.append(tuple(t for t in ts if not t.lower().startswith("leech")))
        for w in tk:
            if w in keep:
                arr = inv.get(w)
                if arr is None:
                    inv[w] = arr = array("i")
                arr.append(i)
    idf = {w: v for w, v in idf.items() if w in keep}   # only words that can match
    _BORROW.update(inv=inv, idf=idf, norm=norms, nids=nids, tags=tags_l, cache={})
    return len(nids)


_BORROW_BUILDING = [False]


def _borrow_cache_path():
    d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "user_files")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "borrow_index.pkl")


def _borrow_key(col):
    """Cheap fingerprint of what the index is built from: the pool families + tagged notes' count / last edit."""
    n, mx = col.db.first("select count(), max(mod) from notes where tags != ''") or (0, 0)
    return repr((sorted(_borrow_pool_families()), int(n or 0), int(mx or 0)))


def _borrow_load(key):
    import pickle
    try:
        with open(_borrow_cache_path(), "rb") as f:
            d = pickle.load(f)
        if d.get("key") != key:
            return None
        _BORROW.update(inv=d["inv"], idf=d["idf"], norm=d["norm"], nids=d["nids"], tags=d["tags"], cache={})
        return len(d["nids"])
    except Exception:
        return None


def _borrow_save(key):
    import pickle
    try:
        tmp = _borrow_cache_path() + ".tmp"
        with open(tmp, "wb") as f:
            pickle.dump({"key": key, **{k: _BORROW[k] for k in ("inv", "idf", "norm", "nids", "tags")}}, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, _borrow_cache_path())
    except Exception as e:
        log("borrow index save: %s" % e)


def prewarm_borrow_index():
    """Build the index while idle on the deck list, ahead of the first review."""
    if getattr(mw, "state", None) != "review" and getattr(mw, "col", None) is not None:
        _ensure_borrow_index()


def _ensure_borrow_index():
    """Build the index the first time a review needs it (not at launch)."""
    if _BORROW["inv"] is not None or _BORROW_BUILDING[0]:
        return
    _BORROW_BUILDING[0] = True

    def start():
        try:
            from aqt.operations import QueryOp

            def done(n):
                _BORROW_BUILDING[0] = False
                log("borrow index: %d tagged notes" % n)
                from ..util import memory
                memory.relieve_later(1000, "borrow index")

            def failed(e):
                _BORROW_BUILDING[0] = False
                log("borrow index: %s" % e)
            key_box = [None]

            def got(raw):
                # tokenize off the collection so card lookups never queue behind it
                def fin(fut):
                    try:
                        done(fut.result())
                    except Exception as e:
                        failed(e)

                def build():
                    n = build_borrow_index(raw=raw)
                    if key_box[0]:
                        _borrow_save(key_box[0])      # next launch loads it instead of rebuilding
                    return n
                mw.taskman.run_in_background(build, fin, uses_collection=False)

            def got_key(key):
                key_box[0] = key

                def fin(fut):
                    try:
                        n = fut.result()
                    except Exception:
                        n = None
                    if n is None:   # no / stale cache: build
                        QueryOp(parent=mw, op=_borrow_rows, success=got).failure(failed).run_in_background()
                    else:
                        done(n)
                mw.taskman.run_in_background(lambda: _borrow_load(key), fin, uses_collection=False)
            QueryOp(parent=mw, op=_borrow_key, success=got_key).failure(failed).run_in_background()
        except Exception as e:
            _BORROW_BUILDING[0] = False
            log("borrow index: %s" % e)
    try:
        mw.taskman.run_on_main(start)
    except Exception:
        start()


def borrowed_keys(note):
    """Leaf keys an untagged note borrows from its nearest tagged cards (cached), or an
    empty set until the index is ready."""
    if _BORROW["inv"] is None:
        _ensure_borrow_index()
        return set()
    hit = _BORROW["cache"].get(note.id)
    if hit is not None:
        return hit
    import math
    inv, idf, norm, tags = _BORROW["inv"], _BORROW["idf"], _BORROW["norm"], _BORROW["tags"]
    text = " ".join(content_text(f) for f in note.fields)
    tk = set(_ct_tokens(text))
    acc = collections.Counter()
    for w in tk:
        wt = idf.get(w)
        if wt is None:
            continue
        for i in inv.get(w, ()):
            acc[i] += wt ** 2
    qn = math.sqrt(sum(idf.get(w, 0.0) ** 2 for w in tk)) or 1.0
    top = sorted(((sc / (qn * norm[i]), i) for i, sc in acc.items()), reverse=True)[:_BORROW_K]
    vote = collections.Counter()
    for sim, i in top:
        for leaf in _leaf_keys(list(tags[i])):
            if leaf not in _GENERIC_LEAVES:
                vote[leaf] += sim
    keep = {l for l, v in vote.items() if top and v >= _BORROW_VOTE * top[0][0]}
    if len(_BORROW["cache"]) > 5000:
        _BORROW["cache"].clear()
    _BORROW["cache"][note.id] = keep
    return keep


def card_leaf_keys(card):
    """Match keys for a review card: its tags' concept leaves plus its (home) deck, so
    cards organised by deck rather than tags can match questions tagged "deck:<name>".
    An UNTAGGED card also carries the tags it borrows from similar tagged cards."""
    note = card.note()
    keys = _leaf_keys(list(note.tags))
    if not note.tags:
        try:
            keys |= borrowed_keys(note)
        except Exception as e:
            log("borrowed tags: %s" % e)
    try:
        did = getattr(card, "odid", 0) or card.did
        keys.add(("deck:" + mw.col.decks.name(did)).lower())
    except Exception:
        pass
    return keys


def find_for_card(card, limit=5):
    """Return up to `limit` normalized questions related to `card`, best first.
    Prefers concept-tag overlap; falls back to text-token overlap for untagged
    banks/questions."""
    leaves = card_leaf_keys(card)
    tokens = _tokens((card.question() or "") + " " + (card.answer() or ""))
    ranked = _rank_questions(leaves, tokens, use_text_fallback=True)
    return [_normalize_q(q) for q in ranked[:limit]]


def intersperse_card_ids(leaves, tokens, limit, use_text_fallback=True,
                         exclude_cids=None, leaf_weights=None, relaxed=False,
                         exact_only=False):
    """Resolve the top-ranked matching questions to REAL Practice **card ids** (best
    first), for interspersing into a live review session. Skips suspended cards
    (already retired) and any in `exclude_cids`. Returns up to `limit` card ids."""
    exclude_cids = set(exclude_cids or ())
    out = []
    for q in _rank_questions(leaves, tokens, use_text_fallback=use_text_fallback,
                             leaf_weights=leaf_weights, relaxed=relaxed,
                             exact_only=exact_only):
        if len(out) >= limit:
            break
        qid = q.get("_qid")
        if not qid:
            continue
        try:
            nids = mw.col.find_notes('note:"%s" QID:%s' % (_MODEL_NAME, qid))
        except Exception:
            nids = []
        got = None
        for nid in nids:
            try:
                note = mw.col.get_note(nid)
            except Exception:
                continue
            for cid in note.card_ids():
                if cid in exclude_cids or cid in out:
                    continue
                try:
                    c = mw.col.get_card(cid)
                except Exception:
                    continue
                if getattr(c, "queue", 0) == -1:     # suspended → already retired
                    continue
                got = cid
                break
            if got:
                break
        if got:
            out.append(got)
    return out


# ---------------------------------------------------------------------------
# Import dialog (Tools menu)
# ---------------------------------------------------------------------------
def import_dialog():
    from aqt.qt import QFileDialog
    from aqt.utils import tooltip, showWarning
    path, _ = QFileDialog.getOpenFileName(
        mw, "Import question bank", "", "Question banks (*.qb *.zip)")
    if not path:
        return
    try:
        man = import_qb(path)
    except Exception as e:
        showWarning("Could not import question bank:\n\n%s" % e)
        return
    _sfx_loaded()
    tooltip("Imported “%s” (%s questions)." % (man.get("name", "bank"),
                                               man.get("count", "?")))


# ---------------------------------------------------------------------------
# Build a .qb from a regularly-formatted .docx question bank (fully local, no
# model). Expected layout (repeating):
#   Lecture: <name>        Objective: <text>        N. <stem>
#   A) .. E) choices        Answer: <letter>        Rationale: <text>
#   Professor's Quote: <text>   (optional)
# ---------------------------------------------------------------------------
_RE_LECT = re.compile(r"^Lecture:\s*(.*)$", re.I)
_RE_OBJ = re.compile(r"^Objective:\s*(.*)$", re.I)
_RE_NUM = re.compile(r"^(\d+)\.\s+(.*)$")
_RE_CHO = re.compile(r"^([A-Ea-e])[\)\.]\s*(.+)$")
_RE_ANS = re.compile(r"^Answer:\s*([A-Ea-e])", re.I)
_RE_RAT = re.compile(r"^Rationale:\s*(.*)$", re.I)
_RE_QUO = re.compile(r"^Professor.{0,3}s Quote:\s*(.*)$", re.I)


def _docx_rels(z):
    try:
        rx = z.read("word/_rels/document.xml.rels").decode("utf-8", "ignore")
    except KeyError:
        return {}
    return dict(re.findall(r'Id="([^"]+)"[^>]*?Target="([^"]+)"', rx))


def _docx_paragraphs(path):
    """List of (text, [embed_rIds]) per paragraph. Image-only paragraphs are kept
    (empty text) so their image still binds to the enclosing question."""
    z = zipfile.ZipFile(path)
    xml = z.read("word/document.xml").decode("utf-8", "ignore")
    out = []
    for p in re.split(r"</w:p>", xml):
        embeds = re.findall(r'r:embed="([^"]+)"', p)
        t = re.sub(r"<[^>]+>", "", p)
        t = (t.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
              .replace("&quot;", '"').replace("&#8217;", "’").replace("&apos;", "'"))
        t = t.strip()
        if t or embeds:
            out.append((t, embeds))
    return out


def _parse_docx(paras):
    questions, cur, field, lecture, objective = [], None, None, "", ""

    def finalize():
        nonlocal cur
        if cur and cur.get("stem") and cur.get("choices") and cur.get("_ans"):
            idx = ord(cur.pop("_ans").upper()) - 65
            if 0 <= idx < len(cur["choices"]):
                cur["answer"] = idx
                exp = cur.pop("_rat", "").strip()
                quote = cur.pop("_quote", "").strip()
                if quote:
                    exp = (exp + "\n\nProfessor’s Quote: " + quote).strip()
                cur["explanation"] = exp
                rids = cur.pop("_embeds", [])
                if rids:
                    cur["media_rids"] = list(dict.fromkeys(rids))
                questions.append(cur)
        cur = None

    for text, embeds in paras:
        line = text
        if cur is not None and embeds:
            cur.setdefault("_embeds", []).extend(embeds)
        if not line:
            continue
        m = _RE_LECT.match(line)
        if m:
            finalize(); lecture = m.group(1).strip(); field = None; continue
        m = _RE_OBJ.match(line)
        if m:
            finalize(); objective = m.group(1).strip(); field = None; continue
        m = _RE_NUM.match(line)
        if m:
            finalize()
            cur = {"id": "q%s" % m.group(1), "stem": m.group(2).strip(),
                   "choices": [], "lecture": lecture, "objective": objective,
                   "tags": [], "source": "bank"}
            field = "stem"; continue
        if cur is None:
            continue
        m = _RE_ANS.match(line)
        if m:
            cur["_ans"] = m.group(1); field = None; continue
        m = _RE_RAT.match(line)
        if m:
            cur["_rat"] = m.group(1).strip(); field = "rat"; continue
        m = _RE_QUO.match(line)
        if m:
            cur["_quote"] = m.group(1).strip(); field = "quote"; continue
        m = _RE_CHO.match(line)
        if m:
            cur["choices"].append(m.group(2).strip()); field = "choice"; continue
        if field == "stem":
            cur["stem"] += " " + line
        elif field == "choice" and cur["choices"]:
            cur["choices"][-1] += " " + line
        elif field == "rat":
            cur["_rat"] = cur.get("_rat", "") + " " + line
        elif field == "quote":
            cur["_quote"] = cur.get("_quote", "") + " " + line
    finalize()
    return questions


# ---------------------------------------------------------------------------
# Second .docx layout: Word's AUTOMATIC numbering (numbers/letters aren't in the
# text) with the answer key at the end:
#   1. <stem>              (decimal list, level 0)
#      A. .. E. choices    (a lettered list, any list/level)
#   …
#   Answer: C. <choice>    Explanation: <text>      (one per question, in order)
# ---------------------------------------------------------------------------
_RE_KEY = re.compile(r"^Answer:\s*([A-Ja-j])\b[\.\)]?\s*(.*)$", re.I)
_RE_EXPL = re.compile(r"^(?:Explanation|Rationale):\s*(.*)$", re.I)


def _docx_paragraphs_num(path):
    """Like _docx_paragraphs, plus each paragraph's list format: dicts with t, embeds
    and fmt ('decimal', 'upperLetter', … or None when not a list item)."""
    z = zipfile.ZipFile(path)
    xml = z.read("word/document.xml").decode("utf-8", "ignore")
    fmts = {}
    try:
        nb = z.read("word/numbering.xml").decode("utf-8", "ignore")
        absf = {}
        for a in re.finditer(r'<w:abstractNum\b[^>]*w:abstractNumId="(\d+)".*?</w:abstractNum>',
                             nb, re.S):
            absf[a.group(1)] = dict(re.findall(
                r'<w:lvl w:ilvl="(\d+)".*?<w:numFmt w:val="([^"]+)"', a.group(0), re.S))
        for n in re.finditer(r'<w:num w:numId="(\d+)"[^>]*>.*?<w:abstractNumId w:val="(\d+)"',
                             nb, re.S):
            fmts[n.group(1)] = absf.get(n.group(2), {})
    except KeyError:
        pass
    out = []
    for p in re.split(r"</w:p>", xml):
        embeds = re.findall(r'r:embed="([^"]+)"', p)
        t = "".join(re.findall(r"<w:t(?:\s[^>]*)?>([^<]*)</w:t>", p))
        t = (t.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
              .replace("&quot;", '"').replace("&#8217;", "’").replace("&apos;", "'"))
        t = t.replace("\u200b", "").strip()
        num = re.search(r'<w:numId w:val="(\d+)"', p)
        lvl = re.search(r'<w:ilvl w:val="(\d+)"', p)
        fmt = None
        if num and num.group(1) != "0":
            fmt = fmts.get(num.group(1), {}).get(lvl.group(1) if lvl else "0", "decimal")
        if t or embeds:
            out.append({"t": t, "embeds": embeds, "fmt": fmt})
    return out


def _norm_choice(s):
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _parse_docx_listed(paras):
    """Questions from the auto-numbered layout above, paired with the end answer key
    in order. A key line whose choice text names a different choice than its letter
    follows the text (letters are what Word renumbers; the text is what was meant)."""
    qs, keys = [], []
    cur = None
    in_key = False
    for p in paras:
        t, fmt = p["t"], p["fmt"]
        km = _RE_KEY.match(t) if t else None
        if km:
            in_key = True
            keys.append({"letter": km.group(1).upper(), "text": km.group(2).strip(),
                         "exp": ""})
            continue
        if in_key:
            if not keys or not t:
                continue
            em = _RE_EXPL.match(t)
            keys[-1]["exp"] = ((keys[-1]["exp"] + " " + (em.group(1) if em else t))
                               .strip())
            continue
        letter = fmt in ("upperLetter", "lowerLetter")
        if fmt and not letter:                       # numbered → a new question
            cur = {"stem": t, "choices": [], "embeds": list(p["embeds"])}
            qs.append(cur)
            continue
        if cur is None:
            continue
        cur["embeds"] += p["embeds"]
        if not t:
            continue
        if letter:
            cur["choices"].append(t)
        elif not cur["choices"]:
            cur["stem"] += " " + t                   # multi-paragraph stem
        else:
            cur["choices"][-1] += " " + t            # wrapped choice
    out = []
    for i, (q, k) in enumerate(zip(qs, keys), 1):
        ch = q["choices"]
        if not q["stem"] or len(ch) < 2:
            continue
        idx = ord(k["letter"]) - 65
        want = _norm_choice(k["text"])
        if want and not (0 <= idx < len(ch) and (_norm_choice(ch[idx]).startswith(want)
                                                  or want.startswith(_norm_choice(ch[idx])))):
            hits = [j for j, c in enumerate(ch) if _norm_choice(c) == want
                    or _norm_choice(c).startswith(want) or want.startswith(_norm_choice(c))]
            if len(hits) == 1:
                idx = hits[0]
        if not 0 <= idx < len(ch):
            continue
        q2 = {"id": "q%d" % i, "stem": q["stem"], "choices": ch, "answer": idx,
              "explanation": k["exp"], "lecture": "", "objective": "", "tags": [],
              "source": "bank"}
        if q["embeds"]:
            q2["media_rids"] = list(dict.fromkeys(q["embeds"]))
        out.append(q2)
    return out


def _parse_any_docx(path):
    """The typed-numbers layout first; the auto-numbered + answer-key layout if that
    finds (almost) nothing."""
    qs = _parse_docx(_docx_paragraphs(path))
    if len(qs) < 2:
        try:
            qs2 = _parse_docx_listed(_docx_paragraphs_num(path))
        except Exception as e:
            log("docx listed layout: %s" % e)
            qs2 = []
        if len(qs2) > len(qs):
            qs = qs2
    return qs


def _write_qb(docx_path, qs):
    base = os.path.splitext(os.path.basename(docx_path))[0]
    man = {"qb_format": 1, "id": re.sub(r"[^A-Za-z0-9_.-]", "-", base).lower(),
           "name": base.replace("_", " "), "version": "1", "author": "internal",
           "family": "", "match": "text", "count": len(qs)}
    out = os.path.splitext(docx_path)[0] + ".qb"
    try:
        src = zipfile.ZipFile(docx_path)
        rels = _docx_rels(src)
    except Exception:
        src, rels = None, {}
    written = set()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(man, indent=2))
        for q in qs:
            names = []
            for rid in q.pop("media_rids", []):
                tgt = rels.get(rid)
                if not tgt or src is None:
                    continue
                base_name = tgt.split("/")[-1]
                if base_name not in written:
                    try:
                        z.writestr("media/" + base_name, src.read("word/" + tgt))
                        written.add(base_name)
                    except KeyError:
                        continue
                names.append(base_name)
            if names:
                q["media"] = names
        z.writestr("questions.jsonl",
                   "\n".join(json.dumps(q, ensure_ascii=False) for q in qs))
    if src is not None:
        src.close()
    return out, man


# ---------------------------------------------------------------------------
# Build a .qb from a .pptx question bank whose questions/answers live INSIDE
# slide images (screenshots). We OCR each slide with the built-in macOS Vision
# framework (fully offline, no model download, no pip install) via a tiny Swift
# helper compiled on first use, then parse the recognized text into the SAME
# question shape as the .docx path so all the existing grading/Score reuse.
#
# Expected slide text (as recognized):
#   N. <stem>              (A) <choice> … (E) <choice>
# and, on a later slide, keyed by the same number:
#   N. The answer is X. <rationale>
# Question numbers reset per section, so an answer binds to the *nearest
# preceding* unanswered question carrying that number.
# ---------------------------------------------------------------------------
_PPTX_LOGO_DIMS = (2475000, 816900)   # repeated banner/logo on every slide → skip

_OCR_SWIFT = r'''import Foundation
import Vision
import AppKit

struct OCRBox { let y: CGFloat; let h: CGFloat; let minX: CGFloat; let maxX: CGFloat; let s: String }

func rowOrder(_ items: [OCRBox]) -> [OCRBox] {
    return items.sorted {
        if abs($0.y - $1.y) > 0.02 { return $0.y > $1.y }
        return $0.minX < $1.minX
    }
}

// Sort one column's boxes into reading order: top-to-bottom, left-to-right —
// except a block whose lines themselves sit side by side (a matching set: the
// numbered stems on the left, their shared (A)–(E) list on the right). Such a
// block is found as a vertical run of lines that a narrow inner gutter splits
// into two overlapping stacks; each stack is read whole so the two don't
// interleave row by row. Prose lines span the gutter, so they bound the run.
func columnOrder(_ items: [OCRBox]) -> [String] {
    let rows = rowOrder(items)
    guard rows.count >= 6 else { return rows.map { $0.s } }
    let lo = rows.map { $0.minX }.min()!, hi = rows.map { $0.maxX }.max()!
    let w = hi - lo
    var best: (n: Int, gap: CGFloat, a: Int, b: Int, x: CGFloat)? = nil
    var x = lo + 0.2 * w
    while x <= hi - 0.2 * w {
        var start = 0
        var i = 0
        while i <= rows.count {
            // a run ends at a line crossing x, at a big vertical gap, or at the end
            let brk = i == rows.count || (rows[i].minX < x && rows[i].maxX > x)
                || (i > start && rows[i - 1].y - (rows[i].y + rows[i].h) > 0.02)
            if brk {
                let run = Array(rows[start..<i])
                let L = run.filter { $0.maxX <= x }, R = run.filter { $0.minX >= x }
                if L.count >= 3 && R.count >= 3 {
                    let gap = R.map { $0.minX }.min()! - L.map { $0.maxX }.max()!
                    let lTop = L.map { $0.y + $0.h }.max()!, lBot = L.map { $0.y }.min()!
                    let rTop = R.map { $0.y + $0.h }.max()!, rBot = R.map { $0.y }.min()!
                    let ov = min(lTop, rTop) - max(lBot, rBot)
                    if gap >= 0.012 && ov >= 0.5 * min(lTop - lBot, rTop - rBot) {
                        let n = run.count
                        if best == nil || n > best!.n || (n == best!.n && gap > best!.gap) {
                            best = (n, gap, start, i, x)
                        }
                    }
                }
                // a crossing line belongs to no run; a gap starts a new run at i
                if i < rows.count && rows[i].minX < x && rows[i].maxX > x { start = i + 1 }
                else { start = i }
            }
            i += 1
        }
        x += 0.005
    }
    guard let b = best else { return rows.map { $0.s } }
    let run = Array(rows[b.a..<b.b])
    let L = run.filter { ($0.minX + $0.maxX) / 2 < b.x }, R = run.filter { ($0.minX + $0.maxX) / 2 >= b.x }
    return columnOrder(Array(rows[..<b.a]))
        + rowOrder(L).map { $0.s } + rowOrder(R).map { $0.s }
        + columnOrder(Array(rows[b.b...]))
}

func ocr(_ path: String, _ outBoxes: inout [[Any]]) -> [String] {
    guard let img = NSImage(contentsOfFile: path),
          let tiff = img.tiffRepresentation,
          let bmp = NSBitmapImageRep(data: tiff),
          let cg = bmp.cgImage else { return [] }
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    req.usesLanguageCorrection = true
    let h = VNImageRequestHandler(cgImage: cg, options: [:])
    try? h.perform([req])
    var boxes: [OCRBox] = []
    for o in (req.results ?? []) {
        guard let t = o.topCandidates(1).first else { continue }
        let bb = o.boundingBox
        boxes.append(OCRBox(y: bb.origin.y, h: bb.height, minX: bb.minX, maxX: bb.maxX, s: t.string))
    }
    if boxes.isEmpty { return [] }
    // every line's box, top-left origin, as fractions of the image: [text, x0, y0, x1, y1]
    outBoxes = boxes.map { [$0.s, Double($0.minX), Double(1 - $0.y - $0.h),
                            Double($0.maxX), Double(1 - $0.y)] }
    // Detect a vertical gutter in the central region that no text box spans, so
    // side-by-side (two-question) slides are read a full column at a time instead
    // of interleaving the columns row by row (which scrambles both questions).
    var bestGap: CGFloat = 0, bestSplit: CGFloat = -1
    var x: CGFloat = 0.34
    while x <= 0.66 {
        if !boxes.contains(where: { $0.minX < x && $0.maxX > x }) {
            let leftEdge = boxes.filter { $0.maxX <= x }.map { $0.maxX }.max() ?? 0
            let rightEdge = boxes.filter { $0.minX >= x }.map { $0.minX }.min() ?? 1
            if rightEdge - leftEdge > bestGap { bestGap = rightEdge - leftEdge; bestSplit = (leftEdge + rightEdge) / 2 }
        }
        x += 0.01
    }
    // (a textbook page's gutter can be under 4% of the width, e.g. 0.49 → 0.53)
    if bestSplit > 0 && bestGap > 0.025 {
        let left = boxes.filter { ($0.minX + $0.maxX) / 2 < bestSplit }
        let right = boxes.filter { ($0.minX + $0.maxX) / 2 >= bestSplit }
        if left.count >= 3 && right.count >= 3 {
            return columnOrder(left) + columnOrder(right)
        }
    }
    return columnOrder(boxes)
}

// For an embedded-figure question the screenshot holds stem + figure + choices.
// We keep the stem + figure + question line as the image (rendered exactly as on
// the slide) and crop OFF the choices block at the bottom (they're shown as
// separate clickable options). Returns the y to keep down to [0, y], or nil if
// no choices row is found (then the full image is kept).
func choicesTop(_ cg: CGImage) -> CGFloat? {
    let W = CGFloat(cg.width), H = CGFloat(cg.height)
    let req = VNRecognizeTextRequest(); req.recognitionLevel = .accurate
    try? VNImageRequestHandler(cgImage: cg, options: [:]).perform([req])
    var opts: [(CGFloat, Character)] = []      // (top-left y, letter)
    for o in (req.results ?? []) {
        guard let t = o.topCandidates(1).first?.string else { continue }
        // an option line: "(A) …", "A) …", "A. …"
        let s = t.trimmingCharacters(in: .whitespaces)
        let chars = Array(s.prefix(3))
        var letter: Character? = nil
        if chars.count >= 3, chars[0] == "(", chars[2] == ")" { letter = chars[1] }
        else if chars.count >= 2, chars[1] == ")" || chars[1] == "." { letter = chars[0] }
        if let L = letter, "ABCDEabcde".contains(L) {
            opts.append(((1 - o.boundingBox.maxY) * H, Character(String(L).uppercased())))
        }
    }
    // Need option A followed by at least one more (B/C/…) in the lower half.
    let aRows = opts.filter { $0.1 == "A" && $0.0 > 0.25 * H }.map { $0.0 }.sorted()
    for ay in aRows {
        if opts.contains(where: { $0.1 == "B" && $0.0 > ay - 4 }) {
            return max(0, ay - 12)
        }
    }
    return nil
}

func cropFigure(_ inp: String, _ outp: String) -> Bool {
    guard let img = NSImage(contentsOfFile: inp), let tiff = img.tiffRepresentation,
          let bmp = NSBitmapImageRep(data: tiff), let cg = bmp.cgImage,
          let y = choicesTop(cg), y > 0.15 * CGFloat(cg.height) else { return false }
    let rect = CGRect(x: 0, y: 0, width: CGFloat(cg.width), height: y)
    guard let c = cg.cropping(to: rect) else { return false }
    let rep = NSBitmapImageRep(cgImage: c)
    guard let data = rep.representation(using: .png, properties: [:]) else { return false }
    do { try data.write(to: URL(fileURLWithPath: outp)); return true } catch { return false }
}

let args = CommandLine.arguments
if args.count >= 4 && args[1] == "--crop" {
    print(cropFigure(args[2], args[3]) ? "OK" : "SKIP")
} else {
    // Process this chunk sequentially, flushing one JSON line per image so the
    // caller can stream progress. Parallelism comes from the caller running
    // several of these processes at once (a single throttled process is pinned
    // to a couple of cores; multiple processes spread across the machine).
    for path in args.dropFirst() {
        var bx: [[Any]] = []
        let lines = ocr(path, &bx)
        let obj: [String: Any] = ["path": path, "lines": lines, "boxes": bx]
        if let d = try? JSONSerialization.data(withJSONObject: obj),
           let s = String(data: d, encoding: .utf8) { print(s); fflush(stdout) }
    }
}
'''


def _ocr_dir():
    root = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
    d = os.path.join(root, "user_files", "ocr")
    os.makedirs(d, exist_ok=True)
    return d


def _ocr_binary():
    """Compile (once, cached in user_files) and return the Vision OCR helper.
    Raises RuntimeError with a friendly message if the toolchain is missing."""
    import subprocess
    d = _ocr_dir()
    src = os.path.join(d, "janki_ocr.swift")
    binp = os.path.join(d, "janki_ocr")
    cur = ""
    if os.path.isfile(src):
        with open(src, encoding="utf-8") as f:
            cur = f.read()
    if cur != _OCR_SWIFT:                 # source changed / first run → rebuild
        with open(src, "w", encoding="utf-8") as f:
            f.write(_OCR_SWIFT)
        try:
            os.remove(binp)
        except OSError:
            pass
    if os.path.isfile(binp) and os.access(binp, os.X_OK):
        return binp
    swiftc = shutil.which("swiftc") or "/usr/bin/swiftc"
    if not os.path.exists(swiftc):
        raise RuntimeError(
            "Reading text from slides uses macOS's built-in text recognition, "
            "which needs Xcode Command Line Tools.\n\nInstall them once with:\n"
            "    xcode-select --install\n\nthen try again.")
    r = subprocess.run([swiftc, "-O", src, "-o", binp],
                       capture_output=True, text=True)
    if r.returncode != 0 or not os.path.isfile(binp):
        raise RuntimeError("Could not build the OCR helper:\n\n%s"
                           % ((r.stderr or "").strip()[:800]))
    return binp


def _boost_thread_qos():
    """Raise this thread's macOS QoS to user-initiated so a subprocess spawned
    from it is routed to the Neural Engine. Accurate Vision OCR launched from a
    background/low-QoS thread (e.g. Anki's taskman worker) otherwise falls back
    to CPU and runs ~50× slower. Harmless off macOS."""
    import sys
    if sys.platform != "darwin":
        return
    try:
        import ctypes
        # QOS_CLASS_USER_INTERACTIVE = 0x21 — matches the (proven-fast) shell
        # context that routes accurate Vision to the Neural Engine.
        ctypes.CDLL("/usr/lib/libSystem.dylib").pthread_set_qos_class_self_np(0x21, 0)
    except Exception:
        pass


_OCR_BOXES = {}          # image path → [[text, x0, y0, x1, y1], …] from the last OCR run


def _ocr_images(paths, progress=None):
    """Return {path: [lines]} using macOS Vision. Runs several helper processes in
    parallel and streams their combined output so `progress(done, total, path)`
    fires per image. Multiple processes are used because accurate Vision OCR
    spawned from Anki's background thread is throttled to a couple of cores
    (~0.2s/image); spreading the work across processes recovers most of the
    speed (~5× on an 8-core machine)."""
    import subprocess
    import select
    _boost_thread_qos()                     # helps when the Neural Engine is reachable
    binp = _ocr_binary()
    paths = list(paths)
    total = len(paths)
    out = {}
    if not paths:
        return out
    nproc = max(1, min(8, os.cpu_count() or 4, total))
    chunks = [paths[i::nproc] for i in range(nproc)]
    procs = [subprocess.Popen([binp] + c, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL)
             for c in chunks if c]
    bufs = {p.stdout.fileno(): b"" for p in procs}
    open_fds = set(bufs)
    done = 0
    try:
        while open_fds:
            ready, _, _ = select.select(list(open_fds), [], [], 0.2)
            for fd in ready:
                data = os.read(fd, 65536)
                if not data:
                    open_fds.discard(fd)
                    continue
                bufs[fd] += data
                while b"\n" in bufs[fd]:
                    line, bufs[fd] = bufs[fd].split(b"\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        o = json.loads(line.decode("utf-8", "ignore"))
                        out[o["path"]] = o.get("lines", [])
                        _OCR_BOXES[o["path"]] = o.get("boxes", [])
                    except Exception:
                        continue
                    done += 1
                    if progress:
                        progress(done, total, o.get("path"))
    finally:
        for p in procs:
            p.wait()
    return out


def _crop_figure(src):
    """Crop `src` to just its figure (drop stem/choices text) via the helper.
    Returns the cropped path, or `src` unchanged if no figure band was found."""
    import subprocess
    _boost_thread_qos()
    out = os.path.splitext(src)[0] + ".crop.png"
    try:
        binp = _ocr_binary()
        r = subprocess.run([binp, "--crop", src, out], capture_output=True,
                           text=True, timeout=60)
        if r.returncode == 0 and (r.stdout or "").strip() == "OK" and os.path.isfile(out):
            return out
    except Exception:
        pass
    return src


_PPTX_HIGHLIGHTS = {}    # temp image path → [(x0, y0, x1, y1) fractions of the image]


def _xfrm(blk):
    m = re.search(r'<a:off x="(-?\d+)" y="(-?\d+)"\s*/>\s*<a:ext cx="(\d+)" cy="(\d+)"', blk)
    return tuple(int(v) for v in m.groups()) if m else None


def _pptx_highlights(z, sx):
    """Answer-reveal boxes on a slide: shapes (no picture) that an animation brings in
    or takes away — EOB banks put the question in as a screenshot and reveal the right
    choice with a highlight box. → [(x, y, w, h)] in slide EMUs."""
    xml = z.read(sx).decode("utf-8", "ignore")
    if "<p:timing" not in xml:
        return []
    animated = set(re.findall(r'spid="(\d+)"', xml.split("<p:timing", 1)[1]))
    out = []
    for sp in re.findall(r"<p:sp>.*?</p:sp>", xml, re.S):
        sid = re.search(r'<p:cNvPr id="(\d+)"', sp)
        if not sid or sid.group(1) not in animated or "<p:ph" in sp:
            continue
        r = _xfrm(sp)
        if r and r[2] > 0 and r[3] > 0:
            out.append(r)
    return out


def _pptx_slide_pics(z, names, sx):
    """→ [(arc, (cx, cy)), …] for the <p:pic> images on one slide, in order."""
    rels_name = "ppt/slides/_rels/" + sx.rsplit("/", 1)[-1] + ".rels"
    rmap = {}
    if rels_name in names:
        rx = z.read(rels_name).decode("utf-8", "ignore")
        for rid, tgt in re.findall(r'Id="([^"]+)"[^>]*Target="([^"]+)"', rx):
            rmap[rid] = tgt
    xml = z.read(sx).decode("utf-8", "ignore")
    out = []
    for blk in re.findall(r"<p:pic>.*?</p:pic>", xml, re.S):
        emb = re.search(r'r:embed="([^"]+)"', blk)
        ext = re.search(r'<a:ext cx="(\d+)" cy="(\d+)"', blk)
        if not emb or not ext:
            continue
        tgt = rmap.get(emb.group(1))
        if not tgt:
            continue
        arc = os.path.normpath(os.path.join("ppt/slides", tgt)).replace("\\", "/")
        if arc in names:
            out.append((arc, (int(ext.group(1)), int(ext.group(2)))))
            _PIC_PLACE[(sx, len(out) - 1)] = (_xfrm(blk), re.search(
                r'<a:srcRect([^/]*)/>', blk))
    return out


_PIC_PLACE = {}


def _rect_on_pic(hl, place):
    """A slide-space highlight → (x0, y0, x1, y1) fractions of the picture's image,
    or None when it doesn't sit on the picture."""
    xf, src = place
    if not xf or not xf[2] or not xf[3]:
        return None
    px, py, pw, ph = xf
    crop = {"l": 0, "t": 0, "r": 0, "b": 0}
    if src:
        for k, v in re.findall(r'\b([ltrb])="(-?\d+)"', src.group(1)):
            crop[k] = int(v) / 100000.0
    fx0, fx1 = (hl[0] - px) / pw, (hl[0] + hl[2] - px) / pw
    fy0, fy1 = (hl[1] - py) / ph, (hl[1] + hl[3] - py) / ph
    if fx1 <= 0 or fx0 >= 1 or fy1 <= 0 or fy0 >= 1:
        return None
    sx_ = 1 - crop["l"] - crop["r"]
    sy_ = 1 - crop["t"] - crop["b"]
    return (crop["l"] + max(0, fx0) * sx_, crop["t"] + max(0, fy0) * sy_,
            crop["l"] + min(1, fx1) * sx_, crop["t"] + min(1, fy1) * sy_)


def _pptx_native_paragraphs(z, sx):
    """Native (typed, not screenshot) text on a slide, one string per paragraph."""
    xml = z.read(sx).decode("utf-8", "ignore")
    out = []
    for p in re.split(r"</a:p>", xml):
        runs = re.findall(r"<a:t>(.*?)</a:t>", p, re.S)
        t = re.sub(r"\s+", " ", " ".join(re.sub(r"<[^>]+>", "", x) for x in runs))
        t = (t.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
              .replace("&quot;", '"').replace("&#8217;", "’").replace("&apos;", "'")).strip()
        if t:
            out.append(t)
    return out


def _pptx_title_text(z, sx):
    """The slide's TITLE-placeholder text (first paragraph), or "". Section-title slides
    put the topic in the title placeholder (ctrTitle/title); the author's comments on
    question slides ("Might be out of scope", "Great question") are plain text boxes."""
    xml = z.read(sx).decode("utf-8", "ignore")
    for sp in re.findall(r"<p:sp>.*?</p:sp>", xml, re.S):
        if not re.search(r'<p:ph\b[^>]*type="(?:ctrTitle|title)"', sp):
            continue
        for p in re.split(r"</a:p>", sp):
            runs = re.findall(r"<a:t>(.*?)</a:t>", p, re.S)
            t = re.sub(r"\s+", " ", " ".join(re.sub(r"<[^>]+>", "", x) for x in runs))
            t = (t.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
                  .replace("&quot;", '"').replace("&#8217;", "’").replace("&apos;", "'")).strip()
            if t:
                return t
    return ""


# Author commentary that recurs on question slides — never a section name.
_RE_COMMENTARY = re.compile(
    r"(?i)\b(out(side)? (of |a )?scope|in the weeds|too specific|great q(uestion)?|"
    r"exam style|explanation continued|briefly mentioned|next slide)\b")


# Per-slide titles that aren't section names ("Question 12", "Q5", "Answer", "3.").
_RE_NOT_SECTION = re.compile(
    r"(?i)^\s*(q(uestion)?s?\s*#?\s*\d+([\s\-–—]+\d+)?|answers?|explanations?|"
    r"rationales?|solutions?|key|answer key|\d+[.)]?)\s*[:.]?\s*$")


def _pptx_content_images(pptx_path, tmpdir):
    """Extract content images from a .pptx in slide order, dropping page chrome.
    Returns a per-slide sequence of **(temp_path, category)** — with repeats: a
    recurring image (an answer-key panel shown on several slides) appears once
    per slide it's on, so it can re-match against questions that come later. Each
    distinct image is written to disk (and later OCR'd) only once.

    `category` is the current section — banks are organised under native-text
    "title" slides whose text names a topic (e.g. "Cell Death and Injury"). We
    take the topic list from the agenda slide (topics that recur) and, walking in
    order, switch the current category whenever a slide's whole native text is
    one of them. Questions inherit it as their lecture tag, and answer↔question
    matching is scoped to a section.

    Chrome (a watermark/logo/footer) is any image on **most** slides — dropped
    everywhere so it's never OCR'd and never pollutes the parse. The fixed-size
    banner is skipped as a fallback."""
    z = zipfile.ZipFile(pptx_path)
    names = set(z.namelist())
    slide_xmls = sorted(
        [n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)],
        key=lambda n: int(re.search(r"(\d+)", n.rsplit("/", 1)[-1]).group(1)))
    _PIC_PLACE.clear()
    _PPTX_HIGHLIGHTS.clear()
    per_slide = [_pptx_slide_pics(z, names, sx) for sx in slide_xmls]
    per_hl = [_pptx_highlights(z, sx) for sx in slide_xmls]
    per_text = [_pptx_native_paragraphs(z, sx) for sx in slide_xmls]

    # Topics = native paragraphs that recur across slides (a title slide repeats
    # its topic from the agenda). A slide whose whole native text is one topic is
    # a section header.
    pfreq = {}
    for paras in per_text:
        for p in set(paras):
            pfreq[p] = pfreq.get(p, 0) + 1
    topics = {p for p, c in pfreq.items() if c >= 2 and 2 <= len(p) <= 80
              and not _RE_COMMENTARY.search(p)}
    # Title placeholders are the reliable section signal: every section-title slide
    # uses one, commentary never does. Slide 1 is the deck's cover (deck name/author).
    titles = [_pptx_title_text(z, sx) if i else "" for i, sx in enumerate(slide_xmls)]
    titles = ["" if (t and (_RE_COMMENTARY.search(t) or _RE_NOT_SECTION.match(t))) else t
              for t in titles]
    n_titled = sum(1 for t in titles if t)
    # A deck that titles EVERY slide (a "Title Only" layout throughout) isn't marking
    # sections with them — fall back to the recurring-topic rule there.
    use_titles = 0 < n_titled <= max(8, len(slide_xmls) * 0.35)

    # Chrome images: present on > half the slides (min 5).
    ifreq = {}
    for pics in per_slide:
        for arc in {arc for arc, _ in pics}:
            ifreq[arc] = ifreq.get(arc, 0) + 1
    n = len(slide_xmls)
    chrome = {arc for arc, c in ifreq.items() if c > max(5, n // 2)}

    ordered, extracted = [], {}
    category = ""
    for sid, (pics, paras) in enumerate(zip(per_slide, per_text)):
        full = " ".join(paras).strip()
        if use_titles:
            t = titles[sid]
            if t:
                # a section-title slide ("?????"-style titles start an unnamed section)
                category = t if re.search(r"[A-Za-z]", t) else ""
        elif full in topics:               # (decks without title placeholders)
            category = full
        for pi, (arc, dims) in enumerate(pics):
            if arc in chrome or dims == _PPTX_LOGO_DIMS:
                continue
            if arc not in extracted:
                fp = os.path.join(tmpdir, "%03d_%s"
                                  % (len(extracted), arc.rsplit("/", 1)[-1]))
                with open(fp, "wb") as f:
                    f.write(z.read(arc))
                extracted[arc] = fp
            for hl in per_hl[sid]:
                r = _rect_on_pic(hl, _PIC_PLACE.get((slide_xmls[sid], pi), (None, None)))
                if r:
                    _PPTX_HIGHLIGHTS.setdefault(extracted[arc], []).append(r)
            ordered.append((extracted[arc], category, sid))
    z.close()
    return ordered


# Answer styles seen in the wild (question slides always carry (A)–(E) choices;
# answer slides don't — that's how we tell them apart):
#   "N. The answer is X. <rationale>"   number may be on a nearby/earlier line
#   "N. X <rationale>"                  BRS key; the '.' after the letter is often
#                                        dropped by OCR, so the letter is just a
#                                        standalone A–E token
#   "N. Correct: <rationale> (X)"        letter in trailing parens
_RE_P_ANS = re.compile(r"(?i)\b(?:the|correct) answer is\s*\(?([A-F])\b")
_RE_P_ANS_BRS = re.compile(r"^\s*(\d{1,3})[\.\)]\s+([A-F])(?:[\.\):]\s*|\s+)(\S.*)$")
_RE_P_ANS_COR = re.compile(r"(?i)^\s*(\d{1,3})?[\.\)]?\s*correct\b.*?\(([A-F])\)")
_RE_P_NUM = re.compile(r"^\s*(\d{1,3})[\.\)]\s+(\S.*)$")
_RE_P_STD = re.compile(r"^\s*(\d{1,3})[\.\)]?\s*$")     # a bare number on its own line
_RE_P_CHO = re.compile(r"^\s*\(?([A-Fa-f])[\)\.\:]\s*(\S.*)$")
# A choice letter alone on its own line ("(C)" / "C)" / "C." — text on the next
# line). Requires a bracket/punctuation so a bare graph label ("A", "B") is NOT
# mistaken for a choice.
_RE_P_CHO0 = re.compile(r"^\s*(?:\(([A-Fa-f])\)|([A-Fa-f])[\)\.\:])\s*$")
# "Questions 13-15" panel that shares a figure across a range of questions.
_RE_P_QRANGE = re.compile(
    r"(?i)\bquestions?\s+(\d{1,3})\s*(?:-|–|—|to|thru|through)\s*(\d{1,3})")


def _join(a, b):
    """Join wrapped OCR fragments, healing soft hyphens ('con-' + 'centration'
    → 'concentration') from line-break hyphenation."""
    a = a.rstrip()
    b = b.strip()
    if not a:
        return b
    if not b:
        return a
    if a.endswith("-") and len(a) >= 2 and a[-2].isalpha() and b[:1].islower():
        return a[:-1] + b
    return a + " " + b


def _merge_bare_numbers(lines):
    """Fold a lone question number onto the following line ('4' + 'A chronic…'
    → '4. A chronic…') so a numbered stem is recognised even when OCR puts the
    number on its own line."""
    out, i, n = [], 0, len(lines)
    while i < n:
        m = _RE_P_STD.match(lines[i])
        prev = out[-1] if out else None
        # Only fold a *question* number: not part of a run of numbers (a data
        # table), and only onto a *stem-like* next line — a real stem is a long
        # sentence (≥3 words), so a lone graph axis label ("60" + "R" / "log dose")
        # is never turned into a bogus "60. R" question that steals the choices.
        if (m and i + 1 < n and not _RE_P_STD.match(lines[i + 1])
                and not _RE_P_CHO.match(lines[i + 1])
                and (prev is None or not _RE_P_STD.match(prev))
                and len(lines[i + 1].split()) >= 3
                and int(m.group(1)) <= 60):
            out.append("%s. %s" % (m.group(1), lines[i + 1].strip()))
            i += 2
        else:
            out.append(lines[i])
            i += 1
    return out


def _choice_letter(l):
    """Uppercase letter (A–F) if `l` is an answer-choice marker ('(A) x', 'A) x',
    'A.', or a lone '(A)'), else None."""
    m = _RE_P_CHO.match(l)
    if m:
        return m.group(1).upper()
    m0 = _RE_P_CHO0.match(l)
    if m0:
        return (m0.group(1) or m0.group(2)).upper()
    return None


# A section header between question groups on one page ("Board-style Questions",
# "Review Questions") — short, no sentence punctuation, ends in "Question(s)".
_RE_P_SECTION = re.compile(r"(?i)^\s*[A-Za-z][\w\s/&-]{0,40}\bquestions?\s*$")


def _is_case_break(l):
    """True for a line that opens a new question group — a shared-case lead-in
    ("Questions 11 through 13 are based on…") or a section header — so the text
    that follows is never glued onto the previous question's last choice."""
    if _RE_P_SECTION.match(l) and len(l.split()) <= 5:
        return True
    return bool(re.match(r"(?i)^\s*(?:for\s+)?questions?\s+\d", l)
                and _RE_P_QRANGE.search(l))


def _split_question_segments(lines):
    """Split a slide's lines into one segment per question. A new question begins
    at a numbered stem ('N. …') OR — for slides whose question numbers OCR dropped
    or garbled (blue-label numbers, faint digits) — at an '(A)' choice that
    restarts the letter run while the current segment already holds ≥2 choices
    (that new question's stem is the trailing non-choice lines before the '(A)')."""
    segs, cur = [], []
    for l in lines:
        if _RE_P_NUM.match(l) or _is_case_break(l):
            if cur:
                segs.append(cur)
            cur = [l]
            continue
        if _choice_letter(l) == "A" and sum(
                1 for x in cur if _choice_letter(x) is not None) >= 2:
            j = len(cur)                    # peel trailing stem lines off `cur`
            while j > 0 and _choice_letter(cur[j - 1]) is None:
                j -= 1
            head, stem_lines = cur[:j], cur[j:]
            if head:
                segs.append(head)
            cur = stem_lines + [l]
            continue
        cur.append(l)
    if cur:
        segs.append(cur)
    return segs


def _extract_questions(lines):
    """Questions on a slide: a stem followed by A→B→C… choices. Multiple questions
    per slide split at each numbered stem, or (when OCR loses the number) at the
    next question's '(A)'. Kept only if a stem accumulates ≥2 sequential choices —
    which is also what marks a slide as a *question* slide (answer slides carry no
    parenthesised choices). `_num` is None when the number couldn't be read; the
    caller fills it in sequence within the section."""
    lines = _merge_bare_numbers(lines)
    # A matching set ("An answer may be used once, more than once, or not at
    # all"): several numbered stems share ONE lettered list printed after them,
    # so a stem with no choices of its own borrows the next question's list.
    matching = bool(re.search(r"(?i)more\s+than\s+once|once,?\s+or\s+not\s+at\s+all",
                              " ".join(lines)))
    shared = []             # choiceless numbered stems waiting for a shared list
    out = []
    for seg in _split_question_segments(lines):
        if not seg:
            continue
        m = _RE_P_NUM.match(seg[0])
        num = int(m.group(1)) if m else None
        stem0 = m.group(2) if m else seg[0]
        q = {"_num": num, "stem": re.sub(r"^[\s.·•]+", "", stem0).strip(),
             "choices": [], "answer": None, "explanation": "", "lecture": "",
             "objective": "", "tags": [], "source": "bank"}
        field = "stem"
        for l in seg[1:]:
            want = chr(65 + len(q["choices"]))
            # Only parenthesised/dotted "(A)"/"A." choices — NOT bare "A text",
            # which on answer slides is the per-distractor explanation ("A …", "B
            # …") and would make an answer slide look like a question.
            cm = _RE_P_CHO.match(l)
            c0 = _RE_P_CHO0.match(l)
            c0_letter = (c0.group(1) or c0.group(2)) if c0 else None
            if cm and cm.group(1).upper() == want and len(q["choices"]) < 6:
                q["choices"].append(cm.group(2).strip())
                field = "choice"
            elif c0_letter and c0_letter.upper() == want and len(q["choices"]) < 6:
                q["choices"].append("")     # letter alone; text is on next line(s)
                field = "choice"
            elif (field == "choice" and len(q["choices"]) < 6
                  and re.match(r"^%s\s+[A-Z]" % want, l) and len(l.split()) <= 6):
                # OCR sometimes drops a choice letter's delimiter ("C Potency" for
                # "C. Potency"). Accept it ONLY when it's the expected next letter
                # and short — so a long answer-slide distractor line never matches.
                q["choices"].append(l.split(None, 1)[1].strip())
                field = "choice"
            elif field == "choice" and q["choices"]:
                q["choices"][-1] = _join(q["choices"][-1], l)
            elif field == "stem":
                q["stem"] = _join(q["stem"], l)
        q["choices"] = [c.strip() for c in q["choices"]]
        if matching and num is not None and not q["choices"] and q["stem"]:
            if shared and shared[-1]["_num"] != num - 1:
                shared = []
            shared.append(q)
            continue
        if (len(q["choices"]) >= 2 and all(q["choices"])
                and not _looks_like_answer_text(q["stem"])):
            if shared and num is not None and shared[-1]["_num"] == num - 1:
                for sq in shared:
                    sq["choices"] = list(q["choices"])
                    out.append(sq)
            out.append(q)
        shared = []
    return out


# A per-distractor explanation line on an answer slide: a bare letter then a
# capitalised word ("A Intrinsic activity refers to…"). Questions use "A." with a
# delimiter, so these only appear on answer/explanation slides.
_RE_P_DISTRACT = re.compile(r"^\s*([A-F])\s+[A-Z]")
# "N. X <rationale>" answer line where X is the answer letter right after the
# number — tolerating OCR that mashes it into the next word ("2. CA peculiar…" =
# answer C). X must not be the start of a lowercase word ("2. Beta…" ≠ answer B).
_RE_P_ANS_EXPL = re.compile(r"^\s*(\d{1,3})[\.\)]\s+([A-F])(?![a-z])")
# A "distractors defer to the answer" line: "A-E See correct answer explanation" /
# "A, B, D, E See correct answer explanation" — marks an explanation slide.
_RE_P_SEE_EXPL = re.compile(r"(?i)see\s+(?:the\s+)?(?:correct\s+)?answer\s+explanation"
                            r"|see\s+correct\s+answer")


def _merge_answer_wrap(lines):
    """OCR often wraps 'The answer is X' across a line break ('… The answer' +
    'is B'). Join a line to the next while it dangles mid-phrase so the answer
    marker is detectable."""
    out, i, n = [], 0, len(lines)
    while i < n:
        cur = lines[i]
        while i + 1 < n and re.search(r"(?i)\bthe answer(?:\s+is)?\s*$", cur):
            cur = cur + " " + lines[i + 1]
            i += 1
        out.append(cur)
        i += 1
    return out


def _looks_like_answer_text(s):
    """True if `s` is answer-key prose, not a question stem — a distractor
    reference ("(choice E)"), the 'N. Correct: … (X)' key, or 'the answer is X'.
    Used to keep answer content from being mis-parsed as a question."""
    s = s or ""
    return bool(re.search(r"(?i)\(choices?\s+[A-F]\b", s)
                or _RE_P_ANS_COR.match(s)
                or re.search(r"(?i)\bthe answer is\s+[A-F]\b", s))


def _match_choice_to_rationale(choices, rat):
    """Which choice does this answer's rationale describe? These answer keys open
    by restating the correct choice ("… Scar formation. A large infarct …"), so a
    choice's text appears at the start of the rationale. Returns (index, confidence
    0-1). Used to verify/repair a positional answer binding without guessing —
    when nothing matches (the rationale is about a different question) confidence
    is low and the caller leaves the question unmatched."""
    def norm(s):
        return re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())
    rn = re.sub(r"\s+", " ", norm(rat)).strip()
    head = rn[:120]
    head_tokens = set(rn.split()[:24])
    best_i, best = -1, 0.0
    for i, c in enumerate(choices):
        cn = re.sub(r"\s+", " ", norm(c)).strip()
        if not cn:
            continue
        score = 0.0
        key = cn[:28]                       # verbatim restatement at the head
        if len(key) >= 6 and key in head:
            score = 0.9
        ctoks = [t for t in cn.split() if len(t) > 3]   # content-word overlap
        if ctoks:
            hits = sum(1 for t in ctoks if t in head_tokens)
            if hits >= 2:
                score = max(score, hits / len(ctoks))
        if score > best:
            best, best_i = score, i
    return best_i, best


_OVERLAP_STOP = frozenset(
    "which would following these their there about other being because after "
    "before where while could should most least none also than that this with "
    "from have been into only more such they them then when were will what your "
    "each both between during".split())


def _rationale_overlap(q, rat):
    """How many distinct content words a rationale shares with a question's stem
    and choices (a related answer shares several; another chapter's shares ~0-3)."""
    def toks(s):
        return {t for t in re.findall(r"[a-z0-9]+", (s or "").lower())
                if len(t) > 3 and t not in _OVERLAP_STOP}
    return len(toks(rat) & toks(q["stem"] + " " + " ".join(q["choices"])))


def _is_expl_answer_slide(lines):
    """An 'explanation' answer slide: 'N. <answer letter> <rationale>' (the answer
    is the first char after the number), confirmed by either ≥2 per-distractor
    lines ('A …', 'B …') or a 'See correct answer explanation' deferral line."""
    if not any(_RE_P_ANS_EXPL.match(l) for l in lines):
        return False
    return (sum(1 for l in lines if _RE_P_DISTRACT.match(l)) >= 2
            or any(_RE_P_SEE_EXPL.search(l) for l in lines))


def _extract_answers(lines):
    """Answers on an answer slide → [(num_or_None, letter, rationale)]. Handles
    'The answer is X' (even wrapped across lines), BRS 'N. X <rationale>', 'N.
    Correct: … (X)', the 'N. X <rationale>' explanation format (answer = first
    char after the number, possibly OCR-mashed into the word), and several answers
    on one slide (a repeated key panel). A numberless 'The answer is X' recovers
    its number from the nearest preceding numbered line."""
    lines = _merge_answer_wrap(lines)
    marks = []                          # (i, num_or_None, letter, rat_start, explicit)
    for i, l in enumerate(lines):
        mc = _RE_P_ANS_COR.match(l)
        if mc:
            num = int(mc.group(1)) if mc.group(1) else None
            marks.append((i, num, mc.group(2).upper(), mc.end(), num is not None))
            continue
        mb = _RE_P_ANS_BRS.match(l)
        if mb:
            marks.append((i, int(mb.group(1)), mb.group(2).upper(), mb.start(3), True))
            continue
        m1 = _RE_P_ANS.search(l)
        if m1:
            num = None
            for j in range(i, -1, -1):
                mm = _RE_P_NUM.match(lines[j]) or _RE_P_STD.match(lines[j])
                if mm and int(mm.group(1)) <= 60:   # skip page numbers ("102
                    num = int(mm.group(1))          # Chapter 12") — Q numbers are
                    break                           # small and reset per section
            marks.append((i, num, m1.group(1).upper(), m1.end(), False))
    # Fallback: an explanation slide ("N. X rationale" + distractor lines) whose
    # answer letter the standard patterns missed (OCR mashed it into the word).
    if not marks and _is_expl_answer_slide(lines):
        for i, l in enumerate(lines):
            me = _RE_P_ANS_EXPL.match(l)
            if me:
                marks.append((i, int(me.group(1)), me.group(2).upper(), me.end(), True))
    # A numberless "The answer is X" (BRS batches several answers on one slide and
    # only numbers the first) recovers its number from the nearest number above —
    # which is the *previous* answer's, giving a duplicate. Bump it past the last.
    last_num = 0
    for k, (i, num, letter, pos, explicit) in enumerate(marks):
        if explicit and num is not None:
            last_num = num
        elif num is not None:
            if num <= last_num:
                num = last_num + 1
            last_num = num
            marks[k] = (i, num, letter, pos, explicit)
    out = []
    for k, (i, num, letter, pos, explicit) in enumerate(marks):
        end = marks[k + 1][0] if k + 1 < len(marks) else len(lines)
        rat = lines[i][pos:].lstrip(" .:-)")
        for l in lines[i + 1:end]:
            rat = _join(rat, l)
        out.append((num, letter, rat.strip()))
    return out


def _has_answers(lines):
    lines = _merge_answer_wrap(lines)
    if any(_RE_P_ANS.search(l) or _RE_P_ANS_BRS.match(l) or _RE_P_ANS_COR.match(l)
           for l in lines):
        return True
    return _is_expl_answer_slide(lines)


# A question has an EMBEDDED figure only if its stem actually references an
# accompanying figure — phrases, not bare words ("dose-response curve" in a
# choice must NOT trigger this).
# Nouns that name an embedded figure/image in a question stem (histology/path
# banks lean on "illustration"/"image"/"photomicrograph", not just "figure").
_FIG_NOUN = (r"graph|figure|table|diagram|chart|histogram|tracing|curves?|"
             r"illustration|image|photo(?:graph|micrograph)?|micrograph|"
             r"section|specimen|slide|smear|biopsy")
_FIG_KW = re.compile(
    r"(?i)"
    r"\b(?:" + _FIG_NOUN + r")\s+(?:below|above)\b"   # "graph below", "image above"
    r"|\bfollowing\s+(?:" + _FIG_NOUN + r")\b"        # "following table/illustration"
    r"|\bshown\s+(?:below|above|in the\b)"            # "shown below", "shown in the"
    r"|\b(?:depicted|illustrated)\b"
    r"|\b(?:" + _FIG_NOUN + r")\s+(?:shows?|depicts?|demonstrates?)\b"  # "illustration shows"
    r"|\bcurves?\s+in\s+the\s+(?:graph|figure)\b"     # "curves in the graph"
    r"|\bin\s+the\s+(?:" + _FIG_NOUN + r")\b")        # "in the illustration/image"


def _looks_like_prose(lines):
    """True if `lines` read as sentence text (a question-stem fragment) rather
    than a figure's scattered labels — used to tell a stem that was split across
    two images apart from an actual graph/table screenshot."""
    body = [l for l in lines if not _RE_P_STD.match(l)]
    words = sum(len(l.split()) for l in body)
    return words >= 12 and words >= 4 * max(1, len(body))


def _shared_cases(lines):
    """Every '(For) Questions X-Y refer to / are based on the following case: …'
    lead-in on a slide (a clinical vignette shared by a range of questions; a
    textbook page can carry two). The lead-in may wrap mid-word ("fol-" /
    "lowing case:"). Returns [(lo, hi, case_text), …]."""
    out = []
    for i, l in enumerate(lines):
        m = _RE_P_QRANGE.search(l)
        if not m:
            continue
        # the lead-in runs to its colon, at most two wrapped lines further
        lead, k = l, i
        while (":" not in lead and k + 1 < len(lines) and k < i + 2
               and not _RE_P_NUM.match(lines[k + 1])
               and (lead.endswith("-") or ":" in lines[k + 1][:40])):
            k += 1
            lead = _join(lead, lines[k])
        if not re.search(r"(?i)refer|following|based\s+on|case|patient|scenario", lead):
            continue
        # A figure range ("refer to the following graph/diagram") is not a case.
        if re.search(r"(?i)graph|diagram|figure|table|chart|curve|tracing", lead):
            continue
        lo, hi = int(m.group(1)), int(m.group(2))
        if not (0 < lo <= hi <= lo + 20):
            continue
        # text after the lead-in's colon on its own last line is case text too
        tail = lead.split(":", 1)[1].strip() if ":" in lead else ""
        buf = [tail] if tail else []
        for nx in lines[k + 1:]:            # case text up to the first question
            if _RE_P_NUM.match(nx) or _choice_letter(nx) or _is_case_break(nx):
                break
            buf.append(nx)
        # Only a genuine prose vignette — not a figure's scattered labels.
        if not _looks_like_prose(buf):
            continue
        text = ""
        for b in buf:
            text = _join(text, b)
        text = text.strip()
        if text:
            out.append((lo, hi, text))
    return out


def _continues_choices(q, lines):
    """True if `lines` begin with the next expected choice letter of `q` — i.e.
    they're the tail of a choice list that spilled onto the next image."""
    for l in lines:
        cl = _choice_letter(l)
        if cl is not None:
            return cl == chr(65 + len(q["choices"]))
        if l.strip():
            return False                    # real text before any choice → not a tail
    return False


def _append_choices(q, lines):
    """Append continuation choices (a choice list split across two images)."""
    for l in lines:
        want = chr(65 + len(q["choices"]))
        cm = _RE_P_CHO.match(l)
        c0 = _RE_P_CHO0.match(l)
        c0l = (c0.group(1) or c0.group(2)) if c0 else None
        if cm and cm.group(1).upper() == want and len(q["choices"]) < 6:
            q["choices"].append(cm.group(2).strip())
        elif c0l and c0l.upper() == want and len(q["choices"]) < 6:
            q["choices"].append("")
        elif q["choices"]:
            q["choices"][-1] = _join(q["choices"][-1], l)


_RE_PLOIDY = re.compile(r"(?<![A-Za-z0-9])[24]N(?![A-Za-z0-9])")
_RE_PLOIDY_1 = re.compile(r"(?<![A-Za-z0-9])[Il]N(?![A-Za-z0-9])")
_RE_PLOIDY_DNA = re.compile(r"\bDNA\b[^.]{0,20}?(?<![A-Za-z0-9])[Il]N(?![A-Za-z0-9])")


def _fix_ploidy(q):
    """OCR reads DNA content '1N' as 'IN'/'lN'. Repair it only in a question that
    also speaks of 2N/4N, or right after "DNA" ("amount of DNA to IN") — where a
    standalone capital 'IN' can't be the word."""
    texts = [q.get("stem", ""), q.get("explanation", "")] + list(q.get("choices") or [])
    if not any(_RE_PLOIDY.search(t or "") or _RE_PLOIDY_DNA.search(t or "")
               for t in texts):
        return
    q["stem"] = _RE_PLOIDY_1.sub("1N", q.get("stem", ""))
    q["explanation"] = _RE_PLOIDY_1.sub("1N", q.get("explanation", ""))
    q["choices"] = [_RE_PLOIDY_1.sub("1N", c) for c in q.get("choices") or []]


# OCR reads a capital T as "I" (or "l") in "T cells". "I cells" is never meant — except
# I-cell disease (mucolipidosis II), which is left alone.
_RE_T_CELL = re.compile(
    r"(?<![A-Za-z0-9])[Il](?=[-\u2010\u2011 ]?(?:cells?\b(?![-\u2010\u2011 ]?disease)"
    r"|lymphocytes?\b|helper\b|regs?\b|regulatory\b))")
_RE_T_HELPER = re.compile(r"(?<![A-Za-z0-9])[Il]h(?=(?:1|2|17|22|9)\b|FH\b|fh\b)")


def _fix_t_cells(line: str) -> str:
    if not line or ("ell" not in line and "ymph" not in line and "elper" not in line
                    and "reg" not in line and "h" not in line):
        return line
    return _RE_T_HELPER.sub("Th", _RE_T_CELL.sub("T", line))


# Vision reads the "4" of spinal level L4 (also C4/T4) as "A": "LA", "LA-5", "L2 to LA".
# "LA" is also left atrium, so this fires only on a slide that is plainly about spinal
# levels (another level like L5/S1/C7, or nerve-root vocabulary).
_RE_SPINAL_CTX = re.compile(
    r"(?i)(?<![A-Za-z0-9])[CTLS][1-9](?![0-9])|\b(?:spinal|ramus|rami|dermatome|myotome|"
    r"nerve roots?|vertebra\w*|intervertebral|disc|disk|lumbar|cervical|thoracic|sacral|"
    r"plexus|herniat\w*|radicul\w*|reflex)\b")
_RE_SPINAL_A = re.compile(r"(?<![A-Za-z0-9])([CTL])A(?![A-Za-z0-9])")


def _fix_spinal_lines(lines):
    if not lines or not any(_RE_SPINAL_A.search(l) for l in lines):
        return lines
    txt = " ".join(_RE_SPINAL_A.sub("", l) for l in lines)
    if not _RE_SPINAL_CTX.search(txt):
        return lines
    return [_RE_SPINAL_A.sub(r"\g<1>4", l) for l in lines]


# A radio button before a choice reads as "O A) …" / "OB) …" / "0 C) …" (exam-software
# screenshots) — drop it so the choice letter leads the line.
_RE_RADIO = re.compile(r"^\s*[O0o○◯◦●•·›»©®@Qq]\s?[LlI|]?(?=\(?[A-F][\)\.:](?:\s|$))")


# Exam-software screenshots (NBME/UWorld-style "Item: 2 of 48" screens, Medbullets-
# style "QID: 442" cards) carry UI around the question: toolbar words, the left
# question-number sidebar ("10", "• 13"), "Review Topic" links. Recognised by
# their markers and stripped so the question parses like a plain slide.
_RE_EXAM_MARK = re.compile(r"(?i)^\s*(?:item:?\s*\d+\s+of\s+\d+|[QD]ID:?\s*\d+)")
_RE_EXAM_UI = re.compile(
    r"(?i)^\s*(?:[•·O0o©®@]?\s*\d{1,3}|[•·]|[A-Z]{1,4}(?:\s+[A-Z])?|p?\s*mark|previous|next|"
    r"lab values|notes|calculator|explanations?|(?:[SO]\s+)?(?:O\s*)?lock|suspend|pause|end\s*block|review topic|figures?:.*|[QD]ID:?.*|"
    r"item:?\s*\d+\s+of\s+\d+|.*\block\s+suspend\b.*)\s*$")
# (sidebar numbers only after a space — "IL-1"/"IL-6" keep theirs)
_RE_EXAM_TAIL = re.compile(r"(?:\s+[•·]?\s*\d{1,2}\b)+\s*$|\s+Explanations\b.*$")
_RE_EXAM_FOOT = re.compile(r"(?i)\s*(?:\b[SO]\s+)*(?:\bO?\s*Lock\s+)?Suspend\s+Pause\s+End\s+Block.*$")
_RE_NUM_CHOICE = re.compile(r"^\s*([1-6])\.\s*[•·O0o©®@]?\s+(\S.*)$")


def _clean_exam_ui(lines):
    if not any(_RE_EXAM_MARK.match(l) for l in lines):
        return lines
    item_screen = any(re.match(r"(?i)^\s*item:?\s*\d", l) for l in lines)
    out = []
    for l in lines:
        l = _RE_EXAM_FOOT.sub("", l)
        if _RE_EXAM_UI.match(l):
            continue
        # "(M1.IM.21) A 55-year-old…" / "11.PA.66) A 3-year-old…" — the card's id
        l = re.sub(r"^\s*\(?[A-Z0-9]{1,3}\.[A-Z]{2}\.\d+\)\s*", "", l)
        # a choice line's stray sidebar numbers ("C. Ketogenic diet • 14")
        if item_screen and _RE_P_CHO.match(_RE_RADIO.sub("", l)):
            l = _RE_EXAM_TAIL.sub("", l)
        else:
            l = re.sub(r"\s*[•·]\s*Review Topic\s*$", "", l)
        if l.strip():
            out.append(l)
    # Numbered choices "1. • Natural killer cells" … → "A) …" (only a 1,2,3… run)
    nums = [i for i, l in enumerate(out) if _RE_NUM_CHOICE.match(l)]
    run = []
    for i in nums:
        if int(_RE_NUM_CHOICE.match(out[i]).group(1)) == len(run) + 1:
            run.append(i)
    if len(run) >= 2:
        for k, i in enumerate(run):
            out[i] = "%s) %s" % (chr(65 + k), _RE_NUM_CHOICE.match(out[i]).group(2))
    return out


def _merge_split_slides(blocks):
    """One question as TWO screenshots on a slide: the stem (often with a figure or
    table) and, below it, the choices — the highlighted one. Read them as one image:
    the stem's lines first. The stem image is remembered as the question's prefix."""
    out = []
    for b in blocks:
        p, lines, c, sid = b
        if (out and out[-1][3] == sid and p in _PPTX_HIGHLIGHTS
                and out[-1][0] not in _PPTX_HIGHLIGHTS and lines
                and (_RE_P_CHO.match(lines[0]) or _RE_P_CHO0.match(lines[0]))
                and not _extract_questions(out[-1][1])):
            prev = out.pop()
            _SPLIT_PREFIX[p] = prev[0]
            out.append((p, list(prev[1]) + list(lines), c, sid))
        else:
            out.append(b)
    return out


_SPLIT_PREFIX = {}       # choices image → the stem image merged in front of it


def _parse_ocr_blocks(blocks):
    """blocks = [(path, [lines], category, slide_id), …] in slide order →
    (questions, n_detected). A slide that yields questions (stem + ≥2 choices) is
    a question slide; if it states answers it's an answer slide; anything else on
    a slide (a graph/table/photo screenshot) is a *figure*. Answers bind to
    questions **within the same section** (numbers reset per section and some keys
    are numberless, so global matching is unsafe). Figures on a question's slide
    are attached to that question; a question whose text references a figure but
    has no separate figure image keeps its own screenshot (embedded graph/table)."""
    blocks = [(p, [_RE_RADIO.sub("", _fix_t_cells(l)) for l in _clean_exam_ui(lines)], c, sid)
              for p, lines, c, sid in blocks]
    _SPLIT_PREFIX.clear()
    blocks = _merge_split_slides(blocks)
    questions = []          # every question (with choices), in slide order
    answers = []            # (n_seen_before, num, letter, rat, category)
    slide_figs = {}         # slide_id → [figure image paths]
    range_figs = []         # (category, lo, hi, [paths]) — a shared-figure panel
    range_cases = {}        # (category, lo, hi) → case text shared by a range
    sec_last = {}           # category → last question number seen/assigned
    seen_stems = set()
    pending = None          # (prefix_text, prefix_num) — a stem fragment (a
                            # question whose opening text is on the previous image)
    last_q = None           # most recent question (for choices split across images)
    last_q_sid = None
    prev_img = None         # (sid, lines, answers-before, answers-after) of the last
                            # non-question image — to recover a misfiled stem opening
    for path, raw, category, sid in blocks:
        lines = [l.strip() for l in raw if l.strip()]
        n_ans_before = len(answers)
        # A shared clinical vignette ("Questions 26-28 refer to the following
        # case: …") can appear on its own panel or inline above the first
        # question — record it either way so it prepends to that whole range.
        cases = _shared_cases(lines)
        for lo, hi, text in cases:          # applies from this slide onward
            range_cases.setdefault((category, lo, hi), (len(questions), text))
        case = cases[0] if cases else None
        qs = _extract_questions(lines)
        if qs:                              # → a question slide
            for n, q in enumerate(qs):
                # Include the number and the choices: consecutive figure questions
                # can share an identical figure-description lead-in ("The figure
                # below depicts…") yet be different questions — dedup only true
                # repeats (same number, stem AND choices), not those.
                key = (category, q.get("_num"), q["stem"][:80].lower(),
                       tuple(c[:20].lower() for c in q["choices"]))
                if key in seen_stems:       # skip a repeated question panel
                    continue
                seen_stems.add(key)
                if n == 0 and pending and path in _PPTX_HIGHLIGHTS:
                    pending = None          # a highlight-reveal slide holds its whole stem
                if n == 0 and path in _SPLIT_PREFIX:
                    q["_slide_prefix"] = [_SPLIT_PREFIX[path]]
                if n == 0 and pending:      # opening text was on the prior image
                    q["stem"] = _join(pending[0], q["stem"])
                    if q["_num"] is None:
                        q["_num"] = pending[1]
                    q["_slide_prefix"] = list(pending[2])   # stitched above the slide
                elif (n == 0 and q["_num"] is None and q["stem"][:1].islower()
                      and prev_img and prev_img[0] == sid):
                    # A numberless stem opening mid-sentence ("and muscle weakness…")
                    # continues the previous image on this slide — even when that
                    # image was misfiled (its "33. A 4-month-old…" reads like a
                    # "N. X rationale" key). Take its text + number, and withdraw
                    # any answers it was credited with.
                    pl = prev_img[1]
                    mnum = _RE_P_NUM.match(pl[0]) if pl else None
                    head = ""
                    for l in ([mnum.group(2)] + pl[1:]) if mnum else pl:
                        head = _join(head, l)
                    if head and _looks_like_prose(pl):
                        q["stem"] = _join(head, q["stem"])
                        if mnum:
                            q["_num"] = int(mnum.group(1))
                        q["_slide_prefix"] = [prev_img[4]]
                        del answers[prev_img[2]:prev_img[3]]
                        figs = slide_figs.get(sid, [])
                        if prev_img[4] in figs:     # …or filed as a figure
                            figs.remove(prev_img[4])
                # OCR may drop a question's number (blue label / faint digit); fill
                # it in sequence within the section so its answer still binds.
                if q["_num"] is None:
                    q["_num"] = sec_last.get(category, 0) + 1
                sec_last[category] = q["_num"]
                q["lecture"] = category or ""
                q["_cat"] = category
                q["_slide"] = sid
                q["_src"] = path
                questions.append(q)
                last_q, last_q_sid = q, sid
            pending = None
        elif last_q is not None and sid == last_q_sid \
                and _continues_choices(last_q, lines):
            _append_choices(last_q, lines)  # choice list spilled onto next image
            pending = None
        elif _has_answers(lines):           # → an answer slide
            pending = None
            for num, letter, rat in _extract_answers(lines):
                # keep `path` = the answer/explanation slide image, to attach later
                answers.append((len(questions), num, letter, rat, category, path))
        elif case:                          # a pure shared-case / range panel
            for l in lines:                 # may also be a shared *figure* range
                mr = _RE_P_QRANGE.search(l)
                if mr and re.search(r"(?i)graph|figure|table|diagram|chart|below", l):
                    lo, hi = int(mr.group(1)), int(mr.group(2))
                    if 0 < lo <= hi <= lo + 20:
                        range_figs.append((category, lo, hi, [path]))
        elif _looks_like_prose(lines) and not _looks_like_answer_text(" ".join(lines)):
            # → a stem fragment (not a figure): the opening of the next question,
            # whose choices are on the following image. Require it to START like a
            # real stem (number or a capital letter) — a fragment beginning
            # mid-sentence/lowercase is an answer-rationale continuation
            # ("elastic fibers … are produced by fibroblasts"), not a question, and
            # must NOT be carried onto the next question.
            nums = [l for l in lines if _RE_P_STD.match(l)]
            pnum = int(_RE_P_STD.match(nums[0]).group(1)) if nums else None
            body = " ".join(l for l in lines if not _RE_P_STD.match(l)).strip()
            if path in _PPTX_HIGHLIGHTS:
                # a highlight-reveal slide is a whole question on its own (its choices
                # just didn't read) — never glue it onto the next slide's question
                pending = None
            elif body[:1].isupper() or body[:1].isdigit():
                pending = (_join(pending[0], body) if pending else body,
                           (pending[1] if pending and pending[1] else pnum),
                           (pending[2] if pending else []) + [path])
            else:
                pending = None              # rationale continuation → drop
        else:                               # → a figure/other image
            pending = None
            slide_figs.setdefault(sid, []).append(path)
            # A "Questions 13-15" panel: one figure shared by a range of questions
            # that live on *later* slides. Record the range so it attaches to them.
            for l in lines:
                mr = _RE_P_QRANGE.search(l)
                if mr:
                    lo, hi = int(mr.group(1)), int(mr.group(2))
                    if 0 < lo <= hi <= lo + 20:
                        range_figs.append((category, lo, hi, [path]))
        prev_img = None if qs else (sid, lines, n_ans_before, len(answers), path)

    for pos, num, letter, rat, category, ans_path in answers:
        pool = [q for q in questions[:pos]
                if q["_cat"] == category and q["answer"] is None]
        target = idx = None
        if num is not None:                 # pass 1: bind by question number
            for q in reversed(pool):
                if q["_num"] == num:
                    target, idx = q, ord(letter) - 65
                    break
            # A number match far back in the deck (another chapter reusing "7.")
            # must also agree on content — a deck that omits a set's answers would
            # otherwise hand it an unrelated chapter's key. Unverified → unanswered.
            if target is not None:
                back = pos - next(k for k, qq in enumerate(questions) if qq is target)
                if back > 6 and _match_choice_to_rationale(target["choices"], rat)[1] < 0.7 \
                        and _rationale_overlap(target, rat) < 5:
                    target = idx = None
        if target is None and pool:
            # pass 2: no number match. Verify against the most-recent open question
            # by matching the answer's rationale text to one of its choices — the
            # rationale restates the correct choice ("… Fibronectin forms tracks…").
            # This recovers answers whose number was garbled/misaligned WITHOUT
            # guessing: bind to the text-matched choice (self-correcting the letter),
            # or, only for a numberless answer, fall back to the stated letter.
            cand = pool[-1]
            mi, conf = _match_choice_to_rationale(cand["choices"], rat)
            if conf >= 0.7:
                target, idx = cand, mi
            elif num is None:
                target, idx = cand, ord(letter) - 65

        if target is not None and idx is not None and 0 <= idx < len(target["choices"]):
            target["answer"] = idx
            target["explanation"] = rat
            if ans_path:
                target["_ans_slide_src"] = ans_path   # explanation/answer slide image

    # Attach figures: a separate figure image on the question's slide, a shared
    # "Questions X-Y" figure panel (on an earlier slide), or (for an embedded
    # graph/table) the question's own screenshot when it names a figure.
    for q in questions:
        figs = list(slide_figs.get(q["_slide"], []))
        shared = [p for cat, lo, hi, ps in range_figs
                  if cat == q["_cat"] and lo <= (q["_num"] or -1) <= hi for p in ps]
        if figs:                            # separate figure image(s) on the slide
            q["_media_paths"] = list(dict.fromkeys(figs))
        elif shared:                        # figure shared across a question range
            q["_media_paths"] = list(dict.fromkeys(shared))
        elif _FIG_KW.search(q["stem"]):        # figure referenced in the stem
            # Embedded figure: the graph/table is baked into the question
            # screenshot, so OCR dragged its labels/cells into the stem. Show the
            # screenshot itself and render image-only (drop the garbled stem text).
            # a stem that began on earlier screenshot(s) shows them all, in order
            q["_media_paths"] = list(q.get("_slide_prefix") or []) + [q["_src"]]
            q["figure_only"] = True

    # Prepend a shared clinical vignette to the questions of its range that
    # FOLLOW it — once each, stopping when the numbering leaves the range (a later
    # chapter reusing the same numbers is a different case).
    for (cat, lo, hi), (start, text) in range_cases.items():
        done = set()
        for q in questions[start:]:
            if q["_cat"] != cat:
                continue
            n = q["_num"] or -1
            if not (lo <= n <= hi) or n in done:
                if done:
                    break
                continue
            q["stem"] = _join(text, q["stem"])
            done.add(n)

    # Highlight-reveal banks: no answer key, the right choice is covered by an
    # animated box on the question's own screenshot. Bind the choice under the box;
    # the slide right after (its explanation) becomes the answer slide.
    # The box beats a text-parsed key: an explanation slide can read like "N. X …"
    # and bind the wrong letter.
    for q in questions:
        idx = _highlighted_choice(q, _PPTX_HIGHLIGHTS.get(q.get("_src"), []),
                                  _OCR_BOXES.get(q.get("_src"), []))
        if idx is None:
            continue
        if q["answer"] is not None and q["answer"] != idx:
            q["explanation"] = ""           # that key's rationale was for another choice
            q.pop("_ans_slide_src", None)
        q["answer"] = idx
        nxt = slide_figs.get(q["_slide"] + 1)
        if nxt and not q.get("_ans_slide_src"):
            q["_ans_slide_src"] = nxt[0]

    for q in questions:
        _fix_ploidy(q)

    good, incomplete = [], []
    for q in questions:
        src = q.get("_src")
        if src:
            q["_slide_src"] = src          # keep the source slide for later viewing/editing
        sn = q.get("_slide")
        if sn is not None:
            q["slide_no"] = sn + 1         # 1-based slide number for easy reference
        for k in ("_num", "_cat", "_slide", "_src"):
            q.pop(k, None)
        if q["stem"] and len(q["choices"]) >= 2 and q["answer"] is not None:
            q["id"] = "q%d" % (len(good) + 1)
            good.append(q)
            continue
        # Detected but didn't fully resolve. Keep it aside (flagged) so it can be
        # imported as an *incomplete* card for diagnosis instead of vanishing.
        reasons = []
        if not q["stem"]:
            reasons.append("no stem")
        if len(q["choices"]) < 2:
            reasons.append("only %d choice(s)" % len(q["choices"]))
        if q["answer"] is None:
            reasons.append("no answer matched")
        q["incomplete"] = ", ".join(reasons) or "incomplete"
        if not q.get("_media_paths") and src:   # show the original slide for context
            q["_media_paths"] = [src]
        q["id"] = "x%d" % (len(incomplete) + 1)
        incomplete.append(q)
    return good, len(questions), incomplete


def _highlighted_choice(q, rects, boxes):
    """Index of the choice whose OCR line the highlight box covers most, or None.
    Each OCR line is matched to a choice by its text (or its leading letter); the box
    can straddle two lines, so the one nearest the box's centre wins."""
    if not rects or not boxes or len(q.get("choices") or []) < 2:
        return None
    import difflib

    def norm(t):
        m = _RE_P_CHO.match(_RE_RADIO.sub("", t))
        t = m.group(2) if m else t
        return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()
    choices = [norm(c) for c in q["choices"]]

    def which(t):
        n = norm(t)
        best, score = None, 0.0
        for i, c in enumerate(choices):
            if not c or not n:
                continue
            r = difflib.SequenceMatcher(None, n, c).ratio()
            if n in c or c in n:
                r = max(r, 0.85)
            if r > score:
                best, score = i, r
        if score >= 0.6:
            return best
        m = _RE_P_CHO.match(_RE_RADIO.sub("", t.strip()))
        if m and 0 <= ord(m.group(1).upper()) - 65 < len(choices):
            return ord(m.group(1).upper()) - 65
        return None

    for x0, y0, x1, y1 in rects:
        best, dist = None, 1e9
        cy = (y0 + y1) / 2
        for t, bx0, by0, bx1, by1 in boxes:
            if bx1 <= x0 or bx0 >= x1 or by1 <= by0:
                continue
            if (min(y1, by1) - max(y0, by0)) / (by1 - by0) < 0.3:
                continue
            dd = abs((by0 + by1) / 2 - cy)
            if dd >= dist:
                continue
            i = which(t)
            if i is not None:
                best, dist = i, dd
        if best is not None:
            return best
    return None


def _shrink_image_bytes(path, max_w=1400, quality=80):
    """Downscale (to `max_w` wide) and JPEG-compress an image to bytes, for storing
    lightweight reference slides in a .qb. Returns None on any failure so the caller
    can fall back to the original file."""
    try:
        from aqt.qt import Qt, QImage, QByteArray, QBuffer, QIODevice
        img = QImage(path)
        if img.isNull():
            return None
        if img.width() > max_w:
            img = img.scaledToWidth(
                max_w, Qt.TransformationMode.SmoothTransformation)
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        if not img.save(buf, "JPG", quality):
            return None
        return bytes(ba)
    except Exception as e:
        log("qbank shrink image: %s" % e)
        return None


def _stitch_image_bytes(paths, max_w=1400, quality=80):
    """Stack images top-to-bottom (a question whose stem runs across several
    screenshots on one slide) into one downscaled JPEG, for the reference slide.
    None on any failure — the caller then keeps the last image alone."""
    try:
        from aqt.qt import (Qt, QImage, QPainter, QColor, QByteArray, QBuffer,
                            QIODevice)
        imgs = [QImage(p) for p in paths]
        imgs = [i for i in imgs if not i.isNull()]
        if len(imgs) < 2:
            return None
        w = min(max_w, max(i.width() for i in imgs))
        imgs = [i.scaledToWidth(w, Qt.TransformationMode.SmoothTransformation)
                if i.width() > w else i for i in imgs]
        gap = 12
        out = QImage(w, sum(i.height() for i in imgs) + gap * (len(imgs) - 1),
                     QImage.Format.Format_RGB32)
        out.fill(QColor("white"))
        p = QPainter(out)
        y = 0
        for i in imgs:
            p.drawImage(0, y, i)
            y += i.height() + gap
        p.end()
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        if not out.save(buf, "JPG", quality):
            return None
        return bytes(ba)
    except Exception as e:
        log("qbank stitch image: %s" % e)
        return None


def _write_qb_plain(out_path, base_name, qs):
    """Write a .qb from already-parsed question dicts, copying any attached figure
    images (from each question's `_media_paths`) into media/ and recording their
    names on the question's `media` field."""
    man = {"qb_format": 1, "id": re.sub(r"[^A-Za-z0-9_.-]", "-", base_name).lower(),
           "name": base_name.replace("_", " "), "version": "1", "author": "internal",
           "family": "", "match": "text", "count": len(qs)}
    fields = ("id", "stem", "choices", "answer", "explanation", "lecture",
              "objective", "tags", "source", "media", "slide", "ans_slide",
              "slide_no", "figure_only", "incomplete")
    written = {}            # src temp path → media/<arc name>
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(man, indent=2))
        for q in qs:
            names = []
            for sp in q.get("_media_paths", []):
                if sp not in written:
                    ext = os.path.splitext(sp)[1] or ".png"
                    arc = "m%d%s" % (len(written), ext)
                    try:
                        z.write(sp, "media/" + arc)
                    except OSError:
                        continue
                    written[sp] = arc
                names.append(written[sp])
            if names:
                q["media"] = list(dict.fromkeys(names))
            # The original slide screenshot — stored (not shown on the card) only so
            # it can be viewed/compared when correcting a mis-parsed question. It's a
            # reference image, not study content, so downscale + JPEG-compress it to
            # keep the .qb light (raw slide PNGs would bloat a bank by 10-100×).
            sp = q.get("_slide_src")
            pre = [p for p in q.get("_slide_prefix") or [] if p != sp]
            if sp and pre:
                # the stem began on earlier image(s): show them stacked above
                data = _stitch_image_bytes(pre + [sp])
                key = tuple(pre + [sp])
                if data is not None and key not in written:
                    arc = "s%d.jpg" % len(written)
                    z.writestr("media/" + arc, data)
                    written[key] = arc
                if key in written:
                    q["slide"] = written[key]
                    sp = None               # done — skip the single-image path
            if sp:
                if sp not in written:
                    arc = "s%d.jpg" % len(written)
                    data = _shrink_image_bytes(sp)
                    try:
                        if data is not None:
                            z.writestr("media/" + arc, data)
                        else:
                            arc = "s%d%s" % (len(written),
                                             os.path.splitext(sp)[1] or ".png")
                            z.write(sp, "media/" + arc)   # fallback: store as-is
                        written[sp] = arc
                    except OSError:
                        pass
                if sp in written:
                    q["slide"] = written[sp]
            # The answer/explanation slide (shown on the back), same compression.
            ap = q.get("_ans_slide_src")
            if ap:
                if ap not in written:
                    arc = "a%d.jpg" % len(written)
                    data = _shrink_image_bytes(ap)
                    try:
                        if data is not None:
                            z.writestr("media/" + arc, data)
                        else:
                            arc = "a%d%s" % (len(written),
                                             os.path.splitext(ap)[1] or ".png")
                            z.write(ap, "media/" + arc)
                        written[ap] = arc
                    except OSError:
                        pass
                if ap in written:
                    q["ans_slide"] = written[ap]
        clean = [{k: q[k] for k in fields if k in q} for q in qs]
        z.writestr("questions.jsonl",
                   "\n".join(json.dumps(q, ensure_ascii=False) for q in clean))
    return man


def pptx_import_dialog(on_done=None, path=None, build_deck=False):
    """Pick a .pptx, OCR its slides locally, parse MCQs, and build+import a .qb
    in one step. OCR is macOS Vision (offline); imperfect slides may be skipped.
    Pass ``path`` to skip the file picker (e.g. a file dropped onto the list)."""
    from aqt.qt import QFileDialog, QMessageBox
    from aqt.utils import tooltip, showWarning
    import tempfile
    if not path:
        path, _ = QFileDialog.getOpenFileName(
            mw, "Build .qb from .pptx (OCR)", "", "PowerPoint (*.pptx)")
    if not path:
        return
    tmp = tempfile.mkdtemp(prefix="janki_pptx_")
    _fname = os.path.basename(path)
    # Status from the moment the file lands — unpacking a big deck took a few silent
    # seconds before the slide-reading progress appeared.
    try:
        mw.progress.start(label="Opening “%s”…" % _fname, immediate=True)
        mw.app.processEvents()
    except Exception:
        pass
    try:
        imgs = _pptx_content_images(path, tmp)   # [(temp_path, category, sid), …]
    except Exception as e:
        mw.progress.finish()
        shutil.rmtree(tmp, ignore_errors=True)
        showWarning("Could not read .pptx:\n\n%s" % e)
        return
    mw.progress.finish()
    if not imgs:
        shutil.rmtree(tmp, ignore_errors=True)
        showWarning("No slide images found in this .pptx.")
        return
    uniq = list(dict.fromkeys(p for p, _c, _s in imgs))   # OCR each image once

    # OCR is the slow part — run it OFF the main thread so the progress bar
    # actually animates (a main-thread loop would freeze the UI). Images finish
    # out of order (parallel processes), so report the monotonic count, not the
    # slide index (which would jump around).
    def _bg():
        def prog(done, total, cur_path=None):
            pct = int(100 * done / total) if total else 0
            mw.taskman.run_on_main(
                lambda d=done, t=total, p=pct: mw.progress.update(
                    label="Reading slides from “%s”… %d of %d  (%d%%)" % (_fname, d, t, p),
                    value=d, max=t))
        return _ocr_images(uniq, progress=prog)

    def _after(fut):
        mw.progress.finish()
        try:
            ocr_map = fut.result()
        except Exception as e:
            shutil.rmtree(tmp, ignore_errors=True)
            showWarning("Text recognition failed:\n\n%s" % e)
            return
        _blocks = [(p, _fix_spinal_lines(ocr_map.get(p, [])), cat, sid) for p, cat, sid in imgs]
        qs, detected, incomplete = _parse_ocr_blocks(_blocks)
        try:    # question-screenshot + answer-screenshot decks: keep whichever reads more
            from . import qbank_paired
            _pq = qbank_paired.parse(path, _blocks)
            _n0 = len(qs)
            qs, detected, incomplete = qbank_paired.merge((qs, detected, incomplete), _pq)
            log("pptx: generic %d + paired %d -> %d" % (_n0, len(_pq[0]), len(qs)))
        except Exception as _pe:
            log("pptx paired parser: %s" % _pe)
        # Keep `tmp` alive until after _write_qb_plain — each question's figure
        # images (_media_paths) point into it and are copied into the .qb.
        try:
            if not qs and not incomplete:
                showWarning(
                    "No multiple-choice questions could be read.\n\n"
                    "OCR detected %d candidate(s) but none had usable choices. "
                    "Check the slide format." % detected)
                return
            base = os.path.splitext(os.path.basename(path))[0]
            m = QMessageBox(mw)
            m.setWindowTitle("Build .qb from .pptx")
            m.setText("Recognized %d complete question(s) (of %d detected across "
                      "%d slide image(s))." % (len(qs), detected, len(uniq)))
            info = ("OCR isn't perfect — some questions may need a small fix in the "
                    "bank preview afterwards.\n\nCreate a .qb and import it now?")
            if incomplete:
                info = ("%d more were detected but couldn't be fully parsed "
                        "(missing an answer, choices, or stem). You can also import "
                        "those as flagged “incomplete” cards — each shows its "
                        "original slide image — to diagnose/fix them.\n\n"
                        % len(incomplete)) + info
            m.setInformativeText(info)
            create = inc_btn = None
            if qs:
                create = m.addButton("Create & import",
                                     QMessageBox.ButtonRole.AcceptRole)
            if incomplete:
                inc_btn = m.addButton(
                    ("Import %d complete + %d incomplete" % (len(qs), len(incomplete)))
                    if qs else "Import %d incomplete" % len(incomplete),
                    QMessageBox.ButtonRole.AcceptRole)
            m.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
            m.exec()
            clicked = m.clickedButton()
            if clicked not in (create, inc_btn) or clicked is None:
                return
            final_qs = list(qs)
            if clicked is inc_btn:
                final_qs += incomplete
            # Crop embedded-figure screenshots down to just the figure (they
            # otherwise carry the stem/choices text too). Incomplete cards keep
            # their full screenshot (no figure_only flag) for diagnosis.
            crop_qs = [q for q in final_qs
                       if q.get("figure_only") and q.get("_media_paths")]
            if crop_qs:
                mw.progress.start(label="Cropping figures…", immediate=True)
                try:
                    for i, q in enumerate(crop_qs):
                        mw.progress.update(label="Cropping figures… %d/%d"
                                           % (i + 1, len(crop_qs)))
                        # crop only the LAST screenshot (it holds the choices);
                        # earlier ones of a stitched stem are kept whole
                        mp = q["_media_paths"]
                        q["_media_paths"] = mp[:-1] + [_crop_figure(mp[-1])]
                finally:
                    mw.progress.finish()
            out = os.path.splitext(path)[0] + ".qb"
            try:
                man = _write_qb_plain(out, base, final_qs)
                import_qb(out, build_deck=build_deck)
            except Exception as e:
                showWarning("Could not create/import .qb:\n\n%s" % e)
                return
            retag_from_lecture_map()
            assign_deck_tags_from_headers()
            n_inc = len(final_qs) - len(qs)
            _sfx_loaded()
            tooltip("Imported “%s” (%d questions%s from slide OCR)."
                    % (man.get("name"), len(final_qs),
                       (" incl. %d incomplete" % n_inc) if n_inc else ""),
                    period=4000)
            if on_done:
                on_done()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    mw.progress.start(label="Preparing text recognition for “%s”…" % _fname, immediate=True)
    mw.taskman.run_in_background(_bg, _after)


# ---------------------------------------------------------------------------
# AI-assisted tagging (offline round-trip). We DON'T call any model — instead we
# build a prompt the user pastes into their own Claude/ChatGPT, and later import
# the JSON reply. A practice question is a clinical vignette that never literally
# names its tag ("Hemolytic_Anemia"), so lexical pre-filtering can't work — the AI
# must read the vignette and recognise the concept. To keep the candidate list
# pasteable we DON'T dump AnKing's ~43k tags (75% of which are UWorld/FirstAid/
# AMBOSS cross-references, not concepts): we offer the curated #Subjects concept
# tree (~1.9k leaves) plus the small school decks (Hutch/AJ) in full. The AI picks
# per question; the reply maps question id → chosen tags, written back onto the
# bank. No lecture→tag map is involved, so this works for any material the
# collection covers (M1, M2, …) regardless of what the calendar map contains.
# ---------------------------------------------------------------------------
_ROOTS = ("#AK", "AJ_UCCOM_keep", "hUtChCOM")
_SUBJECTS_MARK = "::#Subjects::"      # AnKing's canonical concept subtree
_TAG_UNIVERSE = {"mod": None, "tags": None}


def _prompt_header(sections, ex1, ex2, ex_tag):
    """Build the instruction header dynamically: only the sections actually
    included, a VERBATIM real id example (models copy examples), a bias toward []
    over weak matches, and a worked example."""
    return (
        "You are an expert medical educator assigning Anki tags to exam-style "
        "practice questions. Each question is a clinical vignette that usually "
        "does NOT name its underlying concept — infer the concept, then tag it.\n\n"
        "A shared CANDIDATE TAGS list is given once below, in %d section(s):\n"
        % len(sections) + "\n".join(sections) + "\n\n"
        "For EACH question:\n"
        "• Pick UP TO 3 candidates that clearly fit; fewer is better.\n"
        "• Return an empty list [] rather than a weak or approximate match — many "
        "questions are pure physiology / histology / lab with no matching concept; "
        "[] is the correct answer for those.\n"
        "• Choose ONLY from the candidate list and copy each choice "
        "character-for-character (including any leading '*'). Never invent or "
        "alter a tag.\n"
        "• Reproduce the bracketed id VERBATIM.\n\n"
        "Return ONLY a JSON array — no prose, no markdown fences — with one object "
        "per question, in order. Example:\n"
        '  [{"id": "%s", "tags": ["%s"]},\n'
        '   {"id": "%s", "tags": []}]\n' % (ex1, ex_tag, ex2)
    )


def _plain(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", s).strip()


def _correct_index(q):
    """Index of the correct choice (answer stored as int index, letter, or exact
    text). -1 if unknown."""
    a = q.get("answer")
    ch = q.get("choices") or []
    if isinstance(a, int):
        return a if 0 <= a < len(ch) else -1
    if isinstance(a, str):
        s = a.strip()
        if len(s) == 1 and s.upper().isalpha():
            i = ord(s.upper()) - 65
            return i if 0 <= i < len(ch) else -1
        try:
            return ch.index(a)
        except ValueError:
            return -1
    return -1


def _collection_tags():
    """Set of every distinct tag in the local collection (cached by col mtime).
    Read locally from notes; never leaves the machine on its own."""
    try:
        mod = mw.col.mod
    except Exception:
        mod = None
    if _TAG_UNIVERSE["tags"] is not None and _TAG_UNIVERSE["mod"] == mod:
        return _TAG_UNIVERSE["tags"]
    uniq = set()
    try:
        for ts in mw.col.db.list("select tags from notes"):
            if ts:
                uniq.update(ts.split())
    except Exception as e:
        log("qbank collection tags: %s" % e)
    _TAG_UNIVERSE["mod"] = mod
    _TAG_UNIVERSE["tags"] = uniq
    return uniq


def _concept_tags():
    """AnKing #Subjects concept tags in the collection (the curated concept tree,
    excluding the UWorld/FirstAid/AMBOSS cross-reference clutter)."""
    return [t for t in _collection_tags() if _SUBJECTS_MARK in t]


def _concept_branches():
    """{branch: sorted[leaf names]} for the #Subjects tree — branch is the subject
    block right under #Subjects (Hematology, Cardiology, …). A bank usually covers
    one block, so keeping only relevant branches slashes the candidate list."""
    out = {}
    for t in _concept_tags():
        segs = t.split("::")
        try:
            i = segs.index("#Subjects")
        except ValueError:
            continue
        if i + 2 < len(segs):                 # need a branch AND a leaf beyond it
            out.setdefault(segs[i + 1], set()).add(segs[-1])
    return {b: sorted(v) for b, v in out.items()}


def _concept_leaf_index():
    """concept-leaf key → sorted full-path #Subjects tags carrying it. Used to
    expand a returned concept name back to the real collection tags."""
    lec = _lectures()
    idx = {}
    for t in _concept_tags():
        leaf = t.split("::")[-1]
        k = lec._leaf_key(leaf) if lec is not None else leaf.strip().lower()
        if k:
            idx.setdefault(k, []).append(t)
    for k in idx:
        idx[k] = sorted(idx[k])
    return idx


def _family_tags(root):
    return sorted(t for t in _collection_tags() if root in t)


# AnKing content is copyrighted, so its CARD TEXT is never emitted as an example
# snippet (tag NAMES are fine — they're just labels). A note counts as AnKing if it
# carries any AnKing marker tag (the #AK root, the #AnKing note marker, or the
# #Subjects concept subtree, which only AnKing ships).
_ANKING_MARKS = ("#AK", "#AnKing", _SUBJECTS_MARK)


def _is_anking_tags(tagset):
    return any(m in t for t in tagset for m in _ANKING_MARKS)


# Fields that are metadata, not card content: never sent in a prompt. Underscore-prefixed
# fields are hidden add-on data (e.g. _JankiRW, the base64 rephrasings for mobile).
_META_FIELD_RE = re.compile(
    r"^(_.*|sources?|references?|refs?|citations?|tags?|ids?|guid|uuid|links?|urls?|"
    r"audio|sounds?|video|"
    r"personal ?notes?|notes? ?\(personal\)|lectures?|lecture ?(name|title|id)|"
    r"one ?by ?one|additional ?resources?|missed ?questions?|author|created|updated|"
    r"slide ?(no|number|#)?|qid|answer ?key)$", re.I)
_B64_RE = re.compile(r"[A-Za-z0-9+/=_-]{60,}")
# Image-occlusion data: masks (old add-on: SVG) are pure geometry → dropped; the new
# built-in "Occlusion" field is shape coordinates, of which only TEXT shapes' labels matter.
_MASK_FIELD_RE = re.compile(r"^(question|answer|original) ?mask$", re.I)
_OCCL_FIELD_RE = re.compile(r"^occlusions?$", re.I)
_FIELD_CAP = 800        # chars per field: nothing heavy ever reaches a prompt
_FIELD_NAMES = {}


def content_text(value):
    """One field's human-readable text, safe for a prompt: HTML, embedded (data:)
    images, [sound:…] tags and base64-looking blobs removed; cloze syntax flattened to
    its answer text. Image FILENAMES are kept (in place of the image) — they often name
    the structure/topic."""
    h = re.sub(r"(?is)<(script|style|template|svg|iframe|object|video|audio|canvas)\b.*?"
               r"</\1>", " ", value or "")
    h = re.sub(r"(?is)<(embed|source|track)\b[^>]*>", " ", h)
    names = []

    def _attr(tag, name):
        m_ = re.search(r"""(?is)\b%s\s*=\s*(["'])(.*?)\1""" % name, tag) or \
            re.search(r"""(?is)\b%s\s*=\s*([^"'\s>]+)""" % name, tag)
        return (m_.group(m_.lastindex) if m_ else "").strip()

    def _img(m):
        tag = m.group(0)
        src = _attr(tag, "src")
        label = _attr(tag, "alt") or _attr(tag, "title")   # alt/title text is real info
        label = re.sub(r"\s+", " ", label)[:120]
        name = "" if (not src or src.lower().startswith("data:")) else src.rsplit("/", 1)[-1]
        if not name and not label:
            return " "
        names.append(name + ((', "%s"' % label) if (label and label != name) else ""))
        return " \x00IMG%d\x00 " % (len(names) - 1)
    h = re.sub(r"(?is)<img\b[^>]*>", _img, h)
    h = re.sub(r"\[sound:[^\]]*\]", " ", h)
    h = re.sub(r"\{\{c\d+::(.*?)(?:::[^}]*)?\}\}", r"\1", h)
    h = _plain(h)
    h = re.sub(r"data:[\w/+.-]+;base64,\S*", " ", h)
    h = _B64_RE.sub(" ", h)                      # before the filenames go back in
    h = re.sub("\x00IMG(\\d+)\x00", lambda m: "[image: %s]" % names[int(m.group(1))].lstrip(", "), h)
    h = re.sub(r"\s+", " ", h).strip()
    return (h[:_FIELD_CAP].rstrip() + "…") if len(h) > _FIELD_CAP else h


def _occlusion_labels(value):
    """Text labels from Anki's built-in image-occlusion field (text shapes only)."""
    labels = re.findall(r"(?i)image-occlusion:text:[^}]*?:text=([^:}]+)", value or "")
    return " / ".join(l.strip() for l in labels if l.strip())


def content_fields(mid, flds):
    """The note's CONTENT field texts (metadata / hidden fields skipped), in order."""
    names = _FIELD_NAMES.get(mid)
    if names is None:
        try:
            m = mw.col.models.get(int(mid))
            names = [f.get("name", "") for f in (m or {}).get("flds", [])]
        except Exception:
            names = []
        _FIELD_NAMES[mid] = names
    out = []
    for i, v in enumerate((flds or "").split("\x1f")):
        nm = names[i].strip() if i < len(names) else ""
        if nm and (_META_FIELD_RE.match(nm) or _MASK_FIELD_RE.match(nm)):
            continue
        if nm and _OCCL_FIELD_RE.match(nm):
            t = _occlusion_labels(v)
            if t:
                out.append("[labels: %s]" % t)
            continue
        t = content_text(v)
        if t:
            out.append(t)
    return out


def _card_snippet(flds, max_len=160, mid=None):
    """A short plain-text preview of a note's CONTENT fields (\x1f-separated), so the AI
    can see what a candidate tag actually covers — no hidden add-on data (base64
    rephrasings), metadata fields, images or media. Read locally; never uploaded on
    its own — it only lands in the prompt the user pastes into their own AI."""
    parts = content_fields(mid, flds) if mid is not None else \
        [p for p in (content_text(f) for f in (flds or "").split("\x1f")) if p]
    s = " / ".join(parts)
    return (s[:max_len].rstrip() + "…") if len(s) > max_len else s


def _decks_top_level():
    """[(top-level deck name, [deck_ids incl. subdecks])], for the deck-source
    picker. Selecting a top-level deck includes all of its subdecks."""
    out = {}
    try:
        for d in mw.col.decks.all_names_and_ids(skip_empty_default=True,
                                                include_filtered=False):
            top = d.name.split("::", 1)[0]
            if top == "Practice":        # skip our own Janki Practice decks
                continue
            if "anking" in top.lower():  # copyright — AnKing text is never used
                continue
            out.setdefault(top, []).append(d.id)
    except Exception as e:
        log("qbank deck list: %s" % e)
    return sorted(out.items(), key=lambda kv: kv[0].lower())


def _notes_in_decks(deck_ids):
    """Set of note ids that have at least one card in any of `deck_ids`.
    None (no filter) → None (means the whole collection)."""
    if not deck_ids:
        return None
    try:
        ph = ",".join("?" * len(deck_ids))
        return set(mw.col.db.list(
            "select distinct nid from cards where did in (%s)" % ph,
            *[int(d) for d in deck_ids]))
    except Exception as e:
        log("qbank notes-in-decks: %s" % e)
        return None


def _candidate_examples(concept_leaves, hutch_tags, aj_tags, max_len=160,
                        deck_ids=None):
    """One representative card snippet per candidate tag, from a SINGLE local pass
    over notes (stops early once every wanted tag has an example). Concept leaves
    are keyed by leaf name (matched via any full #Subjects path carrying it);
    Hutch/AJ are keyed by their full tag. `deck_ids` restricts which decks the
    example cards may come from. Returns (concept_ex, hutch_ex, aj_ex)."""
    concept_ex, hutch_ex, aj_ex = {}, {}, {}
    allowed_nids = _notes_in_decks(deck_ids)   # None = whole collection
    # Map every wanted concept full-path → its displayed leaf name.
    path_leaf = {}
    if concept_leaves:
        leafset = set(concept_leaves)
        for t in _concept_tags():
            leaf = t.split("::")[-1]
            if leaf in leafset:
                path_leaf[t] = leaf
    hutch_set, aj_set = set(hutch_tags), set(aj_tags)
    wanted = set(path_leaf) | hutch_set | aj_set
    if not wanted:
        return concept_ex, hutch_ex, aj_ex
    need_leaves = set(path_leaf.values())
    try:
        rows = mw.col.db.execute("select id, tags, flds, mid from notes")
    except Exception as e:
        log("qbank candidate examples: %s" % e)
        return concept_ex, hutch_ex, aj_ex
    for nid, tags_str, flds, mid in rows:
        if not tags_str:
            continue
        if allowed_nids is not None and nid not in allowed_nids:
            continue
        ntags = set(tags_str.split())
        if _is_anking_tags(ntags):        # never emit AnKing card text (copyright)
            continue
        hit = ntags & wanted
        if not hit:
            continue
        snip = None
        for t in hit:
            if t in path_leaf:
                leaf = path_leaf[t]
                if leaf not in concept_ex:
                    snip = snip if snip is not None else _card_snippet(flds, max_len, mid)
                    if snip:
                        concept_ex[leaf] = snip
                        need_leaves.discard(leaf)
            elif t in hutch_set and t not in hutch_ex:
                snip = snip if snip is not None else _card_snippet(flds, max_len, mid)
                if snip:
                    hutch_ex[t] = snip
            elif t in aj_set and t not in aj_ex:
                snip = snip if snip is not None else _card_snippet(flds, max_len, mid)
                if snip:
                    aj_ex[t] = snip
        if (not need_leaves and len(hutch_ex) >= len(hutch_set)
                and len(aj_ex) >= len(aj_set)):
            break
    return concept_ex, hutch_ex, aj_ex


# --- Deterministic deck-tag pointer (headers → school-deck lecture tag) -------
# A .qb's lecture headers (e.g. "GeneticRBCDisorders") map onto the school deck's
# own lecture tags (AJ_UCCOM_keep::Blood::Week2::14_GeneticDisordersofRBCs). That
# tag is a deterministic code lookup, not an LLM inference — so we assign it here
# and keep AJ out of the AI prompt. But the deck's tagging is uneven, so this is
# CONFIDENCE-GATED: only strong matches are applied; ambiguous/absent headers are
# left for the concept pass. (AJ is AnKing-derived, so its lecture tag and the
# #Subjects concept tag are consistent by construction.)
_DECK_MATCH_MIN = 0.6


def _match_score(lec, header, leaf):
    """Fraction of the header's distinctive words covered (fuzzily) by the tag's
    leaf. Reuses the lecture engine's camelCase-aware tokeniser."""
    ha = lec._key_tokens(lec._match_tokens(header))
    hb = lec._key_tokens(lec._match_tokens(leaf))
    if not ha or not hb:
        return 0.0
    def _cov(x):
        return max((difflib.SequenceMatcher(None, x, y).ratio() for y in hb),
                   default=0.0)
    return sum(1 for x in ha if _cov(x) >= 0.82) / len(ha)


def _best_deck_tag(lec, header, fam_tags):
    best, best_s = None, 0.0
    for t in fam_tags:
        s = _match_score(lec, header, t.split("::")[-1])
        if s > best_s:
            best, best_s = t, s
    return best if best_s >= _DECK_MATCH_MIN else None


def assign_deck_tags_from_headers(families=("AJ_UCCOM_keep", "hUtChCOM")):
    """Confidence-gated pass: stamp each question's best-matching lecture tag (from
    its .qb lecture header) onto the question, for EACH school-deck family the
    collection has (AJ and Hutch by default). A header often maps into whichever
    deck the user actually studies, so covering both makes lecture-level matching
    fire regardless. Returns (tagged, total)."""
    if isinstance(families, str):
        families = (families,)
    lec = _lectures()
    if lec is None:
        return (0, 0)
    fam_lists = [(f, _family_tags(f)) for f in families]
    fam_lists = [(f, ts) for f, ts in fam_lists if ts]
    if not fam_lists:
        return (0, 0)
    tagged = total = 0
    for _bid, meta in list_banks().items():
        dir_name = meta.get("dir", "")
        qs = _bank_questions(dir_name)
        cache, changed = {}, False
        for q in qs:
            if not isinstance(q, dict) or not q.get("stem"):
                continue
            total += 1
            L = q.get("lecture")
            if not L:
                continue
            if L not in cache:
                dts = []
                for _f, ts in fam_lists:
                    dt = _best_deck_tag(lec, L, ts)
                    if dt:
                        dts.append(dt)
                cache[L] = dts
            dts = cache[L]
            if dts:
                cur = q.get("tags") or []
                new = set(cur) | set(dts)
                if new != set(cur):
                    q["tags"] = sorted(new)
                    changed = True
                tagged += 1
        if changed:
            _rewrite_bank(dir_name, qs)
    return tagged, total


# --- Content-based lecture tags (no AI) -----------------------------------------
# School decks like Hutch (hUtChCOM::M1::SFOM::Week7::FattyAcids::FA2) tag by LECTURE, and a
# slide deck's section headers rarely name the lecture ("Likely outside of scope"), so
# header matching tags few questions. Instead, build a word profile for every lecture tag
# from the text of the family's own cards, and give each question the lecture whose
# profile its stem + choices + explanation fit best. Local only; nothing leaves the Mac.
_CT_FAMILIES = ("hUtChCOM", "AJ_UCCOM_keep")
_CT_STOP = set((
    "the a an of to and or in on for with is are be this that as by from at it its was were "
    "which what when who into than then also may can not no but all any each other such these "
    "those most more less has have had will would should could does did do been being their "
    "there they them his her he she you your our we i if so only very both between during "
    "after before over under about through up down out off per via within without least "
    "following true false except patient year old man woman presents shows likely best").split())
_CT_MIN_WORDS = 40      # a lecture tag needs this much card text to get a profile
_CT_MIN_SCORE = 0.12    # cosine floor for a confident match
_CT_MARGIN = 1.15       # best must beat the runner-up by this factor
_CT_HEADER_BOOST = 1.6  # lecture tags under a topic the section header names
_CT_NEIGHBOUR_MIN = 0.06
_CT_CLOSE = 0.87        # a runner-up this close to the best is kept too (overlapping lectures)
# Untagged, deck-organised cards: best guesses are worth more than a miss (sibling decks
# like "Innate Immunity" vs "Innate Immunity and Inflammation" overlap heavily).
_CT_DECK_KEEP = 3       # up to this many decks per question
_CT_DECK_REL = 0.70     # …each scoring at least this share of the best deck
_CT_DECK_MIN = 0.055    # lower floor than tag families (0.12): pooled deck profiles score low…
_CT_DECK_LEAD = 1.4     # …so the best deck must also clearly lead the field (≥ this × 4th)
# Bump when the content-tag logic changes: banks tagged by an older version re-tag on
# the next launch (the pass used to run only for banks that had never been tagged, so
# a logic change never reached already-tagged banks).
_CT_VERSION = 5


def _ct_families():
    """Lecture-organised tag families in THIS collection: the known school decks plus any
    top-level tag family that looks like one (enough notes, mostly ≥3-level tags such as
    School::Block::Week::Lecture, several distinct lectures), so other schools' decks
    match too. AnKing is left to concept mining; Janki's own tags are skipped."""
    try:
        tags = mw.col.tags.all()
    except Exception:
        return list(_CT_FAMILIES)
    roots = collections.defaultdict(list)
    for t in tags:
        roots[t.split("::", 1)[0]].append(t)
    out = [f for f in _CT_FAMILIES if f in roots]
    for root, ts in sorted(roots.items()):
        if root in out or root.lower().startswith(("#ak", "practice", "janki")):
            continue
        deep = [t for t in ts if t.count("::") >= 2]
        leaves = {t for t in deep if not any(u.startswith(t + "::") for u in ts)}
        if len(leaves) < 5 or len(deep) < 0.6 * len(ts):
            continue
        try:
            n = mw.col.db.scalar("select count() from notes where tags like ?",
                                 "%% %s::%%" % root)
        except Exception:
            n = 0
        if n >= 30:
            out.append(root)
    return out


def _ct_tokens(html):
    h = re.sub(r"\{\{c\d+::(.*?)(::[^}]*)?\}\}", r"\1", html or "")
    h = re.sub(r"<[^>]+>", " ", h)
    h = re.sub(r"&\w+;", " ", h)
    return [w for w in re.findall(r"[a-z][a-z0-9\-]{2,}", h.lower()) if w not in _CT_STOP]


_CT_DECKS = "__decks__"   # pseudo-family: untagged notes, organised by deck instead


def _ct_profiles(families=_CT_FAMILIES):
    """{lecture: unit tf-idf vector}. For a tag family, one profile per deepest tag of
    its notes. For _CT_DECKS, one per deck, built from notes with NO tags at all (decks
    like "M1!::hutchcom + cobo::SFOM::Biweekly 3::Innate Immunity" that are organised by
    deck, which tag matching can't see); those lectures are stored as "deck:<name>"."""
    import math
    prof = collections.defaultdict(collections.Counter)
    for fam in families:
        if fam == _CT_DECKS:
            names = {int(d.id): d.name for d in mw.col.decks.all_names_and_ids()}
            seen = set()
            for nid, flds, did, odid in mw.col.db.all(
                    "select n.id, n.flds, c.did, c.odid from cards c join notes n "
                    "on n.id = c.nid where trim(n.tags) = ''"):
                name = names.get(int(odid or did), "")
                if not name or name == "Practice" or name.startswith("Practice::") \
                        or (nid, name) in seen:
                    continue
                seen.add((nid, name))
                prof["deck:" + name].update(_ct_tokens(flds.replace("\x1f", " ")))
            continue
        for flds, tags in mw.col.db.all(
                "select flds, tags from notes where tags like ?", "%% %s::%%" % fam):
            ft = [t for t in tags.split() if t.lower().startswith(fam.lower() + "::")]
            if not ft:
                continue
            deep = max(ft, key=lambda t: t.count("::"))
            prof[deep].update(_ct_tokens(flds.replace("\x1f", " ")))
    prof = {t: c for t, c in prof.items() if sum(c.values()) >= _CT_MIN_WORDS}
    if len(prof) < 2:
        return {}
    n = len(prof)
    df = collections.Counter(w for c in prof.values() for w in c)
    idf = {w: math.log((n + 1) / (d + 0.5)) for w, d in df.items()}

    def vec(c):
        v = {w: (1 + math.log(k)) * idf.get(w, 0) for w, k in c.items() if idf.get(w, 0) > 0}
        nm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {w: x / nm for w, x in v.items()}
    vecs = {t: vec(c) for t, c in prof.items()}
    return {"vecs": vecs, "idf": idf, "vec": vec,
            "loose": tuple(families) == (_CT_DECKS,)}


def _ct_header_hits(header, tags):
    """Lecture tags with a path segment (below the family root) named by the header."""
    norm = lambda x: re.sub(r"[^a-z0-9]", "", str(x).lower())
    hn = norm(header)
    if len(hn) < 4:
        return set()
    words = [norm(w) for w in re.findall(r"[A-Za-z]{4,}", header or "")]
    out = set()
    for t in tags:
        for g in (norm(x) for x in t.split("::")[1:]):
            if len(g) >= 4 and (g == hn or g in hn or hn in g
                                or any(w == g or (len(w) >= 5 and w in g) for w in words)):
                out.add(t)
                break
    return out


def _ct_assign_family(qs, P):
    """{question index: lecture tag} for one family's profiles `P` (see below)."""
    vecs, vec = P["vecs"], P["vec"]
    rows = []
    for i, q in enumerate(qs):
        if not isinstance(q, dict) or not q.get("stem") or q.get("incomplete"):
            continue
        txt = " ".join([_plain(q.get("stem")),
                        " ".join(_plain(c) for c in (q.get("choices") or [])),
                        _plain(q.get("explanation"))])
        qv = vec(collections.Counter(_ct_tokens(txt)))
        hh = _ct_header_hits(q.get("lecture"), vecs)
        sc = sorted(((sum(qv[w] * x for w, x in pv.items() if w in qv)
                      * (_CT_HEADER_BOOST if t in hh else 1.0), t)
                     for t, pv in vecs.items()), reverse=True)
        (s1, t1), (s2, t2) = sc[0], sc[1]
        if P.get("loose"):
            # Deck-organised cards: keep the top few plausible decks as best guesses.
            s4 = sc[3][0] if len(sc) > 3 else 0.0
            lead = s1 >= _CT_DECK_LEAD * s4
            picks = [t for sx, t in sc[:_CT_DECK_KEEP]
                     if sx >= _CT_DECK_MIN and sx >= _CT_DECK_REL * s1] \
                if (s1 >= _CT_DECK_MIN and lead) else []
            rows.append([i, q.get("lecture"), picks or None, t1, s1])
            continue
        ok = s1 >= _CT_MIN_SCORE and s1 >= _CT_MARGIN * s2
        # Close call between two lectures (sibling decks that cover the same material):
        # keep both rather than neither.
        both = (not ok and s1 >= _CT_MIN_SCORE and s2 >= _CT_MIN_SCORE
                and s2 >= _CT_CLOSE * s1)
        rows.append([i, q.get("lecture"), [t1, t2] if both else ([t1] if ok else None),
                     t1, s1])
    for k, r in enumerate(rows):
        if r[2]:
            continue
        same = lambda j: rows[j][1] == r[1] and rows[j][2]
        prv = next((rows[j][2] for j in range(k - 1, -1, -1) if same(j)), None)
        nxt = next((rows[j][2] for j in range(k + 1, len(rows)) if same(j)), None)
        if prv and prv == nxt:
            r[2] = prv
        elif r[4] >= _CT_NEIGHBOUR_MIN and ((prv and r[3] in prv) or (nxt and r[3] in nxt)):
            r[2] = [r[3]]
    return {r[0]: r[2] for r in rows if r[2]}


def assign_content_tags(families=None):
    """Store each complete question's best-fitting lecture tag PER deck family in
    `content_tags` (recomputed every run, so it tracks the decks). Unsure questions
    borrow the tag their confident neighbours under the same header agree on, since
    slide decks run lecture by lecture. Returns (questions tagged, total)."""
    if families is None:
        families = _ct_families()
    profs = [P for P in (_ct_profiles((f,)) for f in tuple(families) + (_CT_DECKS,)) if P]
    tagged = total = 0
    for _bid, meta in list_banks().items():
        dir_name = meta.get("dir", "")
        qs = _bank_questions(dir_name)
        picks = [_ct_assign_family(qs, P) for P in profs]
        changed = False
        for i, q in enumerate(qs):
            if not isinstance(q, dict) or not q.get("stem") or q.get("incomplete"):
                continue
            new = [t for p in picks if i in p for t in p[i]]
            total += 1
            tagged += bool(new)
            if "content_tags" not in q or (q.get("content_tags") or []) != new:
                q["content_tags"] = new
                changed = True
        if changed:
            _rewrite_bank(dir_name, qs)
    try:
        reg = _load_registry()
        reg["ct_version"] = _CT_VERSION
        _save_registry(reg)
    except Exception as e:
        log("content tags version: %s" % e)
    return tagged, total


def content_tags_missing():
    """True if the banks need a content-tag pass: tagged by an older version of the
    logic, or holding a question that was never tagged."""
    try:
        if _load_registry().get("ct_version") != _CT_VERSION:
            return True
    except Exception:
        return True
    for _bid, meta in list_banks().items():
        for q in _bank_questions(meta.get("dir", "")):
            if isinstance(q, dict) and q.get("stem") and not q.get("incomplete") \
                    and "content_tags" not in q:
                return True
    return False


def mine_concepts_from_banks():
    """Deterministically detect concept leaves in each question's stem + correct
    answer + explanation using the collection's own #Subjects vocabulary, storing
    them in the question's `mined_tags`. This is the AI-free bridge that lets
    tag-less banks match real review cards. No AI, nothing uploaded. Returns
    (questions_with_concepts, total)."""
    if not _concept_phrase_index():
        return (0, 0)
    mined = total = 0
    for _bid, meta in list_banks().items():
        dir_name = meta.get("dir", "")
        qs = _bank_questions(dir_name)
        changed = False
        for q in qs:
            if not isinstance(q, dict) or not q.get("stem") or q.get("incomplete"):
                continue
            total += 1
            ci = _correct_index(q)
            ch = q.get("choices") or []
            correct = ch[ci] if 0 <= ci < len(ch) else ""
            a = q.get("answer")
            text = " ".join([q.get("stem") or "", str(correct),
                             a if isinstance(a, str) else "",
                             q.get("explanation") or ""])
            hits = sorted(_concepts_in_text(text))
            prev = list(q.get("mined_tags") or [])
            if hits != prev:
                if hits:
                    q["mined_tags"] = hits
                else:
                    q.pop("mined_tags", None)
                changed = True
            if hits:
                mined += 1
        if changed:
            _rewrite_bank(dir_name, qs)
    return mined, total


def retag_all_banks():
    """Run every deterministic (no-AI) tagging pass so banks match review cards as
    well as possible without anyone uploading questions/cards to an AI: the calendar
    lecture map, header→deck lecture tags (AJ/Hutch), and concept mining from each
    question's answer/explanation. Returns (deck_tagged, concept_mined)."""
    try:
        retag_from_lecture_map()
    except Exception as e:
        log("retag_all lecture_map: %s" % e)
    dt = mc = 0
    try:
        dt, _ = assign_deck_tags_from_headers()
    except Exception as e:
        log("retag_all headers: %s" % e)
    try:
        mc, _ = mine_concepts_from_banks()
    except Exception as e:
        log("retag_all mine: %s" % e)
    return dt, mc


def build_tagging_prompt(bids, include_choices=False, include_answer=False,
                         branches=None, concepts=True, hutch_on=True, aj_on=True,
                         include_card_text=False, card_text_decks=None, lectures=None):
    """Build the paste-into-an-AI prompt for the given bank ids. The candidate
    list is fully modular — each part can be toggled to trade coverage for tokens:
      • concepts   — AnKing #Subjects concept leaves (optionally limited to
                     `branches`, a set of subject-block names, else all).
      • hutch_on   — full hUtChCOM tags.
      • aj_on      — full AJ_UCCOM_keep tags.
      • include_choices — add ALL MCQ options to each question (biggest).
      • include_answer  — add only the CORRECT option (cheaper; often names the
                          diagnosis). Ignored when include_choices is on.
      • include_card_text — append a representative card snippet to each candidate
                          tag (from the notes carrying it) so the AI can see what
                          each tag covers. Much larger prompt.
      • card_text_decks — restrict which decks the example snippets are drawn from
                          (list of deck ids; None = whole collection).
      • lectures — {bid: [lecture paths]} to include only those subdecks of a bank
                   (a path covers everything nested under it); banks not in the
                   dict are included whole. Question ids stay numbered over the
                   WHOLE bank, so a reply still maps back.
    Returns (prompt_text, stats)."""
    lec = _lectures()

    # Concept candidates: distinct #Subjects leaf names, optionally restricted to
    # selected subject branches (short; expanded back to full paths on apply).
    if not concepts:
        concept_leaves = []
    elif branches is None:
        concept_leaves = sorted({t.split("::")[-1] for t in _concept_tags()})
    else:
        bmap = _concept_branches()
        sel = set(branches)
        concept_leaves = sorted({l for b, v in bmap.items() if b in sel
                                 for l in v})
    hutch = _family_tags("hUtChCOM") if hutch_on else []
    aj = _family_tags("AJ_UCCOM_keep") if aj_on else []

    # Gather questions grouped by lecture (first-seen order); qid = bank#ordinal,
    # ordinal being 1-based over stem-bearing questions in that bank's file order
    # (stable, so the reply maps back without storing anything).
    groups, lec_pos = [], {}
    for bid in bids:
        meta = list_banks().get(bid) or {}
        ordinal = 0
        for q in _bank_questions(meta.get("dir", "")):
            if not isinstance(q, dict) or not q.get("stem"):
                continue
            ordinal += 1
            qid = "%s#%d" % (bid, ordinal)
            if lectures and bid in lectures:
                lp = "::".join(s_.strip() for s_ in (q.get("lecture") or "").split("::")
                               if s_.strip())
                if not any(lp == w or lp.startswith(w + "::") for w in lectures[bid]):
                    continue
            L = q.get("lecture") or "(no lecture)"
            if L not in lec_pos:
                lec_pos[L] = len(groups)
                groups.append([L, []])
            groups[lec_pos[L]][1].append((qid, q))
    total_q = sum(len(items) for _L, items in groups)

    # Section descriptions (only for what's actually included) + a real id example
    # so the model copies the correct format.
    sections = []
    if concept_leaves:
        sections.append("  • Concepts — AnKing #Subjects concept names; return the "
                        "name EXACTLY as shown. Some start with '*' (e.g. "
                        "*Anemia_Workup) — keep the '*'.")
    if hutch:
        sections.append("  • Hutch — full hUtChCOM tags; return the whole :: path.")
    if aj:
        sections.append("  • AJ — full AJ_UCCOM_keep tags; return the whole :: path.")
    if include_card_text:
        sections.append("  • Any '⟶ e.g. …' after a candidate is a sample card's "
                        "text for context only — it shows what the tag covers; "
                        "return just the tag, never the example text.")
    qids = [qid for _L, items in groups for qid, _q in items]
    ex1 = qids[0] if qids else ((bids[0] + "#1") if bids else "bank#1")
    ex2 = qids[1] if len(qids) > 1 else ex1
    ex_tag = (concept_leaves[0] if concept_leaves else
              hutch[0] if hutch else aj[0] if aj else "Some_Concept")

    # Optional: a representative card snippet per candidate, so the AI can see
    # what each tag actually covers (a big token cost — off by default).
    concept_ex = hutch_ex = aj_ex = {}
    if include_card_text:
        concept_ex, hutch_ex, aj_ex = _candidate_examples(
            concept_leaves, hutch, aj, deck_ids=card_text_decks)

    def _line(name, ex):
        snip = ex.get(name)
        return "- %s  ⟶ e.g. %s" % (name, snip) if snip else "- %s" % name

    out = [_prompt_header(sections, ex1, ex2, ex_tag), "\n" + "=" * 64,
           "CANDIDATE TAGS"]
    if concept_leaves:
        out.append("\n-- Concepts (AnKing #Subjects) — return the name exactly --")
        out.extend(_line(t, concept_ex) for t in concept_leaves)
    if hutch:
        out.append("\n-- Hutch (hUtChCOM) — return the full tag exactly --")
        out.extend(_line(t, hutch_ex) for t in hutch)
    if aj:
        out.append("\n-- AJ (AJ_UCCOM_keep) — return the full tag exactly --")
        out.extend(_line(t, aj_ex) for t in aj)

    out.append("\n" + "=" * 64)
    out.append("QUESTIONS")
    for L, items in groups:
        out.append("\n### %s" % L)
        for qid, q in items:
            mark = ("  [IMAGE not included — tag from the text if possible]"
                    if q.get("media") else "")
            out.append("[%s] %s%s" % (qid, _plain(q.get("stem", "")), mark))
            ch = q.get("choices")
            if ch and include_choices:
                ci = _correct_index(q)
                out.append("   " + "   ".join(
                    "%s. %s%s" % (chr(65 + j), _plain(c), " ✓" if j == ci else "")
                    for j, c in enumerate(ch)))
            elif ch and include_answer:
                ci = _correct_index(q)
                if 0 <= ci < len(ch):
                    out.append("   Answer: %s. %s" % (chr(65 + ci), _plain(ch[ci])))

    stats = {"questions": total_q,
             "candidates": len(concept_leaves) + len(hutch) + len(aj),
             "concepts": len(concept_leaves), "hutch": len(hutch), "aj": len(aj)}
    return "\n".join(out), stats


_TP_CONTEXT_WARN = 150000   # tokens: past this most chat models can't take the prompt
_TP_REPLY_LIMIT = 30000     # tokens: one reply tops out around here


def _tag_prompt_cost_text(prompt_len: int, n_questions: int) -> str:
    """Rough tokens in/out + model time for the AI tag-matching prompt. The reply is short
    (a question id + a few tags each), so reading the big candidate list is a real share
    of the wait: ~2–6k tokens/s to read, ~40–90 tokens/s to write, ≈4 chars/token."""
    if not n_questions:
        return ""
    tok_in = prompt_len // 4
    tok_out = n_questions * 35

    def _k(n):
        return ("%.1fk" % (n / 1000.0)) if n >= 1000 else str(n)

    def _dur(sec):
        if sec < 90:
            return "%d s" % max(5, round(sec / 5.0) * 5)
        m = sec / 60.0
        return ("%d min" % round(m)) if m < 90 else ("%.1f h" % (m / 60.0))
    lo = tok_in / 6000.0 + tok_out / 90.0
    hi = tok_in / 2000.0 + tok_out / 40.0
    txt = ("≈ %s tokens in  ·  ≈ %s tokens out  ·  model time ≈ %s–%s"
           % (_k(tok_in), _k(tok_out), _dur(lo), _dur(hi)))
    if tok_in > _TP_CONTEXT_WARN:
        txt += ("\n⚠ Too big for most chat models: untick candidate sources / card text, "
                "or pick fewer subdecks.")
    elif tok_out > _TP_REPLY_LIMIT:
        txt += ("\n⚠ Reply may be cut off: tag fewer questions per prompt (pick subdecks).")
    return txt


def copy_tagging_prompt_dialog(on_done=None):
    """Pick bank(s), build the AI tag-matching prompt, and copy it to the
    clipboard (or save it as .txt for large prompts)."""
    from aqt.qt import (Qt, QDialog, QVBoxLayout, QHBoxLayout, QLabel,
                        QRadioButton, QButtonGroup, QPushButton, QApplication,
                        QFileDialog, QCheckBox, QScrollArea, QWidget)
    from aqt.utils import tooltip, showWarning
    banks = list_banks()
    if not banks:
        tooltip("No question banks imported yet.")
        return
    # Parent to the window it was opened from (Settings), so it can't open behind it.
    dlg = QDialog(QApplication.activeWindow() or mw)
    dlg.setWindowTitle("AI tag-matching prompt")
    try:                                   # Janki glass, like every other Janki dialog
        from ..user import glass as _glass, css as _css
        _glass.glass_dialog(dlg)
        _css.apply_widget_ui_font(dlg)
    except Exception:
        _glass = None
    v = QVBoxLayout(dlg)
    v.setContentsMargins(16, 34 if getattr(dlg, "_jk_expanded", False) else 12, 16, 14)
    lbl = QLabel(
        "Builds a prompt that asks an AI to match each question to your Anki "
        "concept tags (AnKing #Subjects + Hutch/AJ). Paste it into "
        "Claude/ChatGPT, save the JSON reply, then use “Apply AI tag results…” "
        "to write the tags back. (Large prompt — Claude handles it best; use "
        "Save .txt for very large banks.)")
    lbl.setWordWrap(True)
    v.addWidget(lbl)
    from aqt.qt import QToolButton, QMenu, QWidgetAction

    def _dropdown(title, inner):
        """A compact toolbar button that pops up `inner` (a widget of checkboxes)
        as a box when clicked; the box stays open while you toggle items."""
        btn = QToolButton()
        btn.setText(title + "  ▾")
        btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        btn.setStyleSheet("QToolButton{padding:4px 10px;border:1px solid "
                          "rgba(255,255,255,0.18);border-radius:5px;}"
                          "QToolButton::menu-indicator{image:none;}")
        menu = QMenu(btn)
        wa = QWidgetAction(menu)
        wa.setDefaultWidget(inner)
        menu.addAction(wa)
        if _glass is not None:
            _glass.glass_menu_popup(menu)   # rounded frosted box, like the other dropdowns
        btn.setMenu(menu)
        return btn

    # --- option boxes (shown via the dropdowns on the Bank row) -------------
    hutch_n = len(_family_tags("hUtChCOM"))
    aj_n = len(_family_tags("AJ_UCCOM_keep"))
    inc_box = QWidget(); inc_v = QVBoxLayout(inc_box)
    inc_v.setContentsMargins(10, 8, 10, 8)
    cb_concepts = QCheckBox("AnKing concepts (#Subjects)"); cb_concepts.setChecked(True)
    cb_hutch = QCheckBox("Hutch tags (%d)" % hutch_n); cb_hutch.setChecked(True)
    cb_aj = QCheckBox("AJ tags (%d) — usually deterministic, off" % aj_n)
    cb_aj.setChecked(False)   # AJ lecture tag is assigned in code, not by the model
    cb_answer = QCheckBox("Correct answer"); cb_answer.setChecked(False)
    cb_choices = QCheckBox("All answer choices (larger)"); cb_choices.setChecked(False)
    cb_cardtext = QCheckBox("Example card text per tag (much larger)")
    cb_cardtext.setChecked(False)
    cb_cardtext.setToolTip(
        "Append a short snippet from a real card carrying each candidate tag, so "
        "the AI can see what the tag covers. Greatly increases prompt size.")
    for c in (cb_concepts, cb_hutch, cb_aj, cb_answer, cb_choices, cb_cardtext):
        inc_v.addWidget(c)

    # Suboption of card text: which decks the example snippets may come from
    # (nonspecific — just the user's own top-level decks; all on = whole
    # collection, the default). Indented so it reads as a child of card text.
    deck_lbl = QLabel("      from decks:")
    deck_lbl.setStyleSheet("color:#9aa0aa;")
    inc_v.addWidget(deck_lbl)
    deck_scroll = QScrollArea(); deck_scroll.setWidgetResizable(True)
    deck_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    deck_scroll.setFixedHeight(120)
    deck_host = QWidget(); deck_hv = QVBoxLayout(deck_host)
    deck_hv.setContentsMargins(22, 0, 0, 0)
    # Deck tree with "+" subdeck expanders (same widget as the rephrase prompt): tick
    # whole decks or open one to pick specific subdecks. [(checkbox, [own did])].
    try:
        from ..features.reword import _deck_tree_widgets
        deck_nodes = _deck_tree_widgets(_decks_top_level(), deck_hv)
    except Exception as e:
        log("tag prompt deck tree: %s" % e)
        deck_nodes = []
        for _name, _dids in _decks_top_level():
            _dcb = QCheckBox(_name); _dcb.setChecked(True)
            deck_nodes.append((_dcb, _dids)); deck_hv.addWidget(_dcb)
    deck_hv.addStretch()
    deck_scroll.setWidget(deck_host)
    inc_v.addWidget(deck_scroll)

    bmap = _concept_branches()
    branch_order = sorted(bmap, key=lambda b: (-len(bmap[b]), b))
    scroll = QScrollArea(); scroll.setWidgetResizable(True)
    scroll.setFixedHeight(220); scroll.setMinimumWidth(240)
    host = QWidget(); host_v = QVBoxLayout(host)
    branch_cbs = {}
    for b in branch_order:
        cb = QCheckBox("%s (%d)" % (b, len(bmap[b]))); cb.setChecked(True)
        branch_cbs[b] = cb; host_v.addWidget(cb)
    host_v.addStretch()
    scroll.setWidget(host)

    # --- Bank row: label + All-banks checkbox + the two option dropdowns ----
    bank_row = QHBoxLayout()
    bank_row.addWidget(QLabel("Bank:"))
    cb_all = QCheckBox("All banks (%d)" % len(banks)); cb_all.setChecked(True)
    bank_row.addWidget(cb_all)
    bank_row.addSpacing(10)
    bank_row.addWidget(_dropdown("Include in prompt", inc_box))
    blocks_btn = _dropdown("Concept subject blocks", scroll)
    bank_row.addWidget(blocks_btn)
    bank_row.addStretch()
    v.addLayout(bank_row)

    # Bank picker (shown when "All banks" is off): tick whole banks, or open a bank's
    # "+" to tick specific subdecks (its lectures / subbanks).
    from aqt.qt import QTreeWidget, QTreeWidgetItem, QHeaderView
    ROLE = Qt.ItemDataRole.UserRole
    ids = list(banks)
    bank_box = QTreeWidget()
    bank_box.setColumnCount(2)
    bank_box.setHeaderHidden(True)
    bank_box.setRootIsDecorated(False)
    bank_box.setIndentation(16)
    bank_box.setMinimumHeight(150)
    try:
        bank_box.header().setStretchLastSection(False)
        bank_box.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        bank_box.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
    except Exception:
        pass
    bank_box.setStyleSheet("QTreeWidget{background:transparent;border:1px solid "
                           "rgba(255,255,255,0.12);border-radius:6px;}")
    _flags = (Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable
              | Qt.ItemFlag.ItemIsAutoTristate)

    def _add_nodes(parent, nodes, bid, prefix):
        for n in nodes:
            path = (prefix + "::" + n["name"]) if prefix else n["name"]
            it = QTreeWidgetItem(["%s  (%d)" % (n["name"], n["count"]),
                                  "+" if n["children"] else ""])
            it.setFlags(_flags)
            it.setData(0, ROLE, (bid, path))
            it.setCheckState(0, parent.checkState(0))
            parent.addChild(it)
            if n["children"]:
                _add_nodes(it, n["children"], bid, path)

    for k, bid in enumerate(ids):
        meta = banks[bid]
        top = QTreeWidgetItem(["%s  (%s q)" % (meta.get("name", bid), meta.get("count", "?")),
                               ""])
        top.setFlags(_flags)
        top.setData(0, ROLE, (bid, None))
        top.setCheckState(0, Qt.CheckState.Checked if k == 0 else Qt.CheckState.Unchecked)
        bank_box.addTopLevelItem(top)
        try:
            sub = bank_subtree(bid)
        except Exception:
            sub = []
        if sub:
            top.setText(1, "+")
            _add_nodes(top, sub, bid, "")

    def _toggle_expand(item, col):
        if col == 1 and item.childCount():
            item.setExpanded(not item.isExpanded())
            item.setText(1, "−" if item.isExpanded() else "+")
    bank_box.itemClicked.connect(_toggle_expand)
    bank_box.setVisible(False)
    v.addWidget(bank_box)

    def _checked_paths(item):
        """Deepest fully-checked lecture paths under a partially checked node."""
        out = []
        for i in range(item.childCount()):
            ch = item.child(i)
            st = ch.checkState(0)
            if st == Qt.CheckState.Checked:
                out.append(ch.data(0, ROLE)[1])
            elif st == Qt.CheckState.PartiallyChecked:
                out.extend(_checked_paths(ch))
        return out

    est = QLabel(""); est.setStyleSheet("color:#9aa0aa; margin-top:4px;")
    v.addWidget(est)
    # Bottom-of-window cost line (placed just above the buttons below).
    cost = QLabel(""); cost.setWordWrap(True)
    cost.setStyleSheet("color:#9aa0aa; margin: 2px 0 6px 0;")
    cost.setToolTip("Rough: ≈4 characters per token, ~35 reply tokens per question, and "
                    "typical chat-model speeds (reading ~2–6k tokens/s, writing ~40–90/s). "
                    "Actual time depends on the model and how busy it is.")

    def _selection():
        """(bank ids, {bid: [lecture paths]} for partly-picked banks)."""
        if cb_all.isChecked():
            return list(ids), None
        bids, lects = [], {}
        for i in range(bank_box.topLevelItemCount()):
            top = bank_box.topLevelItem(i)
            bid = top.data(0, ROLE)[0]
            st = top.checkState(0)
            if st == Qt.CheckState.Checked:
                bids.append(bid)
            elif st == Qt.CheckState.PartiallyChecked:
                bids.append(bid)
                lects[bid] = _checked_paths(top)
        return bids, (lects or None)

    def _selected_bids():
        return _selection()[0]

    def _params():
        sel_branches = None
        if cb_concepts.isChecked():
            chosen = [b for b, cb in branch_cbs.items() if cb.isChecked()]
            sel_branches = None if len(chosen) == len(branch_cbs) else set(chosen)
        deck_ids = None
        if cb_cardtext.isChecked():
            full = [(cb.checkState() == Qt.CheckState.Checked, dids)
                    for cb, dids in deck_nodes]
            picked = [d for on, dids in full if on for d in dids]
            # All ticked → None (whole collection); a subset → just those (sub)decks.
            if picked and not all(on for on, _d in full):
                deck_ids = picked
        return dict(include_choices=cb_choices.isChecked(),
                    include_answer=cb_answer.isChecked(),
                    concepts=cb_concepts.isChecked(),
                    hutch_on=cb_hutch.isChecked(), aj_on=cb_aj.isChecked(),
                    branches=sel_branches,
                    include_card_text=cb_cardtext.isChecked(),
                    card_text_decks=deck_ids)

    def _build():
        bids, lects = _selection()
        prompt, stats = build_tagging_prompt(bids, lectures=lects, **_params())
        if stats["questions"] == 0:
            showWarning("No questions in the selected bank(s).")
            return None
        return prompt, stats

    def _refresh(*_a):
        blocks_btn.setVisible(cb_concepts.isChecked())   # AnKing-only; hide otherwise
        for cb in branch_cbs.values():
            cb.setEnabled(cb_concepts.isChecked())
        cb_answer.setEnabled(not cb_choices.isChecked())  # choices supersede answer
        deck_lbl.setEnabled(cb_cardtext.isChecked())      # deck picker is a subopt
        deck_scroll.setEnabled(cb_cardtext.isChecked())
        for _dcb, _d in deck_nodes:
            _dcb.setEnabled(cb_cardtext.isChecked())
        try:
            bids, lects = _selection()
            prompt, stats = build_tagging_prompt(bids, lectures=lects, **_params())
        except Exception:
            est.setText(""); return
        extra = ("  · +choices" if cb_choices.isChecked()
                 else "  · +answer" if cb_answer.isChecked() else "")
        if cb_cardtext.isChecked():
            extra += "  · +card text"
        est.setText("%d questions, %d candidates "
                    "(%d concepts + %d Hutch + %d AJ)%s"
                    % (stats["questions"], stats["candidates"],
                       stats["concepts"], stats["hutch"], stats["aj"], extra))
        cost.setText(_tag_prompt_cost_text(len(prompt), stats["questions"]))

    def _toggle_all(on):
        bank_box.setVisible(not on)   # show the radio list only when picking one
        dlg.adjustSize()
        _refresh()

    cb_all.toggled.connect(_toggle_all)
    # Ticking a bank re-checks every subdeck under it (one itemChanged each); rebuild
    # the estimate once per click, not once per child.
    from aqt.qt import QTimer
    _est_timer = QTimer(dlg); _est_timer.setSingleShot(True); _est_timer.setInterval(120)
    _est_timer.timeout.connect(_refresh)
    bank_box.itemChanged.connect(lambda *a: _est_timer.start())
    for w in (cb_concepts, cb_hutch, cb_aj, cb_answer, cb_choices, cb_cardtext,
              *branch_cbs.values(),
              *[cb for cb, _d in deck_nodes]):
        w.toggled.connect(_refresh)
    _refresh()

    def _copy():
        r = _build()
        if not r:
            return
        prompt, stats = r
        QApplication.clipboard().setText(prompt)
        tooltip("Copied: %d questions · %d candidates (%d concepts + %d Hutch + "
                "%d AJ) · ~%d tokens."
                % (stats["questions"], stats["candidates"], stats["concepts"],
                   stats["hutch"], stats["aj"], len(prompt) // 4), period=4200)
        dlg.accept()

    def _save():
        r = _build()
        if not r:
            return
        prompt, stats = r
        path, _ = QFileDialog.getSaveFileName(
            dlg, "Save prompt", "tag-matching-prompt.txt", "Text (*.txt)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(prompt)
        except Exception as e:
            showWarning("Could not save:\n\n%s" % e)
            return
        tooltip("Saved prompt (%d questions)." % stats["questions"], period=3000)
        dlg.accept()

    v.addWidget(cost)
    row = QHBoxLayout()
    close = QPushButton("Close")
    save = QPushButton("Save .txt…")
    copy = QPushButton("Copy to clipboard")
    for b in (save, copy):
        b.setStyleSheet("QPushButton{background-color:#55585e;color:white;"
                        "border:none;padding:5px 12px;border-radius:5px;}"
                        "QPushButton:hover{background-color:#61646b;}")
    row.addWidget(close)
    row.addStretch()
    row.addWidget(save)
    row.addWidget(copy)
    v.addLayout(row)
    close.clicked.connect(dlg.reject)
    save.clicked.connect(_save)
    copy.clicked.connect(_copy)
    dlg.resize(560, 220)
    if _glass is not None:
        def _front():
            try:
                _glass.hide_titlebar_extras(dlg)
                _glass.bring_dialog_to_front(dlg)
            except Exception:
                pass
        from aqt.qt import QTimer
        QTimer.singleShot(0, _front)
    dlg.exec()
    if on_done:
        try:
            on_done()
        except Exception:
            pass


def _split_qid(qid):
    """'bank-id#12' → ('bank-id', 12). Returns (None, None) if malformed."""
    s = str(qid)
    if "#" in s:
        bid, _, ordn = s.rpartition("#")
        try:
            return bid, int(ordn)
        except ValueError:
            return None, None
    return None, None


def _nth_question(qs, n):
    """The n-th (1-based) stem-bearing question in a bank's file order — matches
    the ordinal used when the prompt was built."""
    c = 0
    for q in qs:
        if isinstance(q, dict) and q.get("stem"):
            c += 1
            if c == n:
                return q
    return None


def _parse_results(raw):
    """Parse an AI reply into a list of {"id":…, "tags":[…]} dicts. Tolerates a
    markdown ```json fence, a top-level array, a wrapper object, or JSONL."""
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[A-Za-z]*\n?", "", raw)
        raw = re.sub(r"\n?```$", "", raw).strip()
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            data = data.get("results") or data.get("questions") or list(data.values())
        if isinstance(data, list):
            return [d for d in data if isinstance(d, dict)]
    except json.JSONDecodeError:
        pass
    out = []
    for ln in raw.splitlines():
        ln = ln.strip().rstrip(",")
        if ln.startswith("{"):
            try:
                out.append(json.loads(ln))
            except json.JSONDecodeError:
                pass
    return out


def _resolve_returned_tag(t, valid, concept_idx, lec):
    """An AI-returned tag → the real collection tag(s) to store. Full paths
    (Hutch/AJ, or a full #Subjects path) that exist verbatim are kept as-is; a
    bare concept name (#Subjects leaf) is expanded to its full-path tag(s)."""
    if t in valid:
        return [t]
    k = lec._leaf_key(t.split("::")[-1]) if lec is not None else t.strip().lower()
    return list(concept_idx.get(k, ()))


def _apply_tag_results(data):
    """Write AI-chosen tags back onto bank questions. Concept-leaf names are
    expanded to full-path #Subjects tags; only tags that actually exist in the
    collection are kept (so they line up with real cards). Returns
    (questions_updated, tags_dropped, entries_skipped)."""
    valid = _collection_tags()
    concept_idx = _concept_leaf_index()
    lec = _lectures()
    bank_qs = {bid: (meta.get("dir", ""), _bank_questions(meta.get("dir", "")))
               for bid, meta in list_banks().items()}
    updated = dropped = skipped = 0
    changed = {}
    for entry in data:
        qid = entry.get("id") or entry.get("qid")
        tags = entry.get("tags") or []
        bid, ordn = _split_qid(qid) if qid is not None else (None, None)
        if bid is None or bid not in bank_qs:
            skipped += 1
            continue
        dir_name, qs = bank_qs[bid]
        target = _nth_question(qs, ordn)
        if target is None:
            skipped += 1
            continue
        clean = []
        for x in tags:
            t = str(x).strip()
            if not t:
                continue
            resolved = _resolve_returned_tag(t, valid, concept_idx, lec)
            if resolved:
                clean.extend(resolved)
            else:
                dropped += 1
        if not clean:
            continue
        existing = target.get("tags") or []
        merged = sorted(set(existing) | set(clean))
        if merged != existing:
            target["tags"] = merged
            updated += 1
            changed[bid] = dir_name
    for bid, dir_name in changed.items():
        _rewrite_bank(dir_name, bank_qs[bid][1])
    return updated, dropped, skipped


def apply_tag_results_dialog(on_done=None, path=None):
    """Pick the AI's JSON reply file and apply its tag choices to the banks. Pass
    ``path`` to skip the picker (a file dropped onto the bank list)."""
    from aqt.qt import QFileDialog
    from aqt.utils import tooltip, showWarning
    if not path:
        path, _ = QFileDialog.getOpenFileName(
            mw, "Apply AI tag results", "",
            "AI results (*.json *.jsonl *.txt);;All files (*)")
    if not path:
        return
    try:
        with open(path, encoding="utf-8") as f:
            raw = f.read()
    except Exception as e:
        showWarning("Could not read file:\n\n%s" % e)
        return
    data = _parse_results(raw)
    if not data:
        showWarning('No {"id": …, "tags": […]} entries found in that file.')
        return
    updated, dropped, skipped = _apply_tag_results(data)
    msg = "Applied tags to %d question(s)." % updated
    if dropped:
        msg += "\n%d tag(s) weren't in your collection and were dropped." % dropped
    if skipped:
        msg += "\n%d entr(y/ies) had unknown question ids and were skipped." % skipped
    tooltip(msg, period=4500)
    if on_done:
        try:
            on_done()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Convert a .qb into a real Anki deck — portable substrate that syncs to mobile
# and every platform (no add-on needed on the device). One "Practice::<bank>"
# subdeck per bank; a dedicated note type whose BACK is visually identical to the
# FRONT except the correct choice is highlighted blue. Questions carry their
# assigned #Subjects tags, so they interleave/search alongside the real cards.
# Idempotent: re-converting upserts by a stored QID (keeps scheduling history).
# ---------------------------------------------------------------------------
_MODEL_NAME = "Janki Practice"
# Clicking a choice on the FRONT tints the WHOLE card green (correct) / red
# (wrong), and marks the picked choice (plus the correct one, if the pick was
# wrong). The result is stashed in sessionStorage so the BACK/explanation side can
# re-apply the same full-card tint after the flip (a fresh render loses JS state).
# The correct choice carries .jp-correct in the markup (same class the BACK uses
# for its blue highlight), so the handler just reads it. Locks after one pick.
# Inline-style tinting of a choice box (green/red/blue). Set as inline styles so the
# fill is robust to a stale/older note-type CSS (inline beats a non-!important rule).
_JP_TINT_JS = (
    "if(!window.jankiTint){window.jankiTint=function(el,k){if(!el)return;"
    "if(k==='right'){el.style.background='#2f7d52';el.style.borderColor='#3fae72';"
    "el.style.color='#eafff1';}"
    "else if(k==='wrong'){el.style.background='#a33a3a';el.style.borderColor='#d05a5a';"
    "el.style.color='#ffecec';}"
    "else if(k==='blue'){el.style.background='rgba(74,144,255,0.30)';"
    "el.style.borderColor='rgba(74,144,255,0.65)';el.style.color='#dbe8ff';}"
    "el.style.fontWeight='600';};}"
)
# MOBILE only: if every visible choice fits on a single line, bump the choice font a
# little for readability (short A/B/C/D answers look cramped at the base size on a
# phone). Guarded so it never wraps: if the larger size pushes any choice onto a
# second line, it reverts. Desktop (add-on sets jankiPracticeAutoFlip) is untouched.
# Choices keep ONE size on both sides. (The old mobile "bump single-line choices up"
# re-measured on the back, where the collapsed choices changed the result, so the
# answers resized as the explanation appeared.) Kept as a function that only clears
# the class, because existing templates call it.
_JP_SIZE_JS = (
    "if(!window.jankiSizeChoices){window.jankiSizeChoices=function(){"
    "var box=document.getElementById('jp-choices');if(box)box.classList.remove('jp-big');"
    "};}"
)
# Correct answer is stored in the editable {{Answer}} field (a letter A–F, or a
# 1-based number) and rendered into a hidden #jp-answer element. This marks the
# matching choice .jp-correct AT RENDER TIME, so editing the Answer field in Anki's
# note editor (or the Janki editor) changes which choice is right everywhere —
# front tint, back highlight, and grading — with no rebuild. If the field is empty
# (older cards not yet re-converted) the baked .jp-correct class is left as-is.
_JP_ANSWER_JS = (
    "if(!window.jankiMarkCorrect){window.jankiMarkCorrect=function(){"
    "var box=document.getElementById('jp-choices');"
    "var ans=document.getElementById('jp-answer');"
    "if(!box||!ans)return;var v=(ans.textContent||'').trim();if(!v)return;"
    "var cs=box.querySelectorAll('.jp-choice');var idx=-1;"
    "if(/^[A-Za-z]$/.test(v)){idx=v.toUpperCase().charCodeAt(0)-65;}"
    "else{var n=parseInt(v,10);if(!isNaN(n))idx=n-1;}"
    "if(idx<0||idx>=cs.length)return;"
    "for(var i=0;i<cs.length;i++)cs[i].classList.remove('jp-correct');"
    "cs[idx].classList.add('jp-correct');};}"
)
# "Show original slide" toggle: swaps the (possibly mis-parsed) question text/choices
# for the stored source-slide image, as a fallback. The button is baked into the card
# template (so it works on AnkiMobile too) and positioned by CSS — bottom-left on
# desktop, bottom-center on mobile. State persists across cards via sessionStorage;
# stopPropagation so tapping it never flips the card.
_JP_SLIDE_JS = (
    # Before anything renders: re-mark slide mode on <html> from the saved preference.
    "try{if(sessionStorage.getItem('jp_show_slide')==='1')"
    "document.documentElement.classList.add('jp-slide-mode');}catch(_){}"
    "if(!window.jankiApplySlide){"
    "window.jankiApplySlide=function(open){"
    # Render the slide(s) into a single BODY-LEVEL overlay (#jp-slide-ov, position:fixed
    # inset:0) — appended to <body> so it escapes the card's zoom/vh/centering layout
    # entirely. Images are FIT to the viewport (flex-centered, object-fit:contain, no
    # scroll). On the ANSWER side both the question AND answer slides show at once,
    # stacked and each capped to ~half height so both fit without scrolling.
    "var q=document.getElementById('jp-slide');"
    "var a=document.getElementById('jp-ans-slide');"
    "if(!q&&!a)return;"                                 # no slide on this card → no-op
    "var isBack=!!document.querySelector('.jp-answered');"
    "var qi=q?q.querySelector('img'):null;"
    "var ai=a?a.querySelector('img'):null;"
    "if(q)q.style.display='none';if(a)a.style.display='none';"  # only render via overlay
    "var ov=document.getElementById('jp-slide-ov');"
    # Slide MODE also lives on <html> (AnkiMobile rewrites <body>'s classes on every
    # card/reveal, which let the text flash through between renders). With it, CSS hides
    # the text from the very first paint of any card that has a slide.
    "try{document.documentElement.classList.toggle('jp-slide-mode',!!open);}catch(_){}"
    # Closing: fade the overlay out (the text is already revealed underneath it), then hide.
    "if(!open){if(ov&&ov.style.display!=='none'){"
    "ov.className=ov.className.replace(' jp-anim','')+' jp-closing';"
    "clearTimeout(ov._jpct);ov._jpct=setTimeout(function(){"
    "if(!document.documentElement.classList.contains('jp-slide-mode'))ov.style.display='none';"
    "ov.classList.remove('jp-closing');},160);}"
    "document.body.classList.remove('jp-slide-open');}"        # reveal the card text
    "else{"
    # Card with an answer slide → two fixed half-height slots from the FRONT on (the empty
    # bottom slot is reserved), so the question slide keeps its size and place on reveal and
    # only the answer slide fades in. #jp-has-ans marks the answer slide on the front.
    "var two=!!(qi&&(ai||document.getElementById('jp-has-ans')));"
    "var s0=(qi&&qi.src)?qi.src:((!qi&&ai&&ai.src)?ai.src:'');"
    "var s1=(two&&isBack&&ai&&ai.src)?ai.src:'';"
    "var srcs=[];if(s0)srcs.push(s0);if(s1)srcs.push(s1);"
    # Enter slide mode as soon as the card HAS a slide (q||a already checked above) —
    # cover the text with the opaque overlay + hide #qa IMMEDIATELY, even before the
    # image src has resolved. Anki rewrites document.body.className on every card render,
    # wiping jp-slide-open, so we must re-add it here each time; and the image can lag a
    # frame, so we show the overlay first (opaque) and fill/refresh it when srcs arrive.
    "if(!ov){ov=document.createElement('div');ov.id='jp-slide-ov';"
    "document.body.appendChild(ov);}"
    "else if(ov.parentNode!==document.body)document.body.appendChild(ov);"
    "clearTimeout(ov._jpct);"                                  # reopened mid-fade-out
    "var anim=!!window.__jpAnimNext;window.__jpAnimNext=false;"
    "ov.className='jp-slide-ov'+(two?' jp-two':'')+(anim?' jp-anim':'');"
    "document.body.classList.add('jp-slide-open');"          # hide card text NOW
    "ov.style.display='flex';"
    # One slot per slide. A slot whose image changed (next card) fades the old one out and
    # the new one in once loaded; an unchanged slot is left alone (no reload, no fade).
    # The overlay stays opaque, so card text never flashes through between slides.
    "var n=two?2:1;"
    "if(ov._jpn!==n){ov.innerHTML='';for(var k=0;k<n;k++){var sd=document.createElement('div');"
    "sd.className='jp-slot';ov.appendChild(sd);}ov._jpn=n;}"
    # delay: hold this slot's fade-in so the answer fades in AFTER the question when both
    # arrive together (a fresh overlay on the back).
    "var setSlot=function(d,src,delay){if(!d||(d._jpsrc||'')===src)return false;d._jpsrc=src;"
    "var old=d.querySelector('img');"
    "var put=function(){if(d._jpsrc!==src)return;d.innerHTML='';if(!src)return;"
    "var im=document.createElement('img');im.style.opacity='0';"
    "var shown=false,t0=Date.now();var show=function(){if(shown)return;shown=true;"
    "var w=Math.max(0,(delay||0)-(Date.now()-t0));"
    "setTimeout(function(){im.style.opacity='';},w);};"
    "im.onload=show;im.onerror=show;setTimeout(show,400);im.src=src;d.appendChild(im);"
    # Commit opacity 0 now: a cached image can load before the next frame, and without
    # this the browser never sees the 0 and the fade is skipped.
    "try{getComputedStyle(im).opacity;}catch(_){}};"
    "clearTimeout(d._jpft);"
    "if(old&&!anim){old.classList.add('jp-out');d._jpft=setTimeout(put,120);}else put();"
    "return true;};"
    "var q0=s0?setSlot(ov.children[0],s0,0):false;"
    "if(n>1)setSlot(ov.children[1],s1,q0?220:0);"
    # Replay the fade/slide-up in (same jpSlideUp the answer slides + photos use) each
    # time it opens — reflow between animation:none and '' restarts the CSS animation.
    "if(anim){ov.style.animation='none';void ov.offsetWidth;ov.style.animation='';}"
    # Anki re-applies document.body.className a beat AFTER this runs on a fresh card,
    # stripping jp-slide-open (so the text reappeared on subsequent cards). Reassert the
    # class + overlay on the next frames — no animation replay, just re-hide the text.
    "var reOpen=function(){try{if(sessionStorage.getItem('jp_show_slide')!=='1')return;}"
    "catch(_){}"
    # the reviewer may have moved on to a non-practice card (Ctrl+Z out of an inline
    # question) before this fires — never re-hide a card that has no slide
    "if(!document.getElementById('jp-slide')&&!document.getElementById('jp-ans-slide'))return;"
    "document.body.classList.add('jp-slide-open');if(ov)ov.style.display='flex';};"
    "try{requestAnimationFrame(reOpen);}catch(_){}"
    "setTimeout(reOpen,50);setTimeout(reOpen,150);setTimeout(reOpen,400);"
    # If the image wasn't ready yet, re-run shortly so the overlay gets its picture.
    "if(!srcs.length){setTimeout(function(){window.jankiApplySlide(true);},80);"
    "setTimeout(function(){window.jankiApplySlide(true);},250);}}"
    "var btn=document.getElementById('jp-slide-btn');"
    "if(btn)btn.textContent=open?'Show question':'Show original slide';"
    # slide OPEN → keep the button visible; slide closed (desktop) → hover-reveal only
    "try{window.__jpSlideOpen=open;if(btn){var _m=/(mobile|iphone|ipad|ipod|android)/i.test("
    "(document.body&&document.body.className||'')+' '+(document.documentElement&&"
    "document.documentElement.className||''));if(open){btn.style.opacity='0.55';"
    "btn.style.pointerEvents='auto';}else if(!_m){btn.style.opacity='0';"
    "btn.style.pointerEvents='none';}}}catch(_){}"
    # Showing the slide = the parse is untrusted → restore Anki's real Again/Hard/
    # Good/Easy to self-grade; put the binary Continue back in normal mode.
    "try{if(typeof pycmd!=='undefined')pycmd('janki-slide:'+(open?'1':'0'));}catch(_){}};"
    "window.jankiToggleSlide=function(){"
    "var cur=false;try{cur=sessionStorage.getItem('jp_show_slide')==='1';}catch(_){}"
    "var nw=!cur;try{sessionStorage.setItem('jp_show_slide',nw?'1':'0');}catch(_){}"
    "window.__jpAnimNext=nw;window.jankiApplySlide(nw);};"
    "window.jankiSlideInit=function(){"
    # Only when this card has a stored slide (#jp-slide or #jp-ans-slide).
    "var has=!!(document.getElementById('jp-slide')||"
    "document.getElementById('jp-ans-slide'));"
    "var btn=document.getElementById('jp-slide-btn');"
    "if(!has){if(btn&&btn.parentNode)btn.parentNode.removeChild(btn);return;}"
    # Create the button in JS and attach it to <body> (NOT inside #qa/.card): that
    # escapes any transformed ancestor, so position:fixed pins to the real viewport
    # — the reliable way to reach the screen bottom on AnkiMobile. Persists across
    # card renders (it lives outside #qa), so there's never a duplicate.
    "if(!btn){btn=document.createElement('button');btn.id='jp-slide-btn';"
    "btn.type='button';btn.className='jp-slide-btn';document.body.appendChild(btn);}"
    "else if(btn.parentNode!==document.body){document.body.appendChild(btn);}"
    "if(!btn._jpwired){btn._jpwired=true;"
    "var go=function(e){if(e){if(e.preventDefault)e.preventDefault();"
    "if(e.stopPropagation)e.stopPropagation();}window.jankiToggleSlide();};"
    "btn.addEventListener('click',go);btn.addEventListener('touchend',go,{passive:false});}"
    # MOBILE: AnkiMobile/WKWebView often anchors position:fixed to the card content
    # (not the viewport), so the button rides up with a short card. Pin it to the LIVE
    # viewport bottom in document coords via visualViewport, re-placed on scroll/resize.
    "var isMob=/(mobile|iphone|ipad|ipod|android)/i.test("
    "(document.body&&document.body.className||'')+' '+"
    "(document.documentElement&&document.documentElement.className||''));"
    "if(isMob&&!btn._jpmob){btn._jpmob=true;"
    # Measure against the button's REAL containing block (top:0 → its viewport y) instead
    # of assuming document coords: when <body> has a margin/transform, sy+vh overshot the
    # page end, grew the document, and each scroll re-placed it lower — a page that
    # opened scrolled down and kept scrolling on short questions.
    "var place=function(){var vv=window.visualViewport;"
    "var vh=vv?vv.height:window.innerHeight;var voff=vv?vv.offsetTop:0;"
    "btn.style.position='absolute';btn.style.bottom='auto';btn.style.left='50%';"
    "btn.style.transform='translateX(-50%)';btn.style.top='0px';"
    "var r=btn.getBoundingClientRect();"
    "var s=(btn.offsetHeight&&r.height)?r.height/btn.offsetHeight:1;"
    "var t=(voff+vh-r.height-18-r.top)/(s||1);"
    "btn.style.top=Math.max(0,t)+'px';};"
    "btn._jpplace=place;"
    "window.addEventListener('scroll',place,{passive:true});"
    "window.addEventListener('resize',place);"
    "if(window.visualViewport){visualViewport.addEventListener('resize',place);"
    "visualViewport.addEventListener('scroll',place);}"
    "setTimeout(place,0);setTimeout(place,300);}"
    "else if(isMob&&btn._jpplace){setTimeout(btn._jpplace,0);}"
    # DESKTOP: hover-reveal — hide the button until the cursor is near the bottom-left corner
    # (mirrors the reword bar). Mobile keeps it visible (no hover there).
    "if(!isMob){"
    # Force the minimal reword-toggle look INLINE (beats the inherited serif card font without
    # depending on the note-type CSS deploy or a stylesheet override winning specificity).
    "btn.style.fontSize='14.5px';"
    "btn.style.fontFamily=\"-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif\";"
    "if(!btn._jphover){btn._jphover=true;btn.style.opacity='0';btn.style.pointerEvents='none';}"
    "if(!window.__jpSlideHoverBound){window.__jpSlideHoverBound=true;"
    "document.addEventListener('mousemove',function(e){"
    "var b=document.getElementById('jp-slide-btn');if(!b)return;"
    "if(window.__jpSlideOpen){b.style.opacity='0.55';b.style.pointerEvents='auto';return;}"
    "var near=(e.clientX<290&&e.clientY>window.innerHeight-118);"
    "b.style.opacity=near?'0.55':'0';b.style.pointerEvents=near?'auto':'none';});}}"
    "var rem=false;try{rem=sessionStorage.getItem('jp_show_slide')==='1';}catch(_){}"
    "window.jankiApplySlide(rem);};}"
)
_FRONT_JS = (
    "(function(){if(document.querySelector('.jp-answered'))return;"  # back re-runs this; skip it
    # a previous back held the card in place with a relative offset: clear it
    "try{var _q0=document.getElementById('qa');if(_q0&&_q0.__jpHold){_q0.style.removeProperty('top');"
    "_q0.style.removeProperty('position');_q0.__jpHold=0;}}catch(e){}"
    "var box=document.getElementById('jp-choices');if(!box)return;"
    + _JP_ANSWER_JS + "window.jankiMarkCorrect();"
    + _JP_SLIDE_JS + "window.jankiSlideInit();"
    # Mobile: a new question starts at the top (AnkiMobile can carry the previous
    # card's scroll offset into the next render).
    "try{if(/(mobile|iphone|ipad|ipod|android)/i.test(document.body.className+' '+"
    "document.documentElement.className))window.scrollTo(0,0);}catch(_){}"
    # Tint a choice box via INLINE styles (not just a class) so the fill shows even
    # when an older/stale note-type CSS is deployed — inline beats a non-!important
    # stylesheet rule, so the box always colours in step with the whole-card tint.
    + _JP_TINT_JS +
    _JP_SIZE_JS +
    "try{sessionStorage.removeItem('jp_result');}catch(e){}"          # fresh question
    # Record where the stem sits once the front is laid out (and after a resize), so the
    # back can hold it there however the answer is shown: a pick re-records it at flip
    # time, but Space / the Show Answer button never ran that, and the back then sat at
    # the top of the screen.
    "if(!window.__jpWrapPin)window.__jpWrapPin=function(q){if(!q.__jkSP||q.__jkSP.__jpw)return;"
    "var o=q.__jkSP,w=function(p,v,pr){var P=window.__jpPinned;"
    "if(p==='margin-top'&&P&&((P.el&&P.el.isConnected)||(P.until&&performance.now()<P.until)))v=P.v;"
    "return o(p,v,pr);};w.__jpw=1;q.__jkSP=w;};"
    "(function(){function sv(){try{var s=document.querySelector('.jp-stem');"
    "if(s&&!document.querySelector('.jp-answered'))"
    "sessionStorage.setItem('jp_stem_top',s.getBoundingClientRect().top);}catch(e){}}"
    "try{sessionStorage.removeItem('jp_stem_top');}catch(e){}"
    "setTimeout(sv,350);setTimeout(sv,900);window.__jpSv=sv;"
    "if(!window.__jpSvR){window.__jpSvR=1;window.addEventListener('resize',function(){"
    "window.__jpSv&&window.__jpSv();});}})();"
    "try{sessionStorage.removeItem('jp_pick');}catch(e){}"            # fresh question
    "try{sessionStorage.removeItem('jp_dropped');}catch(e){}"         # remote-mode drop
    "window.__jpRemoteDone=false;"                                     # arm remote setup for this card
    # Drop any remote-mode key handler left over from the previous card (the document
    # persists across reviewer cards, so a stale keydown listener would accumulate).
    "if(window.__jpRemoteKey){document.removeEventListener('keydown',window.__jpRemoteKey,true);"
    "window.__jpRemoteKey=null;}"
    # Drop the previous card's binary-grade Continue key handler (document persists), so
    # Space on this question can't grade the card that just left.
    "if(window.__jpContKey){document.removeEventListener('keydown',window.__jpContKey,true);"
    "window.__jpContKey=null;}"
    "var cs=box.querySelectorAll('.jp-choice');var done=false;"
    "cs.forEach(function(el,idx){el.classList.add('jp-clickable');"
    "var pick=function(){if(done)return;done=true;"
    "box.classList.add('jp-locked');"
    "var ok=el.classList.contains('jp-correct');el.classList.add('jp-picked');"
    "el.classList.add(ok?'jp-right':'jp-wrong');window.jankiTint(el,ok?'right':'wrong');"
    "var card=el.closest('.card')||document.body;"
    # Whole-card fill only on DESKTOP (the add-on sets jankiPracticeAutoFlip). On a
    # full-screen mobile card it becomes a full-screen wash, so there we tint just the
    # answer boxes.
    "if(typeof window.jankiPracticeAutoFlip!=='undefined')"
    "card.classList.add(ok?'jp-fill-right':'jp-fill-wrong');"
    "try{sessionStorage.setItem('jp_result',ok?'right':'wrong');"
    "sessionStorage.setItem('jp_pick',idx);"
    # Binary grading: the pick IS the grade — stash the ease the back's Continue will
    # apply (correct → Easy 4, wrong → jankiPracticeWrongEase, default 2 = Hard).
    "if(window.jankiPracticeBinaryGrade!==false){"
    "sessionStorage.setItem('jp_autoease',ok?4:(window.jankiPracticeWrongEase||2));}"
    # Record the stem's on-screen position at flip time so the back can glide the
    # card from here to its new (re-centred) spot instead of jumping.
    "var _stp=document.querySelector('.jp-stem');"
    "if(_stp)sessionStorage.setItem('jp_stem_top',_stp.getBoundingClientRect().top);"
    # Pin #qa's margin now, so the back's FIRST frame isn't drawn re-centred (a one-frame
    # flicker before the back's own pin). Card centring sets margin-top through
    # q.__jkSP; while a pin is live it keeps the pinned value instead: the front's for
    # 1.5 s (the back replaces it), the back's while its stem is on screen.
    "var _fq=document.getElementById('qa');if(_fq&&_fq.__jkSP){var _fv=getComputedStyle(_fq).marginTop;"
    "window.__jpPinned={v:_fv,until:performance.now()+1500};window.__jpWrapPin(_fq);"
    "_fq.__jkSP('margin-top',_fv,'important');}}catch(e){}"
    "if(!ok){var r=box.querySelector('.jp-choice.jp-correct');"
    "if(r){r.classList.add('jp-reveal-blue');window.jankiTint(r,'blue');}}"
    # After the pick registers, optionally flip to the back (explanation) so a
    # tap/click both grades AND reveals. Gated on window.jankiPracticeAutoFlip (set
    # by the add-on from config; default ON when unset, so it also works on synced
    # devices). Small delay lets the green/red tint show before the flip.
    # Flip to the back if auto-flip is on OR binary grading is on (binary needs the
    # back so its Continue can grade with the stashed ease).
    "if((window.jankiPracticeAutoFlip!==false||window.jankiPracticeBinaryGrade!==false)"
    "&&typeof pycmd!=='undefined'){"
    "var dly=(typeof window.jankiPracticeFlipDelay==='number')?window.jankiPracticeFlipDelay:600;"
    "setTimeout(function(){try{pycmd('ans');}catch(e){}},dly);}};"
    # Register click (desktop) AND touch (AnkiMobile — a `click` on a plain <div>
    # is unreliable in iOS WebKit, which is why taps 'don't read'). preventDefault
    # on touchend suppresses the synthesized ghost click; the `done` flag guards
    # against any double-fire regardless.
    "el.__jpPick=pick;"                                    # remote/keyboard can trigger it
    "el.addEventListener('click',pick);"
    "el.addEventListener('touchend',function(ev){"
    "if(ev&&ev.cancelable)ev.preventDefault();pick();},false);"
    "});"
    # Remote mode: with a 4-button Anki remote, drop one random WRONG choice so exactly
    # four remain, and let A/B/C/D (or 1/2/3/4) pick them — the button-press runs the
    # SAME pick() as a click, so it visualises identically (box tint + card fill + flip).
    "var setupRemote=function(){"
    "if(window.__jpRemoteDone)return;window.__jpRemoteDone=true;"      # idempotent per card
    "var arr=Array.prototype.slice.call(cs);var wrong=[];"
    "for(var i=0;i<arr.length;i++){if(!arr[i].classList.contains('jp-correct'))wrong.push(i);}"
    # never drop the correct answer; remember which one so the BACK hides the same box
    # (front/back choice indices stay aligned).
    "if(arr.length>4&&wrong.length){var drop=wrong[Math.floor(Math.random()*wrong.length)];"
    "arr[drop].classList.add('jp-dropped');arr[drop].style.display='none';"
    "try{sessionStorage.setItem('jp_dropped',drop);}catch(e){}}"
    # relabel the still-visible choices A,B,C,D and collect them in visible order
    "var vis=[],L=0;for(var j=0;j<arr.length;j++){"
    "if(arr[j].classList.contains('jp-dropped'))continue;"
    "var lt=arr[j].querySelector('.jp-letter');if(lt)lt.textContent=String.fromCharCode(65+L)+'.';"
    "vis.push(arr[j]);L++;}"
    # Hook the add-on calls from Python when a controller/remote face button is
    # pressed (the 8bitdo drives Anki via Python, not DOM keys): pick the n-th
    # visible choice, running the SAME pick() a click/keypress would.
    "window.jankiPickVisible=function(n){if(vis[n]&&vis[n].__jpPick)vis[n].__jpPick();};"
    # A/1 -> 1st visible, B/2 -> 2nd, C/3 -> 3rd, D/4 -> 4th. Question side only (on the
    # back, keys 1-4 must stay Anki's native grading).
    "var onKey=function(ev){if(done)return;"
    "if(document.querySelector('.jp-answered'))return;"
    "var k=(ev.key||'').toLowerCase();var n=-1;if(k.length!==1)return;"
    "if(k>='1'&&k<='4')n=k.charCodeAt(0)-49;else if(k>='a'&&k<='d')n=k.charCodeAt(0)-97;"
    "if(n<0||n>=vis.length)return;"
    "if(ev.preventDefault)ev.preventDefault();if(ev.stopPropagation)ev.stopPropagation();"
    "if(vis[n].__jpPick)vis[n].__jpPick();};"
    "if(window.__jpRemoteKey)document.removeEventListener('keydown',window.__jpRemoteKey,true);"
    "window.__jpRemoteKey=onKey;document.addEventListener('keydown',onKey,true);};"
    # Expose setupRemote so apply_practice_prefs can call it DIRECTLY (deterministic)
    # once it knows a remote is connected — no longer relying on the poll race below.
    "window.jankiSetupRemote=setupRemote;"
    # The add-on pushes window.jankiPracticeRemoteMode via apply_practice_prefs, which
    # may land a frame or two after this template script runs — so if it's not set yet,
    # poll (up to ~2s) as a fallback. On mobile (flag never set) this just times out.
    "if(window.jankiPracticeRemoteMode===true){setupRemote();}"
    "else if(window.jankiPracticeRemoteMode===undefined){var tr=0;var iv=setInterval(function(){"
    "tr++;if(window.jankiPracticeRemoteMode===true){clearInterval(iv);setupRemote();}"
    "else if(window.jankiPracticeRemoteMode===false||tr>50){clearInterval(iv);}},40);}"
    # Mobile: size up single-line choices once layout settles.
    "if(window.requestAnimationFrame){requestAnimationFrame(function(){"
    "requestAnimationFrame(window.jankiSizeChoices);});}else{setTimeout(window.jankiSizeChoices,60);}"
    "})();"
)
# On the back, re-apply the front pick (the back is a fresh render of FrontSide, so
# the click-applied classes are gone): re-tint the whole card AND re-mark the
# choices. The correct answer always shows green; on a miss the choice you picked
# shows red too, so you see both your answer and the right one.
_BACK_JS = (
    "(function(){"
    + _JP_TINT_JS +
    _JP_SIZE_JS +
    _JP_ANSWER_JS + "window.jankiMarkCorrect();"   # correct from editable {{Answer}}
    + _JP_SLIDE_JS + "window.jankiSlideInit();"
    # Tap helper: bind an action to BOTH touch (AnkiMobile) and click (desktop)
    # without double-firing OR triggering AnkiMobile's tap-to-advance gesture. We
    # swallow touchstart+touchend (preventDefault + stopPropagation) so the tap never
    # reaches Anki's native gesture (which was flipping to the next card); the
    # time-guard drops any ghost click that slips through right after a tap.
    "if(!window.jankiTap){window.jankiTap=function(el,fn){var t=0;"
    "var eat=function(ev){if(ev){if(ev.cancelable)ev.preventDefault();ev.stopPropagation();}};"
    "el.addEventListener('touchstart',eat,{passive:false});"
    "el.addEventListener('touchend',function(ev){eat(ev);t=Date.now();fn();},{passive:false});"
    "el.addEventListener('click',function(ev){if(ev)ev.stopPropagation();"
    "if(Date.now()-t<500)return;fn();});};}"
    # Explanation show/hide toggle (works regardless of whether a choice was
    # clicked, so it's wired before the answer-state check below).
    "var tb=document.getElementById('jp-explain-toggle');"
    "var eb=document.getElementById('jp-explain-body');"
    "var eh=document.querySelector('.jp-explain-h');"
    "if(eb&&!eb.__jkw){eb.__jkw=1;"
    # FLIP: run a layout change (fn) and glide the prompt/answers block (.jp-answered)
    # from its old position to the new one — so when the explanation appears/hides and
    # the (centred) content re-flows, the prompt/answers slide smoothly instead of
    # jumping. No-op when top-aligned (delta 0).
    "var flip=function(fn){var ans=document.querySelector('.jp-answered');"
    "var first=ans?ans.getBoundingClientRect().top:0;fn();"
    "if(ans){var last=ans.getBoundingClientRect().top;var dy=first-last;"
    "if(dy){try{ans.animate([{transform:'translateY('+dy+'px)'},{transform:'translateY(0)'}],"
    "{duration:320,easing:'cubic-bezier(0.645,0.045,0.355,1)'});}catch(e){}}}};"
    "var tog=function(){"
    "var hidden=eb.style.display==='none';"
    "if(hidden){flip(function(){eb.style.display='';});"
    "eb.style.animation='none';void eb.offsetHeight;"
    "eb.style.animation='jpSlideUp .3s ease-out';}"               # slide/fade in
    "else{eb.style.animation='jpSlideDown .25s ease-in forwards';" # slide/fade out
    "setTimeout(function(){flip(function(){eb.style.display='none';});"
    "eb.style.animation='';},240);}"
    "if(tb){tb.textContent=hidden?'\\u2212':'+';"
    "tb.setAttribute('aria-expanded',hidden?'true':'false');}"
    "try{sessionStorage.setItem('jp_show_exp',hidden?'1':'0');}catch(e){}};"  # remember across cards
    # clicking/tapping ANYWHERE in the header row (title or +/- button) toggles it
    "if(eh)window.jankiTap(eh,tog);}"
    # Default show/hide for the explanation: the remembered per-session state if set,
    # else the config default.
    "var showExp;try{var _se=sessionStorage.getItem('jp_show_exp');"
    "showExp=(_se===null)?(window.jankiPracticeShowExplanation!==false):(_se==='1');}"
    "catch(e){showExp=window.jankiPracticeShowExplanation!==false;}"
    "if(eb)eb.style.display=showExp?'':'none';"
    "if(tb){tb.textContent=showExp?'\\u2212':'+';"
    "tb.setAttribute('aria-expanded',showExp?'true':'false');}"
    "var r,pk;try{r=sessionStorage.getItem('jp_result');"
    "pk=parseInt(sessionStorage.getItem('jp_pick'),10);}catch(e){}"
    # Shown without a pick (Space / Show Answer): nothing folds; just hold the stem where
    # the front had it (it jumped to the top of the screen)
    # Only while the card is centred (Janki's card centring adds #__janki_focus): a
    # top-aligned card already sits where the front had it, and this re-pin + lift made
    # it dip and slide back up on every Space
    "if(!r){try{var _q3=document.getElementById('qa'),_s3=document.querySelector('.jp-stem'),"
    "_f3=parseFloat(sessionStorage.getItem('jp_stem_top'));"
    "if(_q3&&_s3&&!isNaN(_f3)&&document.getElementById('__janki_focus')){var _d3=_f3-_s3.getBoundingClientRect().top,"
    "_t3=Math.max(12,window.__jkFitPad||0),_r3=_q3.getBoundingClientRect();"
    "if(_r3.top+_d3<_t3)_d3=_t3-_r3.top;"
    # then the whole card glides up as far as needed to bring the explanation on screen
    # (never above the top padding)
    "var _up=Math.max(0,Math.min(_r3.bottom+_d3-(window.innerHeight-12),_r3.top+_d3-_t3));"
    "_d3-=_up;"
    "var _m3=Math.max(0,parseFloat(getComputedStyle(_q3).marginTop)+_d3)+'px';"
    "window.__jpPinned={v:_m3,el:_s3};window.__jpWrapPin&&window.__jpWrapPin(_q3);"
    "_q3.style.setProperty('transition','none','important');"
    "(_q3.__jkSP||_q3.style.setProperty.bind(_q3.style))('margin-top',_m3,'important');"
    "void _q3.offsetHeight;_q3.style.removeProperty('transition');"
    "if(_up>1)try{_q3.animate([{transform:'translateY('+_up+'px)'},{transform:'translateY(0)'}],"
    "{duration:300,easing:'cubic-bezier(0.645,0.045,0.355,1)'});}catch(e){}}"
    "sessionStorage.removeItem('jp_stem_top');}catch(e){}}"
    # …then, like after a pick, only the correct answer stays (blue: no pick to be right
    # or wrong about); the others fold away behind "Other answers"
    "var noPick=!r;"
    "var card=document.querySelector('.card')||document.body;"
    # Whole-card fill only on DESKTOP (see front) — mobile tints just the boxes.
    "if(typeof window.jankiPracticeAutoFlip!=='undefined'&&!noPick)"
    "card.classList.add(r==='right'?'jp-fill-right':'jp-fill-wrong');"
    "var box=document.getElementById('jp-choices');if(!box)return;"
    "box.classList.add('jp-locked');"
    "var cs=box.querySelectorAll('.jp-choice');"
    # Remote mode: hide the SAME wrong choice the front dropped and relabel the visible
    # boxes A,B,C,D so the back matches the four-option front. Keyed off jp_dropped (set
    # by the front only in remote mode) so it's independent of any window-flag race.
    "var _drp=-1;try{_drp=parseInt(sessionStorage.getItem('jp_dropped'),10);}catch(e){}"
    "var _rem=(!isNaN(_drp)&&_drp>=0);"
    "if(_rem&&cs[_drp]){cs[_drp].classList.add('jp-dropped');cs[_drp].style.display='none';}"
    "if(_rem){var _bl=0;for(var _bi=0;_bi<cs.length;_bi++){"
    "if(cs[_bi].classList.contains('jp-dropped'))continue;"
    "var _blt=cs[_bi].querySelector('.jp-letter');"
    "if(_blt)_blt.textContent=String.fromCharCode(65+_bl)+'.';_bl++;}}"
    "var cor=box.querySelector('.jp-choice.jp-correct');"
    # correct answer: green when you got it right, BLUE when you got it wrong
    "if(cor){cor.classList.add(r==='right'?'jp-reveal':'jp-reveal-blue','jp-picked');"
    "if(window.jankiTint)window.jankiTint(cor,r==='right'?'right':'blue');}"
    "if(!isNaN(pk)&&cs[pk]){cs[pk].classList.add('jp-picked');" # your pick → green if right, red if wrong
    "cs[pk].classList.add(r==='right'?'jp-right':'jp-wrong');"
    "window.jankiTint(cs[pk],r==='right'?'right':'wrong');}"
    # Collapse/expand helpers (on window so a settings toggle can reuse them). Each
    # measures the element's height so max-height can actually transition (auto→0
    # would snap). Collapse = fade out + shrink; the remaining choices reflow up.
    "if(!window.jankiCollapse){window.jankiCollapse=function(el){"
    "el.style.maxHeight=el.scrollHeight+'px';void el.offsetHeight;"
    "el.classList.add('jp-collapsed');};}"
    "if(!window.jankiExpand){window.jankiExpand=function(el){"
    "el.style.maxHeight='0px';el.classList.remove('jp-collapsed');void el.offsetHeight;"
    "el.style.maxHeight=el.scrollHeight+'px';"
    "setTimeout(function(){if(!el.classList.contains('jp-collapsed'))el.style.maxHeight='';},420);};}"
    # Mark the irrelevant choices (neither your pick nor the correct answer) and add
    # an "Other answers" toggle. Default state from config.
    # No correct answer (incomplete parse): nothing to single out — keep every choice
    "var others=[];if(cor)for(var i=0;i<cs.length;i++){"
    "if(!cs[i].classList.contains('jp-picked')&&!cs[i].classList.contains('jp-dropped')){"
    "cs[i].classList.add('jp-other');others.push(cs[i]);}}"
    # remembered per-session state if set, else the config default
    "var showAll;try{var _sa=sessionStorage.getItem('jp_show_all');"
    "showAll=(_sa===null)?(window.jankiPracticeShowAllAnswers===true):(_sa==='1');}"
    "catch(e){showAll=window.jankiPracticeShowAllAnswers===true;}"
    "if(showAll){box.classList.add('jp-show-others');}"
    # A beat after the back appears, fade the non-relevant out + slide the remaining
    # choices up (animated collapse). The choices sit BELOW the stem, so in the normal
    # top-aligned layout the stem doesn't move — only the answers animate.
    "else{setTimeout(function(){others.forEach(window.jankiCollapse);},220);}"
    "if(others.length&&!document.getElementById('jp-others-toggle')){"
    "var ob=document.createElement('div');ob.className='jp-others-link';"
    "ob.id='jp-others-toggle';ob.setAttribute('role','button');"
    "ob.textContent=showAll?'Hide other answers':'Other answers';"
    "ob.setAttribute('aria-expanded',showAll?'true':'false');"
    "box.parentNode.insertBefore(ob,box.nextSibling);"    # below the visible answers
    "window.jankiTap(ob,function(){"
    "var shown=box.classList.toggle('jp-show-others');"
    "others.forEach(shown?window.jankiExpand:window.jankiCollapse);"
    "ob.textContent=shown?'Hide other answers':'Other answers';"
    "ob.setAttribute('aria-expanded',shown?'true':'false');"
    "try{sessionStorage.setItem('jp_show_all',shown?'1':'0');}catch(e){}});}"  # remember across cards
    # Cross-flip glide: the back's layout (collapsed choices + explanation) centres
    # differently from the front, so the prompt would JUMP on the flip. Start the
    # card at the front's stem position and animate it to its new spot — one smooth
    # move. No-op when top-aligned (delta ~0). Runs after the layout is final.
    # A centred card (Janki's Onigiri card centring) re-centred as the other choices
    # folded away: the glide took it up, then it slid back down. Measure the folded
    # layout first and pin #qa's top margin there, so the glide is the only move and
    # the fold just shrinks the card from the bottom.
    "try{var _q2=document.getElementById('qa');"
    "if(_q2&&!showAll&&others.length){"
    
    "others.forEach(function(e){e.style.transition='none';e.classList.add('jp-collapsed');});"
    "void _q2.offsetHeight;var _fm=getComputedStyle(_q2).marginTop;"
    # and keep the stem where it was on the front (a long back runs on below the
    # screen and scrolls, rather than the prompt moving); the glide then has nothing to do
    "try{var _f0=parseFloat(sessionStorage.getItem('jp_stem_top')),"
    "_st0=document.querySelector('.jp-stem'),_qr0=_q2.getBoundingClientRect();"
    "if(!isNaN(_f0)&&_st0){var _d0=_f0-_st0.getBoundingClientRect().top,"
    "_tp0=Math.max(12,window.__jkFitPad||0);"
    "if(_qr0.top+_d0<_tp0)_d0=_tp0-_qr0.top;"
    "_fm=Math.max(0,parseFloat(_fm)+_d0)+'px';}}catch(e){}"
    # Janki's card centring re-sets margin-top:auto through q.__jkSP after this: keep
    # the pin while this card's content is on screen (the next card replaces it)
    "window.__jpPinned={v:_fm,el:document.querySelector('.jp-stem')};"
    "window.__jpWrapPin&&window.__jpWrapPin(_q2);"
    "others.forEach(function(e){e.classList.remove('jp-collapsed');});void _q2.offsetHeight;"
    "others.forEach(function(e){e.style.transition='';});"
    "_q2.style.setProperty('transition','none','important');"
    "(_q2.__jkSP||_q2.style.setProperty.bind(_q2.style))('margin-top',_fm,'important');"
    "void _q2.offsetHeight;"
    "_q2.style.removeProperty('transition');}}catch(e){}"
    "try{var _ft=parseFloat(sessionStorage.getItem('jp_stem_top'));"
    "var _bs=document.querySelector('.jp-stem');"
    "if(!isNaN(_ft)&&_bs){var _dy=_ft-_bs.getBoundingClientRect().top;"
    # Hold the prompt where it was on the front; move it up only as far as needed to
    # bring the explanation on screen (never above the top), then glide what's left.
    "if(Math.abs(_dy)>1){var _cd=document.getElementById('qa')||document.querySelector('.card')||document.body;"
    "var _sh=_dy;try{if(_cd.id==='qa'){var _qr=_cd.getBoundingClientRect(),"
    "_vh=window.innerHeight,_tp=Math.max(12,window.__jkFitPad||0),_bt=_vh-12;"
    "if(_qr.bottom+_sh>_bt)_sh-=(_qr.bottom+_sh-_bt);"
    "if(_qr.top+_sh<_tp)_sh=_tp-_qr.top;"
    "if(_sh<0&&_dy>0)_sh=0;if(_sh>0&&_dy<0)_sh=0;"   # never move against the old spot
    "if(Math.abs(_sh)>1){_cd.style.position='relative';_cd.style.top=_sh+'px';_cd.__jpHold=1;}"
    "else _sh=0;_dy=_dy-_sh;}}catch(e){_sh=0;}"
    "if(Math.abs(_dy)>1){try{_cd.animate([{transform:'translateY('+_dy+'px)'},{transform:'translateY(0)'}],"
    "{duration:300,easing:'cubic-bezier(0.645,0.045,0.355,1)'});}catch(e){}}}}"
    "sessionStorage.removeItem('jp_stem_top');}catch(e){}"
    # Binary grading: the pick already decided the grade. Add a single Continue that
    # applies the stashed ease (correct→Easy 4, wrong→Hard 2) and advances — the native
    # Again/Hard/Good/Easy buttons are hidden Python-side (see set_practice_bottom_hidden).
    "if(window.jankiPracticeBinaryGrade!==false){window.__jpCont=false;"
    "var _ae=4;try{_ae=parseInt(sessionStorage.getItem('jp_autoease'),10)||4;}catch(e){}"
    "var _ok=0;try{_ok=(sessionStorage.getItem('jp_result')==='right')?1:0;}catch(e){}"
    # Did they actually pick an answer? _FRONT_JS clears jp_result on every fresh
    # question, so an absent value means they revealed/skipped without choosing. In
    # that case Continue BURIES the card (set aside for the session, no judgement)
    # instead of grading it wrong.
    "var _ans=1;try{_ans=(sessionStorage.getItem('jp_result')!=null)?1:0;}catch(e){}"
    # Continue just asks Python to resolve the card; the outcome (grade from the pick,
    # or bury if none) is decided Python-side from the jp-ready report below.
    "window.jankiContinue=function(){if(window.__jpCont)return;window.__jpCont=true;"
    "try{if(typeof pycmd!=='undefined')pycmd('jp-continue');}catch(e){}};"
    # The visible Continue button lives in the bottom bar (a separate webview) so it
    # sits in the space the Again/Hard/Good/Easy buttons occupy — no scrolling. Report
    # the decided grade (and whether answered) to Python so that button can resolve it.
    "try{if(typeof pycmd!=='undefined')pycmd('jp-ready:'+_ae+':'+_ok+':'+_ans);}catch(e){}"
    # DESKTOP (add-on sets jankiPracticeAutoFlip): no judgement comes from the back —
    # the front pick already decided it. Any key that would normally grade on the answer
    # side — Space/Enter AND the ease shortcuts 1/2/3/4 — is captured and routed to
    # Continue instead (capture + preventDefault so Anki's own grade never fires).
    "if(typeof window.jankiPracticeAutoFlip!=='undefined'){"
    "if(window.__jpContKey)document.removeEventListener('keydown',window.__jpContKey,true);"
    "window.__jpContKey=function(ev){var k=ev.key;"
    "if(k===' '||k==='Spacebar'||k==='Enter'||k==='1'||k==='2'||k==='3'||k==='4'){"
    "if(ev.preventDefault)ev.preventDefault();if(ev.stopPropagation)ev.stopPropagation();"
    "window.jankiContinue();}};"
    "document.addEventListener('keydown',window.__jpContKey,true);}"
    # MOBILE has no on-card grade button: AnkiMobile blocks grading a card from card
    # JavaScript, so there's no way to advance/grade from here. On mobile the pick still
    # shows the right/wrong tint + explanation; grading is done with AnkiMobile's own
    # Again/Hard/Good/Easy buttons.
    "}"                                                     # close binary-grade block
    # Mobile: size up single-line choices once the back's collapse layout settles.
    "if(window.requestAnimationFrame){requestAnimationFrame(function(){"
    "requestAnimationFrame(window.jankiSizeChoices);});}else{setTimeout(window.jankiSizeChoices,60);}"
    "})();"
)
_FRONT_TMPL = ('<div class="jp-stem">{{Question}}</div>\n'
               '<div class="jp-choices" id="jp-choices">{{Choices}}</div>\n'
               # Editable correct-answer holder (a letter A–F). Hidden; read by
               # jankiMarkCorrect to mark the right choice. Flows to the back via
               # {{FrontSide}}, so the answer highlight is field-driven too.
               '<div id="jp-answer" style="display:none">{{Answer}}</div>\n'
               # Original-slide fallback: just the hidden slide container. The toggle
               # BUTTON is created by jankiSlideInit and attached to <body> (so it
               # escapes transformed ancestors and position:fixed reaches the real
               # screen bottom, incl. AnkiMobile). Only when a slide exists ({{#Slide}}).
               '{{#Slide}}<div class="jp-slide" id="jp-slide" style="display:none">'
               '{{Slide}}</div>{{/Slide}}\n'
               # Marks "this card has an answer slide" on the FRONT, so slide mode reserves
               # the answer's half of the screen before the reveal.
               '{{#AnsSlide}}<i id="jp-has-ans" style="display:none"></i>{{/AnsSlide}}\n'
               '<script>' + _FRONT_JS + '</script>')
_BACK_TMPL = ('<div class="jp-answered">{{FrontSide}}</div>\n'
              '{{#Explanation}}<div class="jp-explain">'
              '<div class="jp-explain-h">'
              '<span class="jp-explain-title">Explanation / Rationale</span>'
              '<button type="button" class="jp-explain-toggle" '
              'id="jp-explain-toggle" aria-expanded="true">−</button>'
              '</div>'
              '<div class="jp-explain-body" id="jp-explain-body">{{Explanation}}</div>'
              '</div>{{/Explanation}}\n'
              # The original answer/explanation slide, shown on the back for reference
              # (fallback when the parsed rationale is wrong/incomplete). Only when a
              # slide is stored ({{#AnsSlide}}).
              # Answer slide — hidden by default (normal mode shows the TEXT
              # explanation above); revealed only in "slide mode" (the toggle).
              '{{#AnsSlide}}<div class="jp-ans-slide" id="jp-ans-slide" '
              'style="display:none"><div class="jp-ans-slide-h">Answer slide</div>'
              '{{AnsSlide}}</div>{{/AnsSlide}}\n'
              '<script>' + _BACK_JS + '</script>')
# Choice boxes fade/slide in one-by-one on the FRONT (a reveal touch that matches
# the text-scroll); on the BACK (.jp-answered) the animation is disabled so the
# highlighted answer is visible immediately.
_CARD_CSS = (
    ".card{font-family:\"Lora\",Georgia,serif;font-size:20px;"
    "text-align:left;color:#ececec;background-color:#1c1d21;max-width:760px;"
    "margin:0 auto;padding:26px;transition:background-color .25s ease;}"
    ".jp-stem{margin-bottom:18px;line-height:1.5;"
    "animation:jpSlideUp .35s ease-out both;}"
    # Diagnostic banner on an incomplete-parse card.
    ".jp-incomplete{background:rgba(255,176,32,0.16);border:1px solid "
    "rgba(255,176,32,0.5);color:#ffcf7a;font-size:0.8em;font-weight:600;"
    "padding:6px 10px;border-radius:8px;margin-bottom:12px;}"
    ".jp-answered .jp-stem{animation:none;}"   # don't re-animate on the flip
    # Cap figure height so the choices stay on-screen (scales to fit within both
    # the width and ~40% of the viewport height, keeping aspect ratio).
    ".jp-stem img{display:block;max-width:100%;max-height:40vh;height:auto;"
    "width:auto;object-fit:contain;border-radius:8px;margin:10px auto 0;}"
    ".jp-choice{padding:8px 12px;margin:6px 0;border-radius:8px;"
    "border:1px solid rgba(255,255,255,0.08);overflow:hidden;"
    # transition drives the fade-out + collapse of hidden choices (and the reflow
    # that slides the remaining ones up), plus a quick fade-in of the answer tint
    # (background/border/text colour) instead of it snapping.
    "transition:opacity .3s ease,max-height .35s ease,margin .3s ease,"
    "padding .3s ease,border-width .3s ease,background-color .25s ease,"
    "border-color .25s ease,color .25s ease;}"
    ".jp-letter{font-weight:700;}"   # bold the A./B./C. prefix
    # Mobile single-line choices: a little larger for readability (class added by
    # window.jankiSizeChoices only when every choice fits on one line).
    ".jp-choices.jp-big .jp-choice{font-size:1.09em;}"
    ".jp-answered .jp-choice.jp-correct{background:rgba(74,144,255,0.28);"
    "border-color:rgba(74,144,255,0.6);color:#dbe8ff;font-weight:600;}"
    # Interactive front: clicking a choice tints the WHOLE card fill green
    # (correct) / red (wrong) — the back re-applies the same tint. The picked
    # choice (and the correct one, on a miss) gets a light matching fill so it's
    # still identifiable against the tinted card; no outline/border emphasis.
    ".jp-choice.jp-clickable{cursor:pointer;transition:background-color .2s ease,"
    "border-color .2s ease,color .2s ease;}"
    ".jp-choices:not(.jp-locked) .jp-choice:hover{background:rgba(255,255,255,0.06);}"
    ".jp-locked .jp-choice{cursor:default;}"
    # Picked/revealed choice fills: OPAQUE so the button interior reads clearly
    # against the whole-card green/red tint (a low-alpha wash blended into it and
    # looked like the button wasn't tinting). Matching border reinforces the edge.
    # color is !important too so it beats the back's higher-specificity blue
    # ".jp-answered .jp-choice.jp-correct" rule (green/red must win on the back).
    ".jp-choice.jp-right{background:#2f7d52!important;border-color:#3fae72!important;"
    "color:#eafff1!important;font-weight:600;}"
    ".jp-choice.jp-wrong{background:#a33a3a!important;border-color:#d05a5a!important;"
    "color:#ffecec!important;font-weight:600;}"
    ".jp-choice.jp-reveal{background:#2f7d52!important;border-color:#3fae72!important;"
    "color:#eafff1!important;font-weight:600;}"
    # Correct answer when you were WRONG: highlighted blue (distinct from the red
    # of your own wrong pick, and from the green of a correct pick).
    ".jp-choice.jp-reveal-blue{background:rgba(74,144,255,0.30)!important;"
    "border-color:rgba(74,144,255,0.65)!important;color:#dbe8ff!important;font-weight:600;}"
    ".card.jp-fill-right{background-color:#18271d;}"
    ".card.jp-fill-wrong{background-color:#2b181b;}"
    # Opacity-only (no transform): a translate creates a composited layer whose
    # collapse at animation end repaints the region and re-triggers the AMBOSS
    # underline fade (visible flicker). Fading opacity avoids that entirely.
    "@keyframes jpIn{from{opacity:0;}to{opacity:1;}}"
    # explanation entrance / toggle-in: fade + slide up; toggle-out: fade + slide down
    "@keyframes jpSlideUp{from{opacity:0;transform:translateY(14px);}"
    "to{opacity:1;transform:translateY(0);}}"
    "@keyframes jpSlideDown{from{opacity:1;transform:translateY(0);}"
    "to{opacity:0;transform:translateY(14px);}}"
    ".jp-choices .jp-choice{animation:jpIn .2s ease-out backwards;}"
    ".jp-choices .jp-choice:nth-child(1){animation-delay:.06s;}"
    ".jp-choices .jp-choice:nth-child(2){animation-delay:.13s;}"
    ".jp-choices .jp-choice:nth-child(3){animation-delay:.20s;}"
    ".jp-choices .jp-choice:nth-child(4){animation-delay:.27s;}"
    ".jp-choices .jp-choice:nth-child(5){animation-delay:.34s;}"
    ".jp-choices .jp-choice:nth-child(6){animation-delay:.41s;}"
    ".jp-choices .jp-choice:nth-child(7){animation-delay:.48s;}"
    ".jp-choices .jp-choice:nth-child(8){animation-delay:.55s;}"
    ".jp-answered .jp-choices .jp-choice{animation:none;}"
    # Explanation / rationale at the bottom of the back — fades in (opacity-only,
    # same jpIn keyframe as the choices) a beat after the flip so it eases in
    # rather than snapping.
    ".jp-explain{margin-top:22px;padding-top:16px;line-height:1.5;"
    "border-top:1px solid rgba(255,255,255,0.12);white-space:pre-line;"
    "color:#cfd3da;font-size:0.94em;"
    "animation:jpSlideUp .4s ease-out both;animation-delay:.15s;}"
    # Explanation body text: a bit smaller than the header row, and italicized.
    ".jp-explain-body{font-size:0.86em;font-style:italic;}"
    # the whole header row is clickable to show/hide the explanation
    ".jp-explain-h{display:flex;align-items:center;justify-content:space-between;"
    "font-weight:600;color:#9fb4d8;margin-bottom:8px;cursor:pointer;"
    "letter-spacing:.02em;text-transform:uppercase;font-size:0.78em;}"
    # +/- toggle at the header's top-right to show/hide the explanation body.
    ".jp-explain-toggle{cursor:pointer;flex:0 0 auto;width:22px;height:22px;"
    "padding:0;margin-left:12px;border-radius:6px;text-transform:none;"
    "background:transparent;border:none;outline:none;"
    "color:#cfd3da;font-size:19px;font-weight:700;line-height:1;"
    "display:flex;align-items:center;justify-content:center;}"
    ".jp-explain-toggle:hover{color:#ffffff;}"
    # Irrelevant choices collapse (fade out + slide up) on the back until the
    # "Other answers" toggle reveals them. The collapse itself is driven by JS
    # (max-height measured per element so it can transition); this is the end state.
    ".jp-choice.jp-collapsed{opacity:0;max-height:0!important;"
    "margin-top:0!important;margin-bottom:0!important;padding-top:0!important;"
    "padding-bottom:0!important;border-width:0!important;}"
    # Remote mode: a wrong choice removed to leave four options for a 4-button remote.
    ".jp-choice.jp-dropped{display:none!important;}"
    # Understated text link below the visible answers, aligned to the right edge
    # of the answer box.
    ".jp-others-link{display:block;margin:10px 0 2px;cursor:pointer;"
    "color:#ffffff;opacity:0.7;font-size:0.72em;text-align:right;}"
    ".jp-others-link:hover{opacity:1;text-decoration:underline;}"
    # Binary-grade Continue button (replaces the hidden Again/Hard/Good/Easy row).
    ".jp-continue{display:block;margin:26px auto 6px;max-width:280px;text-align:center;"
    "padding:11px 20px;border-radius:11px;cursor:pointer;font-size:0.9em;font-weight:600;"
    "color:#eafff0;background:rgba(80,200,130,0.16);"
    "border:1px solid rgba(120,230,160,0.5);transition:background .15s,transform .05s;}"
    ".jp-continue:hover{background:rgba(80,200,130,0.28);}"
    ".jp-continue:active{transform:scale(0.98);}"
    # Slide mode = a body-level, full-viewport overlay (#jp-slide-ov, built by
    # jankiApplySlide and appended to <body> so it escapes the card's zoom/vh/centering).
    # Images are FIT to the viewport (flex-centered, object-fit:contain) so the whole
    # slide shows at once with NO scrolling. On the back, both question + answer slides
    # stack (.jp-two) and each is capped to ~half height so both fit without scrolling.
    "#jp-slide-ov{position:fixed;top:0;right:0;bottom:0;left:0;z-index:25;"
    "background:#1c1d21;display:flex;flex-direction:column;align-items:center;"
    "justify-content:center;gap:10px;padding:16px;box-sizing:border-box;}"
    # Fade/slide-up only when the slide is OPENED by the button (.jp-anim) — replaying it
    # on every card in slide mode made each advance blink slide → black → slide.
    "#jp-slide-ov.jp-anim{animation:jpSlideUp .35s ease-out both;}"
    # Phones/tablets: the card is pure OLED black, so the overlay must be too (the desktop
    # #1c1d21 read as a grey panel there).
    ".mobile #jp-slide-ov,.iphone #jp-slide-ov,.ipad #jp-slide-ov,.android #jp-slide-ov"
    "{background:#000!important;justify-content:flex-start!important;"
    "padding-top:max(12px,env(safe-area-inset-top,0px))!important;}"
    # Slots: one fills the overlay; two split it into fixed halves (the answer's half is
    # reserved on the front too), so neither slide resizes or moves on reveal. The image
    # is absolutely fitted inside its slot, which is centred on desktop and top-aligned on phones.
    "#jp-slide-ov .jp-slot{position:relative;flex:1 1 0;min-height:0;width:100%;}"
    "#jp-slide-ov img{position:absolute;top:0;right:0;bottom:0;left:0;margin:auto;"
    "display:block;max-width:100%;max-height:100%;width:auto;height:auto;"
    "object-fit:contain;border-radius:6px;}"
    ".mobile #jp-slide-ov img,.iphone #jp-slide-ov img,.ipad #jp-slide-ov img,"
    ".android #jp-slide-ov img{margin:0 auto auto;}"
    # Two slides: the question slide sits at the top, capped at half the screen by
    # viewport units only (so its size never changes on reveal). Its slot hugs it, and
    # the answer slide sits directly below in the remaining space, not centred in a half
    # of its own. 42px = the overlay's 2x16px padding + 10px gap.
    "#jp-slide-ov.jp-two .jp-slot:first-child{flex:0 0 auto;}"
    "#jp-slide-ov.jp-two .jp-slot:first-child img{position:static;margin:0 auto;"
    "max-height:calc((100vh - 42px) / 2);max-height:calc((100dvh - 42px) / 2);}"
    "#jp-slide-ov.jp-two .jp-slot:last-child img{margin:0 auto auto;}"
    # Quick fades: images in/out between slides, the whole overlay out on close.
    "#jp-slide-ov img{transition:opacity .18s ease-out;}"
    "#jp-slide-ov img.jp-out{opacity:0!important;transition-duration:.12s;}"
    "#jp-slide-ov.jp-closing{opacity:0;transition:opacity .16s ease-out;}"
    # While the overlay is open, hide the card text behind it (the overlay lives on
    # <body>, so hiding #qa is safe and guarantees nothing bleeds through).
    "body.jp-slide-open #qa{visibility:hidden!important;}"
    "html.jp-slide-mode body:has(#jp-slide) #qa,"
    "html.jp-slide-mode body:has(#jp-ans-slide) #qa{visibility:hidden!important;}"
    # AnkiMobile doesn't necessarily put the card in #qa — so in slide mode hide EVERYTHING
    # on the page except the slide overlay + its button (the overlay fades in, and the text
    # showed through it until it was opaque).
    # (mobile only — desktop keeps its body-level UI such as the card timer)
    "body.jp-slide-open:is(.mobile,.iphone,.ipad,.android)>:not(#jp-slide-ov):not(.jp-slide-btn):not(script):not(style),"
    "html:is(.mobile,.iphone,.ipad,.android) body.jp-slide-open>:not(#jp-slide-ov):not(.jp-slide-btn):not(script):not(style),"
    "html.jp-slide-mode body:is(.mobile,.iphone,.ipad,.android):is(:has(#jp-slide),:has(#jp-ans-slide))>:not(#jp-slide-ov):not(.jp-slide-btn):not(script):not(style),"
    "html.jp-slide-mode:is(.mobile,.iphone,.ipad,.android) body:is(:has(#jp-slide),:has(#jp-ans-slide))>:not(#jp-slide-ov):not(.jp-slide-btn):not(script):not(style)"
    "{visibility:hidden!important;}"
    # Original-slide fallback button: pinned bottom-left on desktop (low, just above
    # the bottom bar), and bottom-CENTER on mobile (AnkiMobile has no such bar).
    # Minimal chrome to match the reword toggle: small, subtle grey, sans (this button lives on
    # <body>, so without an explicit family it'd inherit the serif card font).
    ".jp-slide-btn{position:fixed;left:10px;bottom:0;z-index:30;cursor:pointer;"
    "font-size:14.5px;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;"
    "color:#9fb4d8;opacity:0.55;background:rgba(28,29,33,0.7);"
    "border:1px solid rgba(255,255,255,0.2);border-radius:8px;padding:4px 12px;"
    "transition:opacity .15s;}"
    ".jp-slide-btn:hover{opacity:1;color:#fff;}"
    ".mobile .jp-slide-btn,.iphone .jp-slide-btn,.ipad .jp-slide-btn,"
    ".android .jp-slide-btn{left:50%;right:auto;"
    "bottom:calc(env(safe-area-inset-bottom, 0px) + 12px);"
    "transform:translateX(-50%);font-size:13px;padding:5px 12px;}"
    # phones: the rephrase toggle (#jkrw-btn, centred 30px up) overlapped the slide
    # button (centred 12px up) — lift it above when both are on the card
    "body:has(.jp-slide-btn) #jkrw-btn{"
    "bottom:calc(56px + env(safe-area-inset-bottom, 0px)) !important;}"
    # Phones: the mobile theme (mobilecards) vertically centres every card (#qa margin
    # auto inside a full-height body). A practice question should start at the TOP. Only
    # #qa's margins change: the body keeps its full height, because the theme sets
    # overflow:hidden on a card that fits, and a shorter body clipped the
    # bottom-pinned "Show original slide" button. Practice note type only.
    "html:is(.mobile,.iphone,.ios,.ipad,.android) body #qa"
    "{margin-top:0!important;margin-bottom:0!important;}"
    ".jp-slide img{display:block;max-width:100%;max-height:80vh;height:auto;"
    "width:auto;margin:0 auto;border-radius:8px;}"
    # Answer/explanation slide shown on the back.
    ".jp-ans-slide{margin-top:22px;padding-top:16px;"
    "border-top:1px solid rgba(255,255,255,0.12);"
    "animation:jpSlideUp .4s ease-out both;animation-delay:.15s;}"
    ".jp-ans-slide-h{font-weight:600;color:#9fb4d8;margin-bottom:8px;"
    "letter-spacing:.02em;text-transform:uppercase;font-size:0.78em;}"
    ".jp-ans-slide img{display:block;max-width:100%;max-height:70vh;height:auto;"
    "width:auto;margin:0 auto;border-radius:8px;}"
    # Phone-width screens: shrink the answer + rationale text so the card isn't
    # crowded (a bit tighter choice padding too).
    "@media (max-width:520px){"
    ".jp-choice{font-size:0.82em;padding:7px 10px;}"
    ".jp-explain-body{font-size:0.78em;}"
    "}"
)


# Blocks other Janki features stamp INTO note types (mobile theming, mobile rephrase).
# They're not part of the Practice template itself, so ignore them when checking for
# drift and keep them when refreshing — otherwise every launch "found a difference",
# rewrote the note type (a ~0.5s update_dict on the startup path) and stripped the
# mobile styling off Practice cards.
_INJECTED_RES = [
    re.compile(r"(?s)\s*<!--janki-mobile-start-->.*?<!--janki-mobile-end-->"),
    re.compile(r"(?s)\s*/\*janki-mobile-start\*/.*?/\*janki-mobile-end\*/"),
    re.compile(r"(?s)\s*<!-- janki-reword:start -->.*?<!-- janki-reword:end -->"),
]


def _split_injected(text):
    """(text without Janki-injected blocks, [the injected blocks in order])."""
    text = text or ""
    blocks = []
    for rx in _INJECTED_RES:
        blocks += rx.findall(text)
        text = rx.sub("", text)
    return text.rstrip(), blocks


def _sync_part(cur, want):
    """Return (new_value, changed) for one CSS/template string, preserving injected
    blocks and ignoring them (plus trailing whitespace) in the comparison."""
    base, blocks = _split_injected(cur)
    if base == want.rstrip():
        return cur, False
    return want + "".join(blocks), True


def _ensure_model():
    mm = mw.col.models
    m = mm.by_name(_MODEL_NAME)
    if m:
        # Keep CSS/template in sync with the current add-on version (so template
        # changes like the choice-reveal animation reach already-converted decks).
        changed = False
        why = []
        m["css"], c = _sync_part(m.get("css"), _CARD_CSS)
        if c:
            changed = True
            why.append("css")
        # Migrate: add fields introduced after this deck was built (Answer, the
        # slide number, and the slide image) so older Practice decks gain them.
        try:
            have = {f.get("name") for f in m.get("flds", [])}
            for fld in ("Answer", "SlideNo", "Slide", "AnsSlide"):
                if fld not in have:
                    mm.add_field(m, mm.new_field(fld))
                    changed = True
                    why.append("field " + fld)
        except Exception:
            pass
        try:
            t = m["tmpls"][0]
            t["qfmt"], cq = _sync_part(t.get("qfmt"), _FRONT_TMPL)
            t["afmt"], ca = _sync_part(t.get("afmt"), _BACK_TMPL)
            if cq or ca:
                changed = True
                why.append("template")
        except Exception:
            pass
        try:
            from ..util import boot_timing
            boot_timing.mark("practice sync: %s" % (", ".join(why) or "no change"))
        except Exception:
            pass
        if changed:
            try:
                mm.update_dict(m)
            except Exception:
                try:
                    mm.save(m)
                except Exception:
                    pass
        return m
    m = mm.new(_MODEL_NAME)
    for f in ("Question", "Choices", "Answer", "Explanation",
              "SlideNo", "Slide", "AnsSlide", "QID"):
        mm.add_field(m, mm.new_field(f))
    t = mm.new_template("Practice")
    t["qfmt"] = _FRONT_TMPL
    t["afmt"] = _BACK_TMPL
    mm.add_template(m, t)
    m["css"] = _CARD_CSS
    mm.add(m)
    return m


def enforce_slide_btn_style():
    """Force the 'Show original slide' button to the minimal reword-toggle look by setting its
    font INLINE with !important on the live element — beats any stylesheet rule and doesn't depend
    on the note-type template/CSS (which is baked into the model and can lag the add-on). The
    button is created by the template's jankiSlideInit and persists on <body>; retry briefly in
    case it isn't in the DOM yet. Called from reviewer_did_show_question/answer (fires for
    practice cards)."""
    try:
        import json as _json
        # The reword toggle inherits the card font stack (#qa * → ui_font_stack); match it so the
        # two buttons use the SAME font. Fall back to a system sans if that lookup fails.
        try:
            from ..user.css import ui_font_stack
            from ..util.config import _cfg
            _font = ui_font_stack(_cfg())
            from ..features import focus as _fz
            _zoom = _fz._card_zoom()    # #qa carries this; body button doesn't
        except Exception:
            _font = "-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif"
            _zoom = 1.0
        fj = _json.dumps(_font)                     # safe JS string literal (escapes the quotes)
        mw.web.eval(
            "(function(){function f(){var b=document.getElementById('jp-slide-btn');if(!b)return;"
            "b.style.setProperty('font-size','14.5px','important');"
            "b.style.setProperty('font-family'," + fj + ",'important');"
            # match the reword toggle's box exactly (rounding/border/padding), overriding whatever
            # the note-type CSS deployed
            "b.style.setProperty('border-radius','8px','important');"
            "b.style.setProperty('border','1px solid rgba(255,255,255,0.2)','important');"
            "b.style.setProperty('padding','4px 12px','important');"
            "b.style.setProperty('background','rgba(28,29,33,0.7)','important');"
            # strip native <button> metrics so its height matches the reword <div> exactly
            "b.style.setProperty('-webkit-appearance','none','important');"
            "b.style.setProperty('appearance','none','important');"
            "b.style.setProperty('box-sizing','content-box','important');"
            "b.style.setProperty('line-height','normal','important');"
            "b.style.setProperty('margin','0','important');"
            "b.style.setProperty('min-height','0','important');"
            # match the card zoom the reword button gets from #qa{zoom:z} so the sizes agree
            "b.style.setProperty('zoom','" + ("%g" % _zoom) + "','important');"
            # font color = the reword toggle's muted blue-grey (match the deck reword button)
            "b.style.setProperty('color','#9fb4d8','important');"
            # white hover, like the reword buttons (must use !important to beat the base color;
            # opacity stays non-important so the hover-reveal mousemove can still hide the button)
            "b.onmouseenter=function(){this.style.setProperty('color','#fff','important');"
            "this.style.opacity='1';};"
            "b.onmouseleave=function(){this.style.setProperty('color','#9fb4d8','important');"
            "this.style.opacity='0.55';};}"
            "f();setTimeout(f,120);setTimeout(f,400);})();")
    except Exception:
        pass


def apply_practice_prefs(persist=False):
    """Push the Practice card preferences into the reviewer webview as window flags
    the templates read: click-to-flip, and the default show/hide of the explanation
    and 'other answers'. Called on each question render (so a change applies to the
    next card) and on a settings toggle — where it ALSO updates the currently shown
    back immediately (no-op on the front).

    The explanation/'other answers' show-hide state is remembered per session in
    sessionStorage so it carries between cards. persist=True (a settings toggle)
    rewrites that remembered state from config, so an explicit settings change wins
    over whatever was toggled on a card; the per-render call leaves it untouched."""
    web = getattr(mw, "web", None)
    if web is None:
        return
    # Clear the resolver's per-card latch each render so a card that legitimately
    # returns later this session can be resolved again (see css._jp_resolve).
    try:
        mw._janki_last_resolved = None
        mw._janki_slide_fallback = False   # slide fallback is per-card; reset each render
    except Exception:
        pass
    try:
        from ..util.config import _cfg
        c = _cfg()
        flip = "true" if bool(c.get("practice_click_flips", True)) else "false"
        delay = int(c.get("practice_click_flip_delay_ms", 600))
        show_all = "true" if bool(c.get("practice_show_all_answers", False)) else "false"
        show_exp = "true" if bool(c.get("practice_show_explanation", True)) else "false"
        # Remote mode is live: on only when the setting is checked AND a controller/
        # remote is actually connected right now (so unplugging it drops back to the
        # full choice set on the next card — no deck rebuild). Re-evaluated per render.
        remote_on = bool(c.get("practice_remote_mode", False))
        if remote_on:
            try:
                from . import gamepad
                remote_on = gamepad.remote_in_use()     # used lately, not just paired
            except Exception:
                remote_on = False
        remote = "true" if remote_on else "false"
        # Binary grading: picking an answer IS the grade — correct → Easy (4),
        # wrong → practice_wrong_ease (default 2 = Hard). The native Again/Hard/Good/
        # Easy buttons are hidden and replaced by a single Continue on the back.
        binary = "true" if bool(c.get("practice_binary_grade", True)) else "false"
        wrong_ease = int(c.get("practice_wrong_ease", 2))
        remember = (
            "try{sessionStorage.setItem('jp_show_exp',%s?'1':'0');"
            "sessionStorage.setItem('jp_show_all',%s?'1':'0');}catch(e){}"
            % (show_exp, show_all)) if persist else ""
        # NOTE: build the full template string FIRST, then apply % — otherwise Python's
        # operator precedence (% binds tighter than +) would apply the format only to
        # the fragment after "+ remember +", raising "not all arguments converted" and
        # (silently, via the except below) leaving the window.jankiPractice* flags
        # unset — which is exactly what stopped remote mode from ever activating.
        tmpl = (
            "window.jankiPracticeAutoFlip=%s;window.jankiPracticeFlipDelay=%d;"
            "window.jankiPracticeRemoteMode=%s;"
            "window.jankiPracticeBinaryGrade=%s;window.jankiPracticeWrongEase=%d;"
            # Deterministic activation: the moment we know a remote is connected, run
            # setupRemote() directly (the front template exposes it) instead of waiting
            # on its poll — this is what drops to 4 choices and defines jankiPickVisible.
            "if(%s===true&&window.jankiSetupRemote){window.jankiSetupRemote();}"
            "window.jankiPracticeShowAllAnswers=%s;window.jankiPracticeShowExplanation=%s;"
            + remember +
            # Apply to the current back right away (all getElementById are no-ops on
            # the front / a non-practice card).
            "(function(){var eb=document.getElementById('jp-explain-body'),"
            "tb=document.getElementById('jp-explain-toggle');"
            "if(eb)eb.style.display=%s?'':'none';"
            "if(tb)tb.textContent=%s?'\\u2212':'+';"
            "var box=document.getElementById('jp-choices');"
            "if(box){var oth=box.querySelectorAll('.jp-choice.jp-other');var i;"
            "if(%s){box.classList.add('jp-show-others');"
            "if(window.jankiExpand)for(i=0;i<oth.length;i++)window.jankiExpand(oth[i]);}"
            "else{box.classList.remove('jp-show-others');"
            "if(window.jankiCollapse)for(i=0;i<oth.length;i++)window.jankiCollapse(oth[i]);}}"
            "var ob=document.getElementById('jp-others-toggle');"
            "if(ob)ob.textContent=%s?'Hide other answers':'Other answers';})();"
        )
        js = tmpl % (flip, delay, remote, binary, wrong_ease, remote, show_all, show_exp,
                     show_exp, show_exp, show_all, show_all)
        web.eval(js)
    except Exception as e:
        log("practice prefs: %s" % e)


# --- Contanki hand-off -------------------------------------------------------
# The Contanki add-on reads the SAME physical controller (via the browser Gamepad
# API in its own webview) and, while Anki is focused, grades Again/Hard/Good/Easy
# on the four face buttons — the very buttons Janki drives for remote practice.
# That double-fires (Janki grades AND Contanki grades). To let Janki fully own the
# remote on a practice card, suspend Contanki while such a card is up (in remote
# mode) and resume it everywhere else. Janki's own input is IOKit HID, independent
# of Contanki's webview, so suspending Contanki never affects Janki.
_contanki_suspended_by_us = False


def _practice_card_active():
    """True if the reviewer is currently on a Janki Practice card AND remote mode is
    live (setting on + a controller actually connected)."""
    try:
        from ..util.config import _cfg
        if not _cfg().get("practice_remote_mode", False):
            return False
        from . import gamepad
        if not gamepad.is_controller_connected():
            return False
        r = getattr(mw, "reviewer", None)
        card = getattr(r, "card", None) if r else None
        if card is None:
            return False
        nt = card.note_type() or {}
        return nt.get("name") == _MODEL_NAME
    except Exception:
        return False


def sync_contanki_for_card():
    """Suspend Contanki while a Janki Practice card is up in remote mode (so it can't
    double-grade the four face buttons), and resume it on any other card. No-op if
    Contanki isn't installed. Called on each question/answer render."""
    global _contanki_suspended_by_us
    con = getattr(mw, "contanki", None)
    if con is None:
        return
    want_suspend = _practice_card_active()
    try:
        if want_suspend and not _contanki_suspended_by_us:
            con.suspend()
            _contanki_suspended_by_us = True
            log("contanki suspended for practice card")
        elif not want_suspend and _contanki_suspended_by_us:
            con.resume()
            _contanki_suspended_by_us = False
            log("contanki resumed")
    except Exception as e:
        log("contanki sync: %s" % e)


_contanki_nav_paused = False


def contanki_for_state(new_state):
    """On the deck list / overview (and Stats, which sits on the deck list) Janki's own
    controller navigation drives the page exactly like the keyboard; Contanki reading
    the same pad there made presses land twice. Pause it off the reviewer, resume in
    review (where sync_contanki_for_card takes over)."""
    global _contanki_nav_paused
    con = getattr(mw, "contanki", None)
    if con is None:
        return
    try:
        if new_state in ("deckBrowser", "overview"):
            # Always re-suspend: Contanki resumes ITSELF on profile open (after the
            # first deck-list render), which silently undid a one-time pause.
            con.suspend()
            _contanki_nav_paused = True
        elif _contanki_nav_paused:
            _contanki_nav_paused = False
            if not _contanki_suspended_by_us:
                con.resume()
    except Exception as e:
        log("contanki nav: %s" % e)


def _sfx_loaded():
    try:
        from ..features import sfx as _sfx
        _sfx.loaded()
    except Exception:
        pass


def resume_contanki():
    """Force-resume Contanki if Janki suspended it (call when leaving the reviewer, so
    it never gets stuck suspended)."""
    global _contanki_suspended_by_us
    con = getattr(mw, "contanki", None)
    if con is not None and _contanki_suspended_by_us:
        try:
            con.resume()
        except Exception as e:
            log("contanki resume: %s" % e)
    _contanki_suspended_by_us = False


def set_practice_bottom_hidden(hide):
    """Hide/show Anki's native Again/Hard/Good/Easy buttons (they carry data-ease) in
    the bottom bar — used by binary-grade practice so the pick is the only grade."""
    bw = getattr(mw, "bottomWeb", None)
    if bw is None:
        return
    try:
        if hide:
            bw.eval("(function(){"
                    # Hide the native Again/Hard/Good/Easy buttons.
                    "var s=document.getElementById('jp-hide-ease');"
                    "if(!s){s=document.createElement('style');s.id='jp-hide-ease';"
                    "s.textContent='button[data-ease]{display:none!important;}';"
                    "(document.head||document.documentElement).appendChild(s);}"
                    # Drop a single Continue button into the same row the ease buttons
                    # sat in, so it occupies that space and needs no scrolling. Clicking
                    # it pycmds jp-continue; Python applies the stashed grade.
                    "if(!document.getElementById('jp-continue-style')){"
                    "var cs=document.createElement('style');cs.id='jp-continue-style';"
                    "cs.textContent='#jp-continue-bar{display:block;margin:0 auto;padding:8px 30px;"
                    "min-width:220px;font-size:15px;font-weight:600;color:#8ff0b0;cursor:pointer;"
                    "border:1px solid rgba(80,200,130,0.55);border-radius:9px;"
                    "background:rgba(80,200,130,0.16);}"
                    "#jp-continue-bar:hover{background:rgba(80,200,130,0.28);}"
                    "#jp-continue-bar:active{transform:scale(0.98);}';"
                    "(document.head||document.documentElement).appendChild(cs);}"
                    "if(!document.getElementById('jp-continue-bar')){"
                    "var b=document.createElement('button');b.id='jp-continue-bar';"
                    "b.textContent='Continue \\u2192';"
                    "b.onclick=function(){try{pycmd('jp-continue');}catch(e){}};"
                    "var ref=document.querySelector('button[data-ease]');"
                    "var host=(ref&&ref.parentNode)||document.getElementById('outer')||document.body;"
                    "host.appendChild(b);}"
                    "})();")
        else:
            bw.eval("(function(){var s=document.getElementById('jp-hide-ease');"
                    "if(s)s.parentNode.removeChild(s);"
                    "var b=document.getElementById('jp-continue-bar');"
                    "if(b)b.parentNode.removeChild(b);})();")
    except Exception as e:
        log("practice bottom hide: %s" % e)


def sync_practice_bottom():
    """Hide the native ease buttons only while a binary-grade Janki Practice card shows
    its answer; restore them otherwise. Called on each question/answer render."""
    try:
        from ..util.config import _cfg
        want_hide = False
        if bool(_cfg().get("practice_binary_grade", True)):
            r = getattr(mw, "reviewer", None)
            card = getattr(r, "card", None) if r else None
            if (card is not None
                    and (card.note_type() or {}).get("name") == _MODEL_NAME
                    and getattr(r, "state", None) == "answer"):
                want_hide = True
        set_practice_bottom_hidden(want_hide)
    except Exception:
        pass


def cleanup_slide_button_if_not_practice():
    """The slide toggle is attached to <body>, so on desktop (where the card webview
    persists across cards) it would linger onto a non-practice card — whose template
    JS never runs to remove it. Strip it here when the current card isn't a Janki
    Practice card. (Practice cards manage it themselves via jankiSlideInit; AnkiMobile
    reloads per card so it's a non-issue there.)"""
    web = getattr(mw, "web", None)
    if web is None:
        return
    try:
        r = getattr(mw, "reviewer", None)
        card = getattr(r, "card", None) if r else None
        is_practice = (card is not None
                       and (card.note_type() or {}).get("name") == _MODEL_NAME)
        if not is_practice:
            # The slide button AND the slide view (overlay + the classes that hide the
            # card text) live on <body>/<html>, so leaving a practice card — e.g. Ctrl+Z
            # out of an inline question while its original slide was showing — left the
            # photo over the real card. Clear all of it (again shortly after, in case a
            # late re-open timer from the practice card fires).
            js = ("(function(){if(document.getElementById('jp-slide')||"
                  "document.getElementById('jp-ans-slide'))return;"
                  "var b=document.getElementById('jp-slide-btn');"
                  "if(b&&b.parentNode)b.parentNode.removeChild(b);"
                  "var o=document.getElementById('jp-slide-ov');"
                  "if(o&&o.parentNode)o.parentNode.removeChild(o);"
                  "document.body.classList.remove('jp-slide-open');"
                  "document.documentElement.classList.remove('jp-slide-mode');})();")
            web.eval(js)
            from aqt.qt import QTimer
            QTimer.singleShot(500, lambda: web.eval(js))
    except Exception:
        pass


def sync_practice_model_if_present():
    """Refresh the Janki Practice note type's CSS/template to the current add-on
    version IF it already exists — so styling fixes (e.g. the opaque picked-choice
    fill) reach already-converted decks on launch, without a manual re-convert.
    Does nothing for users who never built a Practice deck (no model to update)."""
    try:
        if mw.col.models.by_name(_MODEL_NAME):
            _ensure_model()
    except Exception as e:
        log("practice model sync: %s" % e)


def _answer_letter(q):
    """The correct choice as a letter (A–F) for the editable Answer field, or ""."""
    ch = q.get("choices") or []
    ci = _correct_index(q)
    return chr(65 + ci) if 0 <= ci < len(ch) else ""


def _slide_html(q, dir_name):
    """`<img>` for the question's stored source slide, added to the collection's
    media so it shows in Anki's note editor (the Slide field). "" if none stored.
    Not placed on the card template — this is a reference image for the editor."""
    return _media_img_field(q.get("slide"), dir_name)


def _ans_slide_html(q, dir_name):
    """`<img>` for the answer/explanation slide, shown on the back. "" if none."""
    return _media_img_field(q.get("ans_slide"), dir_name)


def _media_img_field(name, dir_name):
    if not name:
        return ""
    src = os.path.join(_qbanks_dir(), dir_name, "media", name)
    if not os.path.isfile(src):
        return ""
    try:
        fn = mw.col.media.add_file(src)
        return '<img src="%s">' % fn
    except Exception:
        return ""


def _choices_html(q):
    from html import escape
    ch = q.get("choices") or []
    ci = _correct_index(q)
    rows = []
    for j, c in enumerate(ch):
        cls = "jp-choice jp-correct" if j == ci else "jp-choice"
        rows.append('<div class="%s"><span class="jp-letter">%s.</span> %s</div>'
                    % (cls, chr(65 + j), escape(_plain(c))))
    return "\n".join(rows)


def _locate_by_qid(qid):
    """Find the bank question behind a Practice card's QID (bid_ordinal). Returns
    (bid, dir_name, qs_list, index) or None. `qs_list` is the live cached list, so
    mutating qs_list[index] and calling _rewrite_bank persists the edit."""
    if not qid:
        return None
    for bid, meta in list_banks().items():
        dir_name = meta.get("dir", "")
        qs = _bank_questions(dir_name)
        ordinal = 0
        for i, q in enumerate(qs):
            if not isinstance(q, dict):
                continue
            if not q.get("stem") and not q.get("incomplete"):
                continue
            ordinal += 1
            if _safe("%s_%d" % (bid, ordinal)) == qid:
                return bid, dir_name, qs, i
    return None


def edit_question_dialog(card=None, on_done=None):
    """View the original slide and edit a practice card's stem / choices / correct
    answer / explanation on the user end. Writes back to the .qb bank (so it
    survives rebuilds) AND updates the live Anki card. Operates on the current
    reviewer card by default."""
    from aqt.qt import (Qt, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
                        QPlainTextEdit, QPushButton, QRadioButton, QButtonGroup,
                        QScrollArea, QWidget, QPixmap)
    from aqt.utils import tooltip, showWarning
    r = getattr(mw, "reviewer", None)
    card = card or (getattr(r, "card", None) if r else None)
    if card is None:
        tooltip("Open a practice card in the reviewer first.")
        return
    try:
        note = card.note()
        if (note.note_type() or {}).get("name") != _MODEL_NAME:
            tooltip("This isn't a Janki practice card.")
            return
    except Exception:
        return
    qid = note["QID"] if "QID" in note else ""
    loc = _locate_by_qid(qid)
    if not loc:
        showWarning("Couldn't find this card's source question in any imported "
                    "bank (it may have been added manually or its bank removed).")
        return
    bid, dir_name, qs, idx = loc
    q = qs[idx]

    dlg = QDialog(mw)
    dlg.setWindowTitle("Edit practice question")
    dlg.setMinimumWidth(660)
    v = QVBoxLayout(dlg)

    # Original slide (stored on newer imports) — shown for comparison.
    slide_name = q.get("slide") or next(iter(q.get("media") or []), None)
    img_path = None
    if slide_name:
        p = os.path.join(_qbanks_dir(), dir_name, "media", slide_name)
        if os.path.isfile(p):
            img_path = p
    if img_path:
        _sn = q.get("slide_no")
        v.addWidget(QLabel("Original slide%s:"
                           % ((" (slide %s)" % _sn) if _sn else "")))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumHeight(260)
        lbl = QLabel()
        pm = QPixmap(img_path)
        if not pm.isNull():
            lbl.setPixmap(pm.scaledToWidth(
                620, Qt.TransformationMode.SmoothTransformation))
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        scroll.setWidget(lbl)
        v.addWidget(scroll)
    else:
        hint = QLabel("No original slide stored for this card. Newer imports keep "
                      "the source slide — re-import this bank to view it here.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        v.addWidget(hint)

    v.addWidget(QLabel("Question:"))
    stem_edit = QPlainTextEdit(_plain(q.get("stem", "")))
    stem_edit.setFixedHeight(84)
    v.addWidget(stem_edit)

    v.addWidget(QLabel("Choices — select the correct one (clear a box to remove it):"))
    grp = QButtonGroup(dlg)
    rows_host = QWidget()
    rows_v = QVBoxLayout(rows_host)
    rows_v.setContentsMargins(0, 0, 0, 0)
    rows = []                       # (radio, line_edit) in display order
    ci = _correct_index(q)

    def _add_row(text="", correct=False):
        rb = QRadioButton()
        grp.addButton(rb)
        le = QLineEdit(text)
        rb.setChecked(correct)
        row = QHBoxLayout()
        row.addWidget(rb)
        row.addWidget(le)
        w = QWidget()
        w.setLayout(row)
        rows_v.addWidget(w)
        rows.append((rb, le))

    for j, c in enumerate(q.get("choices") or []):
        _add_row(_plain(c), j == ci)
    if not rows:
        _add_row("", True)
    v.addWidget(rows_host)

    add_btn = QPushButton("+ Add choice")
    add_btn.clicked.connect(lambda: _add_row("", False))
    v.addWidget(add_btn)

    v.addWidget(QLabel("Explanation / rationale:"))
    exp_edit = QPlainTextEdit(_plain(q.get("explanation", "")))
    exp_edit.setFixedHeight(90)
    v.addWidget(exp_edit)

    btns = QHBoxLayout()
    btns.addStretch()
    cancel = QPushButton("Cancel")
    cancel.clicked.connect(dlg.reject)
    save = QPushButton("Save")
    save.setDefault(True)
    btns.addWidget(cancel)
    btns.addWidget(save)
    v.addLayout(btns)

    def _save():
        # Keep non-empty choices in order; the correct index is the checked row's
        # position among the kept choices.
        kept, correct_idx = [], None
        for rb, le in rows:
            t = le.text().strip()
            if not t:
                continue
            if rb.isChecked():
                correct_idx = len(kept)
            kept.append(t)
        q["stem"] = stem_edit.toPlainText().strip()
        q["choices"] = kept
        q["answer"] = correct_idx
        q["explanation"] = exp_edit.toPlainText().strip()
        # Resolved a previously-incomplete card?
        if q.get("incomplete") and q["stem"] and len(kept) >= 2 and correct_idx is not None:
            q.pop("incomplete", None)
            q.pop("figure_only", None)     # it's a real MCQ now, not a raw screenshot
        _rewrite_bank(dir_name, qs)
        # Push the edit onto the live Anki card.
        try:
            note["Question"] = _stem_html(q, dir_name)
            note["Choices"] = _choices_html(q)
            if "Answer" in note:
                note["Answer"] = _answer_letter(q)
            if "SlideNo" in note:
                note["SlideNo"] = str(q.get("slide_no") or "")
            if "Slide" in note:
                note["Slide"] = _slide_html(q, dir_name)
            if "AnsSlide" in note:
                note["AnsSlide"] = _ans_slide_html(q, dir_name)
            note["Explanation"] = _plain(q.get("explanation", ""))
            if not q.get("incomplete") and _INCOMPLETE_TAG in note.tags:
                note.tags = [t for t in note.tags if t != _INCOMPLETE_TAG]
            mw.col.update_note(note)
        except Exception as e:
            log("edit question note update: %s" % e)
        # Re-render if it's the card currently on screen.
        try:
            if r is not None and getattr(r, "card", None) is not None \
                    and r.card.nid == note.id:
                r.card.load()
                if getattr(r, "state", None) == "answer":
                    r._showAnswer()
                else:
                    r._showQuestion()
        except Exception:
            pass
        tooltip("Saved. The card and its bank were updated.")
        dlg.accept()
        if on_done:
            try:
                on_done()
            except Exception:
                pass

    save.clicked.connect(_save)
    dlg.exec()


def _stem_html(q, dir_name):
    from html import escape
    # figure_only: the question (stem + figure) lives in the screenshot, so show
    # just the image — the OCR'd stem is garbled figure/table text.
    html = "" if q.get("figure_only") else escape(_plain(q.get("stem", "")))
    if q.get("incomplete"):
        # An imported-for-diagnosis card: banner + always show the raw stem text
        # and the original slide image so the parse can be inspected/fixed.
        html = ('<div class="jp-incomplete">⚠ Incomplete parse — %s</div>'
                % escape(_plain(q.get("incomplete")))
                + escape(_plain(q.get("stem", ""))))
    for name in (q.get("media") or []):
        src = os.path.join(_qbanks_dir(), dir_name, "media", name)
        if os.path.isfile(src):
            try:
                fn = mw.col.media.add_file(src)
                html += '<div><img src="%s"></div>' % fn
            except Exception:
                pass
    return html


_INCOMPLETE_TAG = "Practice::Incomplete"


def _theme_tag(lecture):
    """The section/theme title (e.g. a "Glycogen Metabolism" title slide) as an
    Anki tag: spaces → underscores (Anki splits tags on spaces), grouped under a
    'Practice::' root so all theme tags sit together in the tag sidebar. None if
    the question has no theme."""
    t = re.sub(r"\s+", "_", (lecture or "").strip()).strip("_")
    return "Practice::" + t if t else None


_PRACTICE_CONF_NAME = "Janki Practice (slide order)"


def _ensure_practice_conf():
    """A deck-options group that shows new practice cards in **slide order**:
    gather by ascending position across the whole bank (ignoring the lecture
    subdecks) and don't re-sort. Returns its id, or None if the API differs."""
    try:
        conf = None
        for c in mw.col.decks.all_config():
            if c.get("name") == _PRACTICE_CONF_NAME:
                conf = c
                break
        if conf is None:
            conf = mw.col.decks.add_config(_PRACTICE_CONF_NAME)
        conf["newGatherPriority"] = 1     # LOWEST_POSITION → ascending position
        conf["newSortOrder"] = 1          # NO_SORT → keep the gathered (slide) order
        conf["new"]["order"] = 0          # in-order (not random) for old scheduler too
        conf["new"]["perDay"] = 9999      # work through the bank rather than 20/day
        mw.col.decks.update_config(conf)
        return conf["id"]
    except Exception as e:
        log("practice deck-config: %s" % e)
        return None


def _apply_practice_conf(did, cid):
    if not cid or not did:
        return
    try:
        deck = mw.col.decks.get(did)
        if deck and str(deck.get("conf")) != str(cid):
            mw.col.decks.set_config_id_for_deck_dict(deck, cid)
    except Exception as e:
        log("apply practice conf: %s" % e)


def _reposition_new(note, pos):
    """Pin a card's new-queue position to `pos` (slide order). Only touches cards
    still in the new queue, so it never disturbs already-scheduled reviews."""
    try:
        for cid in note.card_ids():
            c = mw.col.get_card(cid)
            if c.type == 0 and c.due != pos:   # 0 = new
                c.due = pos
                mw.col.update_card(c)
    except Exception as e:
        log("reposition new card: %s" % e)


def convert_bank_to_deck(bid):
    """Upsert one bank into Practice::<bank>. Returns (added, updated)."""
    meta = list_banks().get(bid)
    if not meta:
        return (0, 0)
    m = _ensure_model()
    name = (meta.get("name") or bid).replace("::", "-")
    base = "Practice::" + name
    did = mw.col.decks.id(base)          # bank deck (fallback when no lecture)
    dir_name = meta.get("dir", "")
    cid = _ensure_practice_conf()        # slide-order deck options
    _apply_practice_conf(mw.col.decks.id("Practice"), cid)
    _apply_practice_conf(did, cid)
    seen_dids = {did}
    added = updated = 0
    ordinal = 0
    for q in _bank_questions(dir_name):
        if not isinstance(q, dict):
            continue
        # A complete question needs a stem; an incomplete (diagnostic) card is kept
        # even with no stem, since its screenshot/partial data is the whole point.
        if not q.get("stem") and not q.get("incomplete"):
            continue
        ordinal += 1
        qid = _safe("%s_%d" % (bid, ordinal))
        # Each question's card goes into a per-lecture subdeck (Bank::Lecture) so the
        # bank expands by lecture; lecture-less questions stay in the bank deck. A
        # lecture may itself be nested with "::" (e.g. a merged bank stores
        # "<origbank>::<lecture>") — keep that hierarchy so each merged bank becomes a
        # subbank.
        segs = [s.strip() for s in (q.get("lecture") or "").split("::") if s.strip()]
        lec = "::".join(segs)
        qdid = mw.col.decks.id(base + "::" + lec) if lec else did
        if qdid not in seen_dids:
            _apply_practice_conf(qdid, cid)
            seen_dids.add(qdid)
        fields = {"Question": _stem_html(q, dir_name),
                  "Choices": _choices_html(q),
                  "Answer": _answer_letter(q),
                  "Explanation": _plain(q.get("explanation", "")),
                  "SlideNo": str(q.get("slide_no") or ""),
                  "Slide": _slide_html(q, dir_name),
                  "AnsSlide": _ans_slide_html(q, dir_name),
                  "QID": qid}
        tags = [str(t) for t in (q.get("tags") or [])]
        tt = _theme_tag(q.get("lecture"))   # tag the card by its section theme
        if tt and tt not in tags:
            tags.append(tt)
        if q.get("incomplete") and _INCOMPLETE_TAG not in tags:
            tags.append(_INCOMPLETE_TAG)    # flag diagnostic (incomplete) cards
        nids = mw.col.find_notes('note:"%s" QID:%s' % (_MODEL_NAME, qid))
        if nids:
            note = mw.col.get_note(nids[0])
            for k, val in fields.items():
                note[k] = val
            note.tags = tags
            mw.col.update_note(note)
            try:                              # re-file existing card into its lecture deck
                cids = note.card_ids()
                if cids:
                    mw.col.set_deck(cids, qdid)
            except Exception:
                pass
            updated += 1
        else:
            note = mw.col.new_note(m)
            for k, val in fields.items():
                note[k] = val
            note.tags = tags
            mw.col.add_note(note, qdid)
            added += 1
        # Pin new-queue position to slide order (with gather=LOWEST_POSITION this
        # makes the whole bank review in exact slideshow order across lectures).
        _reposition_new(note, ordinal)
    # Drop lecture subdecks the bank no longer uses (e.g. sections renamed by a
    # re-import) — only when they hold NO cards at all, deepest first.
    try:
        stale = sorted((d for d in mw.col.decks.all_names_and_ids()
                        if d.name.startswith(base + "::") and int(d.id) not in seen_dids),
                       key=lambda d: -d.name.count("::"))
        for d in stale:
            n_cards = mw.col.db.scalar(
                "select count() from cards where did = ? or odid = ?", int(d.id), int(d.id))
            kids = [x for x in mw.col.decks.all_names_and_ids()
                    if x.name.startswith(d.name + "::")]
            if not n_cards and not kids:
                mw.col.decks.remove([int(d.id)])
    except Exception as e:
        log("prune stale lecture decks: %s" % e)
    # Record the bank's deck id so a later deck rename can be synced back (see
    # reconcile_names).
    try:
        reg = _load_registry()
        if bid in reg["banks"] and reg["banks"][bid].get("did") != did:
            reg["banks"][bid]["did"] = int(did)
            _save_registry(reg)
    except Exception as e:
        log("store bank did: %s" % e)
    return (added, updated)


def convert_to_deck_dialog(on_done=None):
    """Confirm, then build/refresh the Practice deck (a subdeck per bank)."""
    from aqt.utils import tooltip, showInfo, askUser
    banks = list_banks()
    if not banks:
        tooltip("No question banks imported yet.")
        return
    if not askUser(
            "Create/update the “Practice” deck with a subdeck per bank "
            "(%d bank%s)?\n\nEach question becomes a normal card — front = "
            "question + choices, back = the same with the answer highlighted — "
            "tagged with its concept tags, so it syncs everywhere."
            % (len(banks), "" if len(banks) == 1 else "s")):
        return
    try:
        assign_deck_tags_from_headers()   # deterministic lecture tags first
        mine_concepts_from_banks()        # + concept mining (AI-free bridge)
        assign_content_tags()             # + best-fitting lecture tag by card content
    except Exception as e:
        log("deck-tag pass: %s" % e)
    tot_a = tot_u = 0
    for bid in banks:
        try:
            a, u = convert_bank_to_deck(bid)
            tot_a += a; tot_u += u
        except Exception as e:
            log("convert bank %s: %s" % (bid, e))
    try:
        mw.reset()
    except Exception:
        pass
    tooltip("Practice deck updated: %d new, %d updated." % (tot_a, tot_u),
            period=3500)
    if on_done:
        try:
            on_done()
        except Exception:
            pass


def map_questions_to_subdecks(qs, root_did, min_score=_DECK_MATCH_MIN):
    """File each question under the subdeck of `root_did` its lecture header names.
    Matched questions get `lecture` = the subdeck's path below the root (so the Practice
    deck mirrors that tree: Practice::<bank>::<subdeck path>), keep the original header
    in `src_lecture`, and borrow that subdeck's dominant card tags so practice links to
    those cards. Unmatched questions keep their header. Returns (matched, total)."""
    col = mw.col
    lec = _lectures()
    if col is None or lec is None or not root_did:
        return (0, len(qs))
    root = col.decks.name(root_did)
    subs = []
    for name, did in col.decks.children(root_did):
        rel = name[len(root) + 2:] if name.startswith(root + "::") else name
        subs.append((rel, did))
    if not subs:
        return (0, len(qs))
    tag_cache = {}

    def dominant_tags(did):
        if did in tag_cache:
            return tag_cache[did]
        dids = [did] + [d for _n, d in col.decks.children(did)]
        ids = ",".join(str(int(d)) for d in dids)
        rows = col.db.list("select n.tags from notes n where n.id in (select nid from cards "
                           "where did in (%s) or odid in (%s))" % (ids, ids))
        cnt = collections.Counter(t for r in rows for t in set((r or "").split())
                                  if not t.lower().startswith(("leech", "marked")))
        n = max(1, len(rows))
        tag_cache[did] = [t for t, c in cnt.most_common(3) if c >= 0.3 * n]
        return tag_cache[did]

    best_for, matched = {}, 0
    for q in qs:
        if q.get("src_lecture"):
            continue                           # already placed (explicit tag map)
        header = (q.get("lecture") or "").strip()
        if not header:
            continue
        if header not in best_for:
            best, best_s = None, 0.0
            for rel, did in subs:
                leaf = rel.split("::")[-1]
                sc = max(_match_score(lec, header, leaf),
                         _match_score(lec, header, rel.replace("::", " ")))
                # tie → the deeper (more specific) subdeck
                if sc > best_s or (sc == best_s and best and rel.count("::") > best[0].count("::")):
                    best, best_s = (rel, did), sc
            best_for[header] = best if best_s >= min_score else None
        hit = best_for[header]
        if hit:
            _place(q, hit, header, dominant_tags)
            matched += 1
    # Fallback when the bank's organisation doesn't mirror the deck's: compare what the
    # questions SAY with the cards in each subdeck (TF-IDF, cosine). Questions sharing a
    # header vote as a group (one lecture's questions usually belong together); a lone /
    # headerless question has to clear a higher bar on its own.
    left = [q for q in qs if not q.get("src_lecture")]
    if left:
        try:
            matched += _content_map(col, subs, left, dominant_tags)
        except Exception as e:
            log("subdeck content map: %s" % e)
    return (matched, len(qs))


def _place(q, hit, header, dominant_tags):
    rel, did = hit
    q["src_lecture"] = header or "(none)"
    q["lecture"] = rel
    extra = set(dominant_tags(did))
    try:
        extra.add("deck:" + mw.col.decks.name(did))   # match cards in that exact deck
    except Exception:
        pass
    q["tags"] = sorted(set(q.get("tags") or []) | extra)


_CM_GROUP_MIN, _CM_SINGLE_MIN, _CM_MARGIN = 0.10, 0.16, 1.25


def _content_map(col, subs, qs, dominant_tags):
    import math
    # profile = the cards sitting DIRECTLY in each subdeck (parents just aggregate kids)
    prof = {}
    for rel, did in subs:
        rows = col.db.list("select n.flds from notes n where n.id in "
                           "(select nid from cards where did=? or odid=?)", did, did)
        if rows:
            c = collections.Counter()
            for f in rows:
                c.update(set(_ct_tokens(f.replace("\x1f", " "))))
            prof[(rel, did)] = c
    if not prof:
        return 0
    n = len(prof)
    df = collections.Counter(w for c in prof.values() for w in c)
    idf = {w: math.log((n + 1) / (d + 0.5)) for w, d in df.items()}
    vecs = {}
    for k, c in prof.items():
        v = {w: (1 + math.log(cnt)) * idf[w] for w, cnt in c.items()}
        nrm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        vecs[k] = (v, nrm)

    def qtext(q):
        return " ".join([q.get("stem", ""), " ".join(q.get("choices") or []),
                         q.get("explanation", ""), q.get("objective", ""),
                         q.get("lecture", "")])

    def scores(text):
        tk = collections.Counter(w for w in _ct_tokens(text) if w in idf)
        qv = {w: (1 + math.log(c)) * idf[w] for w, c in tk.items()}
        qn = math.sqrt(sum(x * x for x in qv.values())) or 1.0
        return {k: sum(qv[w] * v.get(w, 0.0) for w in qv) / (qn * nrm)
                for k, (v, nrm) in vecs.items()}

    by_rel = {rel: did for rel, did in subs}

    def pick(sc, floor):
        if not sc:
            return None
        ranked = sorted(sc.items(), key=lambda kv: -kv[1])
        (k1, s1) = ranked[0]
        if s1 < floor:
            return None
        if len(ranked) < 2 or s1 >= ranked[1][1] * _CM_MARGIN:
            return k1
        # Near-tie between siblings (e.g. Hypersensitivity::KCOM vs ::cobo, both the same
        # topic from two sources): file it under their shared parent instead of guessing.
        a, b = k1[0].split("::"), ranked[1][0][0].split("::")
        common = []
        for x, y in zip(a, b):
            if x != y:
                break
            common.append(x)
        par = "::".join(common)
        if par and par in by_rel:
            return (par, by_rel[par])
        return None

    groups = collections.defaultdict(list)
    for q in qs:
        groups[(q.get("lecture") or "").strip()].append(q)
    placed = 0
    for header, grp in groups.items():
        if header and len(grp) >= 2:
            per = [scores(qtext(q)) for q in grp]
            tot = collections.Counter()
            for sc in per:
                tot.update(sc)
            hit = pick({k: v / len(grp) for k, v in tot.items()}, _CM_GROUP_MIN)
            if hit:
                for q in grp:
                    _place(q, hit, header, dominant_tags)
                placed += len(grp)
                continue
            # the group is mixed: fall through and place members one by one
        for q in grp:
            hit = pick(scores(qtext(q)), _CM_SINGLE_MIN)
            if hit:
                _place(q, hit, header, dominant_tags)
                placed += 1
    return placed


def find_tag_map(docx_path):
    """A `<name>_tag_map.csv` beside the .docx (also tolerates a numbered copy like
    Bank_2.docx → Bank_tag_map.csv). None if there isn't one."""
    d, base = os.path.split(os.path.splitext(docx_path)[0])
    for stem in (base, re.sub(r"[_ ]\d+$", "", base)):
        p = os.path.join(d, stem + "_tag_map.csv")
        if os.path.isfile(p):
            return p
    return None


def apply_tag_map(qs, csv_path, root_name=None):
    """Apply an explicit question→deck/tag map. CSV columns: Q (question number),
    a deck column (full deck path), optionally a tag column and the Stem (a stem prefix
    guards against a map made for a different bank/order). The deck becomes the
    question's Practice subdeck path below `root_name` (or below the decks' shared
    prefix); the tag is added to the question. Returns rows applied."""
    import csv
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return 0
    cols = list(rows[0].keys())
    qcol = next((c for c in cols if c.strip().lower() in ("q", "#", "question", "num", "number")), cols[0])
    dcol = next((c for c in cols if "deck" in c.lower()), None)
    tcols = [c for c in cols if "tag" in c.lower()]
    scol = next((c for c in cols if c.strip().lower() == "stem"), None)
    decks = [(r.get(dcol) or "").strip() for r in rows] if dcol else []
    if not root_name and decks:
        parts = [d.split("::") for d in decks if d]
        common = []
        for seg in zip(*parts):
            if len(set(seg)) != 1:
                break
            common.append(seg[0])
        if parts and all(len(p) == len(common) for p in parts):
            common = common[:-1]               # every row in one deck → keep its leaf
        root_name = "::".join(common)
    byid = {str(q.get("id", "")).lstrip("q"): q for q in qs}
    n = 0
    for r in rows:
        q = byid.get(str(r.get(qcol, "")).strip().lstrip("qQ"))
        if q is None:
            continue
        st = (r.get(scol) or "").strip().lower()[:30] if scol else ""
        if st and st not in (q.get("stem") or "").lower():
            continue                           # map row is for a different question
        deck = (r.get(dcol) or "").strip() if dcol else ""
        if deck:
            rel = deck[len(root_name) + 2:] if root_name and deck.startswith(root_name + "::") else deck
            q["src_lecture"] = q.get("lecture") or "(none)"
            q["lecture"] = rel
        tags = {t for c in tcols for t in (r.get(c) or "").split() if t}
        if deck:
            tags.add("deck:" + deck)               # match cards in that exact deck
        if tags:
            q["tags"] = sorted(set(q.get("tags") or []) | tags)
        if deck or tags:
            n += 1
    return n


def _subdeck_roots():
    """Decks that have subdecks, for the map-to picker (Practice banks excluded)."""
    out = []
    try:
        for d in mw.col.decks.all_names_and_ids():
            if d.name.split("::")[0] == "Practice":
                continue
            if mw.col.decks.children(d.id):
                out.append((d.name, d.id))
    except Exception:
        pass
    return sorted(out, key=lambda x: x[0].lower())


def docx_estimate_dialog(on_done=None, path=None, build_deck=True):
    """Pick a .docx, show how many questions it yields, then (on confirm) build a
    .qb next to it and import it. Untagged → matches by text similarity.
    Pass ``path`` to skip the file picker (e.g. a file dropped onto the list)."""
    from aqt.qt import QFileDialog, QMessageBox
    from aqt.utils import tooltip, showWarning
    if not path:
        path, _ = QFileDialog.getOpenFileName(
            mw, "Build .qb from .docx", "", "Word documents (*.docx)")
    if not path:
        return
    try:
        qs = _parse_any_docx(path)
    except Exception as e:
        showWarning("Could not read .docx:\n\n%s" % e)
        return
    if not qs:
        showWarning("No questions found — the .docx isn't in the expected format.")
        return
    lects = len({q.get("lecture") for q in qs if q.get("lecture")})
    imgs = sum(1 for q in qs if q.get("media_rids"))
    from aqt.qt import (QDialog, QVBoxLayout, QLabel, QComboBox, QDialogButtonBox,
                        QHBoxLayout)
    dlg = QDialog(mw)
    dlg.setWindowTitle("Build .qb from .docx")
    lay = QVBoxLayout(dlg)
    lay.addWidget(QLabel("Parsed %d questions across %d lectures (%d with images).\n\n"
                         "Create a .qb and import it now?" % (len(qs), lects, imgs)))
    row = QHBoxLayout()
    row.addWidget(QLabel("Map to subdecks of:"))
    combo = QComboBox()
    combo.addItem("Don't map (group by lecture header)", 0)
    for name, did in _subdeck_roots():
        combo.addItem(name, did)
    row.addWidget(combo, 1)
    lay.addLayout(row)
    tag_map = [find_tag_map(path)]
    from aqt.qt import QCheckBox, QPushButton
    mrow = QHBoxLayout()
    use_map = QCheckBox()
    use_map.setToolTip("Questions listed in the CSV go exactly where it says (deck + "
                       "tag); anything it doesn't cover falls back to matching.")

    def _label():
        if tag_map[0]:
            use_map.setText("Use tag map: %s" % os.path.basename(tag_map[0]))
            use_map.setEnabled(True)
        else:
            use_map.setText("No tag map (.csv: Q, deck, tag, Stem)")
            use_map.setChecked(False)
            use_map.setEnabled(False)
    use_map.setChecked(bool(tag_map[0]))
    _label()
    pick = QPushButton("Choose tag map…")

    def _pick():
        p, _ = QFileDialog.getOpenFileName(dlg, "Choose tag map", os.path.dirname(path),
                                           "CSV (*.csv)")
        if p:
            tag_map[0] = p
            use_map.setChecked(True)
            _label()
    pick.clicked.connect(_pick)
    mrow.addWidget(use_map, 1)
    mrow.addWidget(pick)
    lay.addLayout(mrow)
    hint = QLabel("Each question's “Lecture:” header is matched to a subdeck name; matched "
                  "questions land in the same subdeck path under Practice and link to "
                  "those cards' tags.")
    hint.setWordWrap(True)
    hint.setStyleSheet("color: gray; font-size: 11px;")
    lay.addWidget(hint)
    bb = QDialogButtonBox()
    bb.addButton("Create && import", QDialogButtonBox.ButtonRole.AcceptRole)
    bb.addButton("Cancel", QDialogButtonBox.ButtonRole.RejectRole)
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    lay.addWidget(bb)
    if not dlg.exec():
        return
    map_did = combo.currentData() or 0
    use_csv = tag_map[0] if (tag_map[0] and use_map.isChecked()) else None
    root_nm = mw.col.decks.name(map_did) if map_did else None
    _docx_import_bg(path, qs, use_csv, map_did, root_nm, build_deck, on_done)


class _ImportProgress:
    """Floating glass progress panel (Janki's tooltip/tray look), NON-modal so Anki
    stays usable. The bar is custom-painted and animated: it glides to each stage and
    keeps creeping toward the next one during a long step, so it never sits frozen."""

    def __init__(self, title):
        import time
        from aqt.qt import QWidget, Qt, QTimer, QFont
        from ..user import glass as _glass
        self._glass = _glass
        self.title, self.text = title, "Starting…"
        self.shown = 0.0        # fraction currently drawn
        self.base = 0.0         # fraction for the current stage
        self.cap = 0.06         # creep limit: just short of the next stage
        self.t0 = time.monotonic()
        prog = self

        class _W(QWidget):
            def paintEvent(self, _ev):
                prog._paint(self)
        w = _W(mw, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
               | Qt.WindowType.WindowStaysOnTopHint)
        w.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        w.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        w.setFixedSize(340, 78)
        self.font_t = QFont(".AppleSystemUIFont", 12)
        self.font_t.setBold(True)
        self.font_s = QFont(".AppleSystemUIFont", 11)
        try:
            g = mw.geometry()
            w.move(g.right() - 360, g.bottom() - 110)
        except Exception:
            pass
        w.show()
        try:
            _glass.frost_popup_window(w, corner=12)
        except Exception:
            pass
        self.w = w
        self.timer = QTimer(w)
        self.timer.timeout.connect(self._tick)
        self.timer.start(16)                         # ~60 fps

    def _tick(self):
        # creep within the stage (slows as it nears the cap), then ease the drawn
        # value toward the target — smooth regardless of how bursty the stages are
        self.base = min(self.cap, self.base + (self.cap - self.base) * 0.004)
        target = self.base
        self.shown += (target - self.shown) * 0.12
        self.w.update()

    def _paint(self, w):
        from aqt.qt import QPainter, QColor, QRectF, Qt
        try:
            self._glass.paint_glass_pill(w, 12.0)
        except Exception:
            pass
        p = QPainter(w)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        fg = QColor(255, 255, 255, 235)
        p.setPen(fg)
        p.setFont(self.font_t)
        p.drawText(QRectF(16, 10, w.width() - 80, 20), Qt.AlignmentFlag.AlignLeft, self.title)
        p.setFont(self.font_s)
        p.setPen(QColor(255, 255, 255, 170))
        p.drawText(QRectF(w.width() - 70, 10, 54, 20), Qt.AlignmentFlag.AlignRight,
                   "%d%%" % round(self.shown * 100))
        p.drawText(QRectF(16, 30, w.width() - 32, 18), Qt.AlignmentFlag.AlignLeft, self.text)
        track = QRectF(16, 56, w.width() - 32, 6)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 40))
        p.drawRoundedRect(track, 3, 3)
        if self.shown > 0.002:
            fill = QRectF(track.x(), track.y(), max(6.0, track.width() * self.shown), track.height())
            p.setBrush(QColor(255, 255, 255, 210))
            p.drawRoundedRect(fill, 3, 3)
        p.end()

    def step(self, i, n, text):
        def _ui():
            self.text = text
            self.base = max(self.base, i / float(n))
            self.cap = min(0.98, (i + 1) / float(n) - 0.01)
        mw.taskman.run_on_main(_ui)

    def close(self):
        from aqt.qt import QTimer
        def _fin():
            try:
                self.timer.stop()
                self.w.close()
                self.w.deleteLater()
            except Exception:
                pass
        # finish the sweep to 100% before disappearing
        self.base = self.cap = 1.0
        self.text = "Done"
        QTimer.singleShot(350, _fin)


def _docx_import_bg(path, qs, use_csv, map_did, root_nm, build_deck, on_done):
    """Run the slow parts of a .docx import off the main thread: mapping, writing the
    .qb, extracting it, and the tagging passes over every bank. Only the Practice deck
    build (collection writes) comes back to the main thread at the end."""
    from aqt.operations import QueryOp
    from aqt.utils import tooltip, showWarning
    prog = _ImportProgress("Importing question bank")
    N = 7
    res = {"from_map": 0, "mapped": None}

    def op(col):
        if use_csv:
            prog.step(0, N, "Applying tag map…")
            res["from_map"] = apply_tag_map(qs, use_csv, root_nm)
        if map_did:
            prog.step(1, N, "Matching questions to subdecks…")
            try:
                res["mapped"] = map_questions_to_subdecks(qs, map_did)
            except Exception as e:
                log("docx subdeck map: %s" % e)
        prog.step(2, N, "Writing .qb…")
        out, man = _write_qb(path, qs)
        prog.step(3, N, "Extracting bank…")
        man = import_qb(out, build_deck=False, enrich=False, sync_deck=False)
        prog.step(4, N, "Tagging from lecture map + headers…")
        retag_from_lecture_map()
        res["deck_tagged"] = assign_deck_tags_from_headers()[0]
        prog.step(5, N, "Mining concepts from text…")
        res["mined"] = mine_concepts_from_banks()[0]
        try:
            assign_content_tags()
        except Exception as e:
            log("content tags: %s" % e)
        _Q_CACHE.clear()
        res["man"] = man
        return man

    def done(man):
        prog.step(6, N, "Building Practice deck…")
        bid = None
        try:
            bid = man.get("id")
            if bid and (build_deck or _practice_deck_exists()):
                convert_bank_to_deck(bid)
                mw.reset()
        except Exception as e:
            log("docx import deck build: %s" % e)
        prog.close()
        _sfx_loaded()
        mapped = res["mapped"]
        tooltip("Imported “%s” (%d questions); %s%d deck-tagged from headers, %d concept-"
                "matched from text." % (man.get("name"), len(qs),
                                        (("%d from tag map; " % res["from_map"]) if res["from_map"] else "")
                                        + (("%d/%d mapped to subdecks; " % mapped) if mapped else ""),
                                        res.get("deck_tagged", 0), res.get("mined", 0)))
        if on_done:
            try:
                on_done()
            except Exception:
                pass

    def failed(e):
        prog.close()
        showWarning("Could not create/import .qb:\n\n%s" % e)

    QueryOp(parent=mw, op=op, success=done).failure(failed).run_in_background()


# ---------------------------------------------------------------------------
# Learning-objectives → lecture→tag map (fresh-install helper). A course "learning
# objectives" .docx lists each lecture as an ALL-CAPS title followed by its
# objectives. We extract (title, objectives), build a prompt asking an AI to map
# each lecture to the best LOCAL tags, then expand/​write the reply into a proper
# lecture→tag map JSON. Runtime is 100% local; the AI step is a one-time paste the
# user runs in their own session.
# ---------------------------------------------------------------------------
_LO_DAY_RE = re.compile(r"^\s*WEEK\s+\d+\b", re.I)
_LO_CUT_RE = re.compile(r"\b(with the material|with the information|these "
                        r"learning objectives|the student should)\b", re.I)


def _lo_is_title(head):
    letters = [c for c in head if c.isalpha()]
    if len(letters) < 3:
        return False
    return sum(1 for c in letters if c.isupper()) / len(letters) >= 0.85


def _lo_title(line):
    """If `line` begins a lecture, return its clean title; else None. A title is
    the ALL-CAPS lecture name before any intro clause ('… With the material
    presented in this lecture…') or first sentence break."""
    if _LO_DAY_RE.match(line):
        return None                       # 'WEEK 1: TUESDAY' day marker, not a title
    head = _LO_CUT_RE.split(line, maxsplit=1)[0]
    head = re.split(r"\.\s", head, maxsplit=1)[0]  # 'GLYCOLYSIS. These…' → 'GLYCOLYSIS'
    head = head.strip().rstrip(".:").strip()
    return head if _lo_is_title(head) else None


def lo_docx_lectures(path):
    """[(title, [objective, …]), …] parsed from a learning-objectives .docx."""
    out, cur = [], None
    for text, _embeds in _docx_paragraphs(path):
        line = text.strip()
        if not line:
            continue
        title = _lo_title(line)
        if title:
            cur = [title, []]
            out.append(cur)
        elif cur is not None:
            if line.startswith("*") and "asterisk" in line.lower():
                continue                  # skip the legend note line
            cur[1].append(line)
    return [(t, objs) for t, objs in out if objs]   # drop stray title-less caps


def _relevant_concept_leaves(lectures, extra_titles=None, coverage=None):
    """Narrow the ~1.9k #Subjects concept candidates to only what the COURSE covers.

    Keep a concept leaf only if enough of its distinctive words appear in the
    lecture content — the LO titles + objectives we're mapping, plus any lecture
    titles already in the configured tag map (calendar/spreadsheet) when available.
    Reuses the lecture engine's own tokenizer (_match_tokens / _key_tokens) and the
    `match_coverage` knob, so it behaves like every other match in Janki. Falls back
    to the full list if the engine or a vocabulary isn't available."""
    all_leaves = sorted({t.split("::")[-1] for t in _concept_tags()})
    lec = _lectures()
    if lec is None:
        return all_leaves
    if coverage is None:
        try:
            coverage = float(_cfg().get("match_coverage", 0.6))
        except Exception:
            coverage = 0.6
    # Course vocabulary: distinctive tokens from every title + objective (+ any
    # external lecture titles). One flat set → O(1) membership per concept token.
    vocab = set()
    for title, objs in lectures:
        vocab.update(lec._key_tokens(lec._match_tokens(title)))
        for o in objs:
            vocab.update(lec._key_tokens(lec._match_tokens(o)))
    for t in (extra_titles or []):
        vocab.update(lec._key_tokens(lec._match_tokens(t)))
    if not vocab:
        return all_leaves
    kept = []
    for leaf in all_leaves:
        toks = lec._key_tokens(lec._match_tokens(leaf.strip("*")))
        if not toks:                      # acronym/short leaf → can't judge; keep it
            kept.append(leaf)
            continue
        if sum(1 for t in toks if t in vocab) / len(toks) >= coverage:
            kept.append(leaf)
    return kept


def build_lo_tagmap_prompt(lectures, branches=None, hutch_on=True, aj_on=True,
                           concepts=True, narrow=True, extra_titles=None,
                           max_objectives=12):
    """Prompt that maps each lecture (title + objectives) to local tags. Each
    candidate family is toggleable to trade coverage for tokens: concepts (AnKing
    #Subjects leaf names, compact + expanded back on apply), AJ, Hutch (full
    lecture-tag paths, often a 1:1 match for a lecture). When `narrow` is on the
    concept list is pruned to only what the course content covers (see
    _relevant_concept_leaves). Returns (prompt, stats)."""
    if not concepts:
        concept_leaves = []
    elif narrow:
        concept_leaves = _relevant_concept_leaves(lectures, extra_titles)
        if branches is not None:          # optional extra branch filter on top
            bmap = _concept_branches()
            allowed = {l for b, v in bmap.items() if b in set(branches) for l in v}
            concept_leaves = [l for l in concept_leaves if l in allowed]
    elif branches is None:
        concept_leaves = sorted({t.split("::")[-1] for t in _concept_tags()})
    else:
        bmap = _concept_branches()
        sel = set(branches)
        concept_leaves = sorted({l for b, v in bmap.items() if b in sel for l in v})
    hutch = _family_tags("hUtChCOM") if hutch_on else []
    aj = _family_tags("AJ_UCCOM_keep") if aj_on else []

    sections = []
    if concept_leaves:
        sections.append("  • Concepts — AnKing #Subjects concept names; return the "
                        "name EXACTLY as shown (keep any leading '*').")
    if aj:
        sections.append("  • AJ — full AJ_UCCOM_keep lecture tags; return the whole "
                        ":: path.")
    if hutch:
        sections.append("  • Hutch — full hUtChCOM tags; return the whole :: path.")

    ex_title = lectures[0][0] if lectures else "Some Lecture"
    ex_tag = (concept_leaves[0] if concept_leaves else
              aj[0] if aj else hutch[0] if hutch else "Some_Concept")

    header = (
        "You are an expert medical educator building a LECTURE → ANKI TAG map. For "
        "each lecture below (its title + learning objectives), choose the tag(s) "
        "whose cards a student should study for that lecture.\n\n"
        "A shared CANDIDATE TAGS list is given once below, in %d section(s):\n"
        % len(sections) + "\n".join(sections) + "\n\n"
        "For EACH lecture:\n"
        "• Prefer the ONE AJ/Hutch lecture tag that names the same lecture, if present.\n"
        "• Add UP TO 3 concept tags the objectives clearly cover; fewer is better.\n"
        "• Choose ONLY from the candidate list and copy each choice "
        "character-for-character. Never invent or alter a tag.\n"
        "• Use [] only if truly nothing fits.\n\n"
        "Return ONLY a JSON object — no prose, no markdown fences — mapping each "
        "lecture title (verbatim) to its tag list. Example:\n"
        '  {"%s": ["%s"]}\n' % (ex_title, ex_tag)
    )

    out = [header, "=" * 64, "CANDIDATE TAGS"]
    if concept_leaves:
        out.append("\n-- Concepts (AnKing #Subjects) — return the name exactly --")
        out.extend("- %s" % t for t in concept_leaves)
    if aj:
        out.append("\n-- AJ (AJ_UCCOM_keep) — return the full tag exactly --")
        out.extend("- %s" % t for t in aj)
    if hutch:
        out.append("\n-- Hutch (hUtChCOM) — return the full tag exactly --")
        out.extend("- %s" % t for t in hutch)

    out.append("\n" + "=" * 64)
    out.append("LECTURES")
    for title, objs in lectures:
        out.append("\n### %s" % title)
        out.extend("- %s" % o for o in objs[:max_objectives])

    stats = {"lectures": len(lectures),
             "candidates": len(concept_leaves) + len(hutch) + len(aj),
             "concepts": len(concept_leaves), "hutch": len(hutch), "aj": len(aj)}
    return "\n".join(out), stats


def _tagmap_to_txt(m):
    """Serialize a {lecture: [tags]} map into Janki's ==== delimited .txt format
    (the same shape _build_lecture_map_txt reads)."""
    rule = "=" * 40
    out = []
    for name, tags in m.items():
        out.append(rule)
        out.append(name)
        out.append(rule)
        out.extend(tags)
        out.append("")
    return "\n".join(out)


def write_lo_tagmap(reply_path=None, raw=None, out_path=None):
    """Turn the AI's lecture→tag JSON reply (a file path OR pasted `raw` text) into
    a proper lecture→tag map: expand concept-leaf names to full collection tags and
    write it out. Saves to `out_path` (format by extension — .txt uses the ====
    format, anything else JSON); defaults to user_files/lecture_tagmap.json.
    Returns (map_path, lectures_written, kept, dropped)."""
    if raw is None:
        with open(reply_path, encoding="utf-8") as f:
            raw = f.read()
    raw = (raw or "").strip()
    if raw.startswith("```"):                       # tolerate ```json fences
        raw = re.sub(r"^```[a-zA-Z]*\n?|\n?```$", "", raw).strip()
    data = json.loads(raw)

    pairs = []
    if isinstance(data, dict):
        pairs = list(data.items())
    elif isinstance(data, list):
        for it in data:
            if isinstance(it, dict):
                name = it.get("name") or it.get("lecture") or it.get("title")
                pairs.append((name, it.get("tags") or it.get("tag") or []))

    valid = _collection_tags()
    concept_idx = _concept_leaf_index()
    lec = _lectures()
    out_map, kept, dropped = {}, 0, 0
    for name, tags in pairs:
        name = (name or "").strip()
        if not name:
            continue
        if isinstance(tags, str):
            tags = [tags]
        clean = []
        for x in (tags or []):
            t = str(x).strip()
            if not t:
                continue
            resolved = _resolve_returned_tag(t, valid, concept_idx, lec)
            if resolved:
                clean.extend(resolved)
                kept += len(resolved)
            else:
                dropped += 1
        if clean:
            out_map[name] = sorted(set(clean))

    if not out_path:
        out_path = os.path.join(os.path.dirname(_qbanks_dir()), "lecture_tagmap.json")
    if out_path.lower().endswith(".txt"):
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(_tagmap_to_txt(out_map))
    else:
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(out_map, f, ensure_ascii=False, indent=2)
    return out_path, len(out_map), kept, dropped
