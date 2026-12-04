"""Нарисовать значок для сборки (тот же, что рисует программа): notetaker.ico для Windows, notetaker.icns для macOS."""
import os, sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from notetaker.app import picture, save_icon  # noqa: E402

out = sys.argv[1] if len(sys.argv) > 1 else "notetaker.ico"
if out.endswith(".icns"):
    picture(size=1024).save(out)  # Pillow сам кладёт в icns размеры от 16 до 1024
else:
    save_icon(out)
print(out)
