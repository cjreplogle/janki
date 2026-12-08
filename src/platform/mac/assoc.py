"""macOS: make double-clicking .jank / .qb / .rp in Finder open Anki (Janki then imports
it — see features/file_open.py). Anki.app only declares .apkg/.colpkg, so these have
no handler on a fresh Mac. Uses Launch Services on the extension's dynamic UTI; only
claims extensions with no default app (or a stale / Parallels-proxy one), so a user's
own choice is never overridden. Checked every launch: another app can claim them later."""
import ctypes
import ctypes.util

from ...util.config import log

_EXTS = ("jank", "qb", "rp")
_UTF8 = 0x08000100
_ROLES_ALL = 0xFFFFFFFF


def _libs():
    cf = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreFoundation"))
    cs = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreServices"))
    cf.CFStringCreateWithCString.restype = ctypes.c_void_p
    cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    cf.CFBundleGetMainBundle.restype = ctypes.c_void_p
    cf.CFBundleGetIdentifier.restype = ctypes.c_void_p
    cf.CFBundleGetIdentifier.argtypes = [ctypes.c_void_p]
    cs.UTTypeCreatePreferredIdentifierForTag.restype = ctypes.c_void_p
    cs.UTTypeCreatePreferredIdentifierForTag.argtypes = [ctypes.c_void_p] * 3
    cs.LSSetDefaultRoleHandlerForContentType.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    cs.LSCopyDefaultRoleHandlerForContentType.restype = ctypes.c_void_p
    cs.LSCopyDefaultRoleHandlerForContentType.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    return cf, cs


def _stray(bundle_id, cs, cf, S, P) -> bool:
    """A handler Janki may replace: one that no longer exists on disk, or a Parallels /
    virtual-machine proxy for a Windows app (sharing a Windows Janki's .qb / .rp
    association into macOS — it opened question banks in the VM instead of Anki)."""
    try:
        cs.LSCopyApplicationURLsForBundleIdentifier.restype = ctypes.c_void_p
        cs.LSCopyApplicationURLsForBundleIdentifier.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFArrayGetCount.restype = ctypes.c_long
        cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
        cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
        cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
        cf.CFURLGetString.restype = ctypes.c_void_p
        cf.CFURLGetString.argtypes = [ctypes.c_void_p]
        arr = cs.LSCopyApplicationURLsForBundleIdentifier(S(bundle_id), None)
        if not arr or cf.CFArrayGetCount(arr) == 0:
            return True                   # gone
        url = P(cf.CFURLGetString(cf.CFArrayGetValueAtIndex(arr, 0))) or ""
        low = url.lower()
        return ("parallels" in low or "vmware" in low or "/applications%20(parallels)/" in low
                or "com.parallels." in bundle_id.lower())
    except Exception:
        return False


def _ns_set(ext) -> bool:
    """Anki (this running app's bundle) as the default for files ending .ext, via
    NSWorkspace.setDefaultApplicationAtURL:toOpenContentType:. False if unavailable."""
    try:
        from ctypes import c_void_p, c_char_p
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/UniformTypeIdentifiers.framework/UniformTypeIdentifiers")
        from ...util.bridge import _bridge
        msg, cls = _bridge()
        if not cls(b"UTType"):
            return False
        ns = lambda x: msg(c_void_p, cls(b"NSString"), b"stringWithUTF8String:", (c_char_p,), (x.encode(),))
        bundle = msg(c_void_p, cls(b"NSBundle"), b"mainBundle")
        app = msg(c_void_p, bundle, b"bundleURL") if bundle else None
        t = msg(c_void_p, cls(b"UTType"), b"typeWithFilenameExtension:", (c_void_p,), (ns(ext),))
        ws = msg(c_void_p, cls(b"NSWorkspace"), b"sharedWorkspace")
        if not (app and t and ws):
            return False
        msg(None, ws, b"setDefaultApplicationAtURL:toOpenContentType:completionHandler:",
            (c_void_p, c_void_p, c_void_p), (app, t, None))
        return True
    except Exception as e:
        log("mac assoc (NSWorkspace) .%s: %s" % (ext, e))
        return False


def register_file_types() -> bool:
    """True once every type opens in Anki or already has an app the user picked."""
    try:
        cf, cs = _libs()

        def S(x):
            return cf.CFStringCreateWithCString(None, x.encode(), _UTF8)

        def P(ref):
            if not ref:
                return None
            b = ctypes.create_string_buffer(512)
            cf.CFStringGetCString(ref, b, 512, _UTF8)
            return b.value.decode()

        bid = P(cf.CFBundleGetIdentifier(cf.CFBundleGetMainBundle()))
        if not bid or bid.startswith("org.python"):
            return False                  # dev run from a bare interpreter: no app to point at
        for ext in _EXTS:
            uti = cs.UTTypeCreatePreferredIdentifierForTag(
                S("public.filename-extension"), S(ext), None)
            cur = P(cs.LSCopyDefaultRoleHandlerForContentType(uti, _ROLES_ALL))
            if cur == bid:
                continue                  # already Anki
            if cur and not _stray(cur, cs, cf, S, P):
                continue                  # an app the user may have picked — leave it
            # NSWorkspace (macOS 12+) first: Launch Services' old call refuses (-50) to
            # take a type over from another app on current macOS
            if not _ns_set(ext):
                err = cs.LSSetDefaultRoleHandlerForContentType(uti, _ROLES_ALL, S(bid))
                if err:
                    log("mac assoc .%s: %s" % (ext, err))
        return True
    except Exception as e:
        log("mac file associations: %s" % e)
        return False
