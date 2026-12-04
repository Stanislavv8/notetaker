# Сборка для macOS: pyinstaller packaging/notetaker-mac.spec --noconfirm  (запускает scripts/build.py)
# Notetaker.app: папочная сборка внутри бандла, значок, разрешения на микрофон и запись звука в Info.plist.
import os, re
from PyInstaller.utils.hooks import collect_all

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
VERSION = re.search(r'__version__ = "([^"]+)"', open(os.path.join(ROOT, "notetaker", "app.py"), encoding="utf-8").read())[1]
datas, binaries, hidden = [], [], ["notetaker.macos"]
for pkg in ("onnx_asr", "onnxruntime", "sherpa_onnx", "_soundfile_data", "_sounddevice_data", "sounddevice", "catap",
            "av", "sv_ttk", "pymorphy3", "pymorphy3_dicts_ru"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hidden += h
datas += [(os.path.join(ROOT, "models"), "models"), (os.path.join(ROOT, "notetaker", "ru_freq.txt.gz"), "notetaker")]

a = Analysis([os.path.join(ROOT, "scripts", "launcher.py")], pathex=[ROOT], binaries=binaries, datas=datas,
             hiddenimports=hidden, excludes=["matplotlib", "scipy", "pandas", "IPython", "pytest", "huggingface_hub",
                                             "pystray", "win32com", "pythoncom", "pyaudiowpatch"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Notetaker", console=False, argv_emulation=False)
coll = COLLECT(exe, a.binaries, a.datas, name="Notetaker")
app = BUNDLE(coll, name="Notetaker.app", icon=os.path.join(SPECPATH, "notetaker.icns"),
             bundle_identifier="io.github.stanislavv8.notetaker", version=VERSION,
             info_plist={
                 "CFBundleName": "Notetaker",
                 "CFBundleDisplayName": "Notetaker",
                 "CFBundleShortVersionString": VERSION,
                 "LSMinimumSystemVersion": "14.2",
                 "NSHighResolutionCapable": True,
                 "NSMicrophoneUsageDescription": "Notetaker записывает ваш голос на встречах, чтобы расшифровать их "
                                                 "на этом Mac. Запись никуда не отправляется.",
                 "NSAudioCaptureUsageDescription": "Notetaker записывает голоса собеседников из звонка, чтобы "
                                                   "расшифровать встречу на этом Mac. Запись никуда не отправляется.",
             })
