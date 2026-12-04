"""macOS: кто держит микрофон, звук компьютера через Core Audio tap, Корзина, автозапуск, уведомления.

Нужен macOS 14.2 или новее: и список процессов с микрофоном, и запись звука компьютера без драйверов появились там.
- Звонок: Core Audio отдаёт список процессов, которые сейчас пишут звук (kAudioProcessPropertyIsRunningInput).
  Сам Notetaker (шкалы в окне тоже держат микрофон) в список не попадает — по номеру процесса.
- Звук собеседников: системный tap через catap (весь звук Mac, без BlackHole и других драйверов). Разрешение
  «Запись звука» macOS спросит при первой записи; без него tap отдаёт тишину, а не ошибку.
"""
import ctypes, ctypes.util, fcntl, os, plistlib, subprocess, sys, time

from .paths import DATA_DIR, FROZEN

DEFAULT_DEVICE = "По умолчанию macOS"
SYSTEM_SOUND = "весь звук Mac"
LAUNCH_AGENT = os.path.expanduser("~/Library/LaunchAgents/io.github.stanislavv8.notetaker.plist")
# служебные процессы Apple, которые слушают микрофон без звонка: «Привет, Siri», диктовка
SYSTEM_LISTENERS = ("corespeechd", "assistantd", "siri", "dictation", "speechrecognition", "controlcenter",
                    "coreaudiod", "notetaker", "python")


def _fourcc(s):
    return int.from_bytes(s.encode("ascii"), "big")


class _Addr(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


_CA = _CF = None


def _libs():
    global _CA, _CF
    if _CA is None:
        _CA = ctypes.CDLL(ctypes.util.find_library("CoreAudio"))
        _CF = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
        P = ctypes.POINTER
        _CA.AudioObjectGetPropertyDataSize.argtypes = [ctypes.c_uint32, P(_Addr), ctypes.c_uint32, ctypes.c_void_p,
                                                       P(ctypes.c_uint32)]
        _CA.AudioObjectGetPropertyDataSize.restype = ctypes.c_int32
        _CA.AudioObjectGetPropertyData.argtypes = [ctypes.c_uint32, P(_Addr), ctypes.c_uint32, ctypes.c_void_p,
                                                   P(ctypes.c_uint32), ctypes.c_void_p]
        _CA.AudioObjectGetPropertyData.restype = ctypes.c_int32
        _CF.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        _CF.CFStringGetCString.restype = ctypes.c_bool
        _CF.CFRelease.argtypes = [ctypes.c_void_p]
    return _CA, _CF


SYSTEM_OBJECT, SCOPE_GLOBAL, ELEMENT_MAIN = 1, _fourcc("glob"), 0
PROCESS_LIST, PROCESS_PID, PROCESS_BUNDLE, PROCESS_INPUT = (_fourcc(s) for s in ("prs#", "ppid", "pbid", "piri"))


def _get(obj, selector, ctype):
    ca, _ = _libs()
    addr, val = _Addr(selector, SCOPE_GLOBAL, ELEMENT_MAIN), ctype()
    size = ctypes.c_uint32(ctypes.sizeof(val))
    err = ca.AudioObjectGetPropertyData(obj, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(val))
    if err:
        raise OSError(f"Core Audio {selector:#x}: {err}")
    return val.value


def _ids(obj, selector):
    ca, _ = _libs()
    addr, size = _Addr(selector, SCOPE_GLOBAL, ELEMENT_MAIN), ctypes.c_uint32(0)
    if ca.AudioObjectGetPropertyDataSize(obj, ctypes.byref(addr), 0, None, ctypes.byref(size)) or not size.value:
        return []
    arr = (ctypes.c_uint32 * (size.value // 4))()
    if ca.AudioObjectGetPropertyData(obj, ctypes.byref(addr), 0, None, ctypes.byref(size), arr):
        return []
    return list(arr[:size.value // 4])


def _bundle(obj):
    _, cf = _libs()
    ref = _get(obj, PROCESS_BUNDLE, ctypes.c_void_p)
    if not ref:
        return ""
    try:
        buf = ctypes.create_string_buffer(512)
        return buf.value.decode("utf-8") if cf.CFStringGetCString(ref, buf, 512, 0x08000100) else ""
    finally:
        cf.CFRelease(ref)


def _process_name(pid):
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True, timeout=2).stdout
        return os.path.basename(out.strip())
    except Exception:
        return ""


def short_name(bundle, known):
    """us.zoom.xos → zoom, com.google.Chrome.helper → chrome: первое известное имя из known, иначе хвост."""
    low = bundle.lower()
    for k in known:
        if k in low:
            return k
    parts = [p for p in low.split(".") if p not in ("com", "ru", "us", "org", "io", "app", "desktop", "helper", "mac")]
    return parts[-1] if parts else low


_first_seen = {}


def mic_users(known=()):
    """Процессы, которые сейчас пишут звук с микрофона: {ключ: (имя, когда впервые увидели)}."""
    found, me = {}, os.getpid()
    for obj in _ids(SYSTEM_OBJECT, PROCESS_LIST):
        try:
            if not _get(obj, PROCESS_INPUT, ctypes.c_uint32):
                continue
            pid = _get(obj, PROCESS_PID, ctypes.c_int32)
            if pid == me:
                continue
            bundle = _bundle(obj) or _process_name(pid)
        except OSError:
            continue
        if not bundle or any(x in bundle.lower() for x in SYSTEM_LISTENERS):
            continue
        key = f"{bundle}#{pid}"
        found[key] = (short_name(bundle, known), _first_seen.setdefault(key, time.time()))
    for k in list(_first_seen):
        if k not in found:
            del _first_seen[k]
    return found


# --- звук ---

def input_devices():
    import sounddevice as sd
    return [d["name"] for d in sd.query_devices() if d["max_input_channels"] > 0]


def open_mic(name, callback):
    """Поток микрофона: callback(x int16-шкала float32 моно, частота). name None или не найден — по умолчанию."""
    import numpy as np, sounddevice as sd
    dev = None
    for i, d in enumerate(sd.query_devices()):
        if d["name"] == name and d["max_input_channels"] > 0:
            dev = i
    info = sd.query_devices(dev, "input")
    rate, ch = int(info["default_samplerate"]), max(1, min(2, int(info["max_input_channels"])))

    def cb(indata, frames, t, status):
        callback(indata.astype(np.float32).mean(axis=1), rate)

    s = sd.InputStream(device=dev, channels=ch, samplerate=rate, dtype="int16", blocksize=rate // 50, callback=cb)
    s.start()
    return s, info["name"]


def open_system(callback):
    """Весь звук Mac через Core Audio tap: callback(x int16-шкала float32 моно, частота)."""
    import numpy as np
    from catap import RecordingSession

    def on_buffer(b):
        f = b.format
        if f.is_float and f.bits_per_sample == 32:
            x = np.frombuffer(b.data, dtype=np.float32) * 32768
        elif f.bits_per_sample == 16:
            x = np.frombuffer(b.data, dtype=np.int16).astype(np.float32)
        else:
            return
        n = max(1, int(f.num_channels))
        callback(x[:len(x) // n * n].reshape(-1, n).mean(axis=1), int(f.sample_rate))

    session = RecordingSession.from_system_audio(on_buffer=on_buffer)
    session.start()
    return session


def close(stream):
    if stream is None:
        return
    for m in ("stop", "close"):
        try:
            getattr(stream, m)()
        except Exception:
            pass


# --- система ---

def open_path(path):
    subprocess.Popen(["open", path])


def to_trash(path):
    """В Корзину Finder — оттуда можно вернуть."""
    try:
        from Foundation import NSFileManager, NSURL
        ok, _, _ = NSFileManager.defaultManager().trashItemAtURL_resultingItemURL_error_(
            NSURL.fileURLWithPath_(os.path.abspath(path)), None, None)
        return bool(ok) and not os.path.exists(path)
    except Exception:
        return False


def _osa_text(s):
    return s.replace("\\", "\\\\").replace('"', '\\"')


def notify(text, title="Notetaker"):
    try:
        subprocess.Popen(["osascript", "-e", f'display notification "{_osa_text(text)}" with title "{_osa_text(title)}"'])
    except Exception:
        pass


def alert(text, title="Notetaker"):
    try:
        subprocess.run(["osascript", "-e", f'display alert "{_osa_text(title)}" message "{_osa_text(text)}"'], timeout=120)
    except Exception:
        pass


def startup_enabled():
    return os.path.exists(LAUNCH_AGENT)


def set_startup(on):
    """Автозапуск при входе в macOS — агент launchd в ~/Library/LaunchAgents."""
    if not on:
        if os.path.exists(LAUNCH_AGENT):
            os.remove(LAUNCH_AGENT)
        return
    args = [sys.executable, "--hidden"] if FROZEN else [sys.executable, "-m", "notetaker", "--hidden"]
    os.makedirs(os.path.dirname(LAUNCH_AGENT), exist_ok=True)
    with open(LAUNCH_AGENT, "wb") as f:
        plistlib.dump({"Label": "io.github.stanislavv8.notetaker", "ProgramArguments": args, "RunAtLoad": True,
                       "ProcessType": "Interactive"}, f)


_lock = None


def first_instance():
    """True — мы первые; False — Notetaker уже запущен (замок держит он)."""
    global _lock
    os.makedirs(DATA_DIR, exist_ok=True)
    _lock = open(os.path.join(DATA_DIR, "notetaker.lock"), "w")
    try:
        fcntl.flock(_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


class DockIcon:
    """Вместо значка в трее — значок в Dock и уведомления macOS: у Tk на Mac свой цикл событий, и значок
    в строке меню от pystray с ним не уживается. Те же методы, что у pystray.Icon, которые зовёт App."""

    def __init__(self):
        self.icon = self.title = None

    def notify(self, text, title="Notetaker"):
        notify(text, title)

    def update_menu(self):
        pass

    def run_detached(self):
        pass

    def stop(self):
        pass
