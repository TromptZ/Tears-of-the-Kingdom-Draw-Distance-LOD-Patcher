"""Video memory detection for Windows (no third-party modules).

Part of Textures2K Patcher by Trompt (AGPL-3.0-or-later).

Order: DXGI (exact, works for every vendor) -> registry (64-bit QWORD) ->
nothing.  `wmic Win32_VideoController.AdapterRAM` is deliberately not used:
it is a 32-bit field and reports 4 GB for any card with more than that.
"""

import ctypes
import ctypes.wintypes as wt
import uuid


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wt.DWORD), ("HighPart", ctypes.c_long)]


class _ADAPTER_DESC1(ctypes.Structure):
    _fields_ = [("Description", wt.WCHAR * 128),
                ("VendorId", wt.UINT), ("DeviceId", wt.UINT),
                ("SubSysId", wt.UINT), ("Revision", wt.UINT),
                ("DedicatedVideoMemory", ctypes.c_size_t),
                ("DedicatedSystemMemory", ctypes.c_size_t),
                ("SharedSystemMemory", ctypes.c_size_t),
                ("AdapterLuid", _LUID), ("Flags", wt.UINT)]


def _guid(text):
    return _GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


_IID_FACTORY1 = "{770aae78-f26f-4dba-a829-253c83d1b387}"
_ADAPTER_FLAG_SOFTWARE = 0x2


def _call(obj, index, restype, argtypes, *args):
    """Invoke COM method `index` on the raw interface pointer `obj`."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(vtbl[index])(obj, *args)


def _release(obj):
    try:
        _call(obj, 2, ctypes.c_ulong, ())
    except Exception:
        pass


def _dxgi():
    dxgi = ctypes.WinDLL("dxgi.dll")
    create = dxgi.CreateDXGIFactory1
    create.restype = ctypes.c_long
    create.argtypes = [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
    iid = _guid(_IID_FACTORY1)
    factory = ctypes.c_void_p()
    if create(ctypes.byref(iid), ctypes.byref(factory)) != 0 or not factory:
        return None
    best = (0, "")
    try:
        i = 0
        while True:
            adapter = ctypes.c_void_p()
            hr = _call(factory, 12, ctypes.c_long, (wt.UINT, ctypes.POINTER(ctypes.c_void_p)),
                       i, ctypes.byref(adapter))
            if hr != 0 or not adapter:
                break
            try:
                desc = _ADAPTER_DESC1()
                # IDXGIAdapter1::GetDesc1(DXGI_ADAPTER_DESC1 *pDesc) - one argument only
                hr = _call(adapter, 10, ctypes.c_long,
                           (ctypes.POINTER(_ADAPTER_DESC1),),
                           ctypes.byref(desc))
                if hr == 0 and not (desc.Flags & _ADAPTER_FLAG_SOFTWARE):
                    mem = int(desc.DedicatedVideoMemory)
                    name = str(desc.Description).strip("\x00").strip()
                    if mem > best[0]:
                        best = (mem, name)
            finally:
                _release(adapter)
            i += 1
    finally:
        _release(factory)
    return best if best[0] else None


def _registry():
    import winreg
    base = (r"SYSTEM\CurrentControlSet\Control\Class"
            r"\{4d36e968-e325-11ce-bfc1-08002be10318}")
    best = 0
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as root:
        for i in range(32):
            try:
                sub = winreg.EnumKey(root, i)
            except OSError:
                break
            if not sub.isdigit():
                continue
            try:
                with winreg.OpenKey(root, sub) as k:
                    val, _ = winreg.QueryValueEx(k, "HardwareInformation.qwMemorySize")
                    best = max(best, int(val))
            except OSError:
                continue
    return (best, "registry") if best else None


def detect():
    """Return (bytes, source) for the largest dedicated GPU, or (None, None)."""
    for fn in (_dxgi, _registry):
        try:
            got = fn()
        except Exception:
            got = None
        if got and got[0] > 0:
            return got[0], fn.__name__.lstrip("_")
    return None, None
