"""Приёмка Notetaker: сценарии из жизни, звонок имитируется, звук пишется с настоящих устройств.

Запуск: .venv\\Scripts\\python tests\\acceptance.py   (около минуты; работающий Notetaker не мешает)
Расшифровка подменена заглушкой — здесь проверяется само приложение; сжатие звука настоящее.
Всё пишется во временную папку: настоящие встречи и настройки не трогаются.

Критерии приёмки:
 1. Звонок начался → запись молча; уведомление «Пишу встречу», только когда запись дольше минуты.
 2. Звонок закончился → запись останавливается сама, встреча в списке, есть встреча.ogg и расшифровка.md.
 3. Голосовое в мессенджере или диктовка (микрофон занят меньше минуты) → ни уведомлений, ни встречи.
 4. «Не записывать» во время записи → файлы удалены, в списке ничего.
 5. Запись короче минуты не сохраняется.
 6. Ручной старт и стоп кнопкой; ручная запись не останавливается сама (переговорка без звонка);
    в списке виден ход расшифровки.
 7. Смена устройства посреди записи (несколько раз, обе дорожки) не вешает запись, дорожки не разъезжаются.
 8. Переход со встречи на встречу — запись идёт дальше, кончается, когда микрофон отпустили все.
 9. «Выход» во время записи сохраняет встречу и закрывает приложение быстро.
10. Брошенная запись (сбой посреди звонка) и прерванная расшифровка (звук уже сжат) подбираются при запуске.
11. Автозапись выключена → звонок не пишется.
12. Шкалы: окно открыто — меряют; окно скрыто — микрофон не занят; во время записи — показывают запись.
13. Повторный запуск показывает окно уже запущенного Notetaker.
14. Сбой расшифровки → понятная ошибка, «Расшифровать заново» доступна и работает; кнопки доступны только там,
    где нужны; «Скопировать для выжимки» кладёт в буфер промт и расшифровку.
15. Флажок автозапуска создаёт и удаляет ярлык.
16. Смена устройства в момент остановки записи не ломает звук для следующих записей.
19. Название встречи — из календаря (Outlook подменён), без календаря — по приложению; «О чём» — темы из
    расшифровки; «Переименовать» меняет название в списке и в заголовке расшифровки.
18. Файл на расшифровку (m4a, mp3, mp4, wav): кнопкой и запуском программы с файлом; исходник цел; голоса —
    «Спикер N», а не по каналам; «Расшифровать заново» работает; битый файл → понятная ошибка.
"""
import datetime, os, queue, shutil, socket, sys, tempfile, threading, time, traceback, wave

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from notetaker import app as n  # noqa: E402

TMP = tempfile.mkdtemp(prefix="notetaker-test-")
n.MEETINGS_DIR = os.path.join(TMP, "meetings")
n.DATA_DIR = os.path.join(TMP, "data")
n.LOG, n.HISTORY, n.SETTINGS = (os.path.join(n.DATA_DIR, f) for f in ("log.txt", "history.json", "settings.json"))
n.STARTUP_LNK = os.path.join(TMP, "Notetaker.lnk")
n.start_menu_shortcut = lambda: None  # настоящий ярлык в «Пуске» тест не трогает
n.PORT = 47898
n.POLL, n.CALL_AFTER, n.RELEASE_STOP, n.MIN_LEN = 0.2, 0.4, 0.8, 2

mic = {}  # имитация реестра «кто держит микрофон»
n.mic_users = lambda: dict(mic)
fail_transcribe = []
progress_seen = []


transcribed = []  # (запись, по каналам ли)


def fake_transcription(src, out, title, progress, channels=True):
    """Расшифровка-заглушка: ход, как у настоящей, и файл. Чтение файлов пользователя (convert) — настоящее."""
    check(os.path.getsize(src) > 0, "пустой встреча.ogg")
    transcribed.append((src, channels))
    for step in ("расшифровка 50%", "различаю голоса"):
        progress(step)
    if fail_transcribe:
        raise RuntimeError("сбой модели")
    with open(out, "w", encoding="utf-8") as f:
        f.write(f"# Расшифровка: {title}\n\n[00:00] Я: проверка\n")
        for k in range(3):
            f.write(f"[00:0{k + 1}] Собеседник 1: вебинар по ITSM, потом рассылка и вебинар, рассылка по ITSM\n")


n.run_transcription = fake_transcription
calendar = []  # что «стоит в календаре Outlook» во время записи
n.calendar_subject = lambda start, end: calendar[0] if calendar else None
meeting_end = []  # когда «кончилась по календарю» встреча, ради которой начали запись кнопкой
n.calendar_end = lambda started: meeting_end[0] if meeting_end else None
real_mark = n.App.mark


def spy_mark(self, i, status):
    progress_seen.append(status)
    return real_mark(self, i, status)


n.App.mark = spy_mark


class FakeIcon:
    def __init__(self):
        self.notes, self.icon, self.title = [], None, ""

    def notify(self, text, title=""):
        self.notes.append(text)

    def remove_notification(self):
        pass

    def update_menu(self):
        pass

    def run_detached(self):
        pass

    def stop(self):
        pass


results = []


def wait(cond, timeout, what):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    raise AssertionError(f"не дождался: {what} ({timeout} с)")


def check(cond, what):
    if not cond:
        raise AssertionError(what)


def case(num, title):
    def deco(fn):
        fn.num, fn.title = num, title
        return fn
    return deco


def ui(app, fn):
    """Выполнить в потоке окна и вернуть результат."""
    q = queue.Queue()
    app.root.after(0, lambda: q.put(_safe(fn)))
    ok, val = q.get(timeout=10)
    if not ok:
        raise val
    return val


def _safe(fn):
    try:
        return True, fn()
    except Exception as e:
        return False, e


def call(key, app_name, start):
    mic[key] = (app_name, start)


def hang_up(key):
    mic.pop(key, None)


def tracks_ok(folder):
    with wave.open(os.path.join(folder, "me.wav")) as a, wave.open(os.path.join(folder, "them.wav")) as b:
        return a.getnframes() / a.getframerate(), b.getnframes() / b.getframerate()


def select(app, i):
    wait(lambda: ui(app, lambda: app.tree.exists(str(i))), 2, "строки встречи в списке")
    ui(app, lambda: app.tree.selection_set(str(i)))
    time.sleep(0.5)


def state(app, btn):
    return ui(app, lambda: str(btn["state"]))


# ---------------- сценарии ----------------

@case(1, "звонок начался → запись молча, уведомление — когда запись дольше минуты")
def t_auto_start(app):
    app.icon.notes.clear()
    call("teams.exe", "Teams", 1)
    wait(lambda: app.state == "recording", 3, "начала записи")
    check(not app.icon.notes, f"уведомление до минуты записи (мешает при голосовых): {app.icon.notes}")
    wait(lambda: any("Пишу встречу" in x for x in app.icon.notes), n.MIN_LEN + 2, "уведомления после минуты записи")


@case(2, "звонок закончился → запись остановилась сама, встреча в списке")
def t_auto_stop(app):
    time.sleep(2.5)
    folder, before = app.folder, len(app.history)
    hang_up("teams.exe")
    wait(lambda: app.state == "idle", 5, "остановки после конца звонка (зависание?)")
    wait(lambda: len(app.history) == before + 1, 3, "встречи в списке")
    wait(lambda: any("Запись остановлена" in x for x in app.icon.notes), 2, "уведомления об остановке")
    wait(lambda: app.history[-1]["status"] == "расшифровка готова", 20, "обработки встречи")
    check(os.path.exists(os.path.join(folder, n.AUDIO)), "нет встреча.ogg")
    check(os.path.exists(os.path.join(folder, n.TRANSCRIPT)), "нет расшифровка.md")
    check(not n.has_tracks(folder), "сырые дорожки не удалены после сжатия")
    import soundfile as sf
    info = sf.info(os.path.join(folder, n.AUDIO))
    check(info.channels == 2 and info.duration > 2, f"встреча.ogg битый: {info.channels} кан., {info.duration:.1f} с")


@case(3, "голосовое в мессенджере — не встреча: ни уведомлений, ни записи")
def t_voice_note(app):
    wait(lambda: not app.processing and not app.jobs.qsize(), 30, "конца обработки прошлых встреч")
    n_before, before = len(os.listdir(n.MEETINGS_DIR)), len(app.history)
    app.icon.notes.clear()
    call("telegram.exe", "Telegram", 2)  # держит микрофон, пока надиктовывают голосовое
    wait(lambda: app.state == "recording", 3, "начала записи")
    time.sleep(n.MIN_LEN * 0.5)
    hang_up("telegram.exe")
    wait(lambda: app.state == "idle", 5, "остановки после голосового")
    time.sleep(1)
    check(not app.icon.notes, f"голосовое вызвало уведомления: {app.icon.notes}")
    check(len(os.listdir(n.MEETINGS_DIR)) == n_before and len(app.history) == before, "голосовое осталось встречей")
    check(app.state == "idle", "тот же звонок подхватился снова")


@case(4, "«Не записывать» во время записи")
def t_cancel_recording(app):
    before = len(app.history)
    call("zoom.exe", "Zoom", 3)
    wait(lambda: app.state == "recording", 4, "записи")
    folder = app.folder
    time.sleep(2.5)
    ui(app, app.cancel)
    wait(lambda: app.state == "idle", 5, "остановки после отмены")
    wait(lambda: not os.path.exists(folder), 3, "удаления файлов отменённой записи")
    check(len(app.history) == before, "отменённая встреча попала в список")
    hang_up("zoom.exe")


@case(5, "запись короче минимума не сохраняется")
def t_short(app):
    before = len(app.history)
    ui(app, app.main_action)
    wait(lambda: app.state == "recording", 3, "ручного старта")
    folder = app.folder
    time.sleep(0.5)
    ui(app, app.main_action)
    wait(lambda: app.state == "idle", 5, "ручной остановки")
    time.sleep(0.5)
    check(len(app.history) == before and not os.path.exists(folder), "короткая запись сохранилась")


@case(6, "ручной старт и стоп кнопкой")
def t_manual(app):
    before = len(app.history)
    ui(app, app.main_action)
    wait(lambda: app.state == "recording", 3, "ручного старта")
    wait(lambda: ui(app, lambda: app.main_btn["text"]) == "Остановить и расшифровать", 1, "кнопки «Остановить»")
    time.sleep(n.RELEASE_STOP + 1)
    check(app.state == "recording", "ручная запись остановилась сама: никто не держит микрофон (переговорка)")
    time.sleep(2.5)
    ui(app, app.main_action)
    wait(lambda: app.state == "idle", 5, "ручной остановки")
    wait(lambda: len(app.history) == before + 1, 3, "встречи в списке")
    wait(lambda: app.history[-1]["status"] == "расшифровка готова", 20, "обработки")
    check("расшифровка 50%…" in progress_seen and "различаю голоса…" in progress_seen, "в списке не видно хода расшифровки")


@case(7, "смена устройств посреди записи")
def t_switch(app):
    mics, spks = n.list_devices()
    ui(app, app.main_action)
    wait(lambda: app.state == "recording", 3, "старта")
    for k in range(3):
        for track, names in ((0, mics), (1, spks)):
            name = names[k % len(names)]
            done = threading.Event()

            def pick(t=track, nm=name):
                app.dev_vars[t].set(nm)
                app.pick_device(t)
                done.set()
            app.root.after(0, pick)
            check(done.wait(5), f"смена устройства зависла: {name}")
            check(app.rec.devices[track] == name, f"устройство не сменилось: {app.rec.devices[track]} вместо {name}")
            time.sleep(0.4)
    folder = app.folder
    rec = app.rec
    ui(app, app.cancel)  # отмена удалит папку — дорожки проверяем до неё, остановив запись вручную
    wait(lambda: app.state == "idle", 5, "остановки после смен устройств")
    del rec
    for t, key in ((0, "mic"), (1, "speaker")):
        app.dev_vars[t].set(n.DEFAULT_DEVICE)
        app.settings[key] = None


@case(17, "дорожки не разъезжаются после смен устройств")
def t_switch_sync(app):
    mics, spks = n.list_devices()
    folder = os.path.join(TMP, "sync")
    os.makedirs(folder)
    cap = n.Capture(None, None, folder)
    for k in range(3):
        cap.switch(0, mics[k % len(mics)])
        cap.switch(1, spks[k % len(spks)])
        time.sleep(0.4)
    cap.stop()
    a, b = tracks_ok(folder)
    check(abs(a - b) < 0.5, f"дорожки разъехались: {a:.2f} с и {b:.2f} с")


@case(16, "смена устройства в момент остановки не ломает звук")
def t_switch_at_stop(app):
    mics, _ = n.list_devices()
    for k in range(3):
        ui(app, app.main_action)
        wait(lambda: app.state == "recording", 3, "старта")
        rec = app.rec
        threading.Thread(target=lambda: rec.switch(0, mics[k % len(mics)]), daemon=True).start()
        ui(app, app.cancel)
        wait(lambda: app.state == "idle", 5, "остановки")
    ui(app, app.main_action)
    wait(lambda: app.state == "recording", 3, "записи после гонки смены и остановки (звук сломан?)")
    ui(app, app.cancel)
    wait(lambda: app.state == "idle", 5, "остановки")


@case(8, "переход со встречи на встречу")
def t_hop(app):
    before = len(app.history)
    call("teams.exe", "Teams", 10)
    wait(lambda: app.state == "recording", 4, "записи первой встречи")
    time.sleep(0.5)
    call("teams.exe", "Teams", 11)  # Teams переоткрыл микрофон для второй встречи
    hang_up("teams.exe")
    time.sleep(0.3)
    call("teams.exe", "Teams", 12)
    time.sleep(1.5)
    check(app.state == "recording", "запись прервалась на переходе между встречами")
    hang_up("teams.exe")
    wait(lambda: app.state == "idle", 5, "остановки после последней встречи")
    wait(lambda: len(app.history) == before + 1, 3, "одной встречи в списке")
    wait(lambda: ui(app, lambda: app.tree.get_children()[0]) == str(len(app.history) - 1), 2, "новой встречи сверху списка")
    time.sleep(1.5)
    check(app.state == "idle", "после конца встреч запись началась снова")


@case(11, "автозапись выключена")
def t_auto_off(app):
    ui(app, lambda: (app.auto_var.set(False), app.toggle_auto()))
    call("zoom.exe", "Zoom", 20)
    time.sleep(2)
    check(app.state == "idle", "при выключенной автозаписи звонок записался")
    hang_up("zoom.exe")
    ui(app, lambda: (app.auto_var.set(True), app.toggle_auto()))


@case(12, "шкалы")
def t_meters(app):
    ui(app, app.open_window)
    wait(lambda: app.monitor is not None, 3, "шкал при открытом окне")
    check(ui(app, lambda: app.dev_notes[0]["text"]).startswith(("сейчас:", "сигнала нет")), "нет строки с устройством")
    ui(app, app.root.withdraw)
    wait(lambda: app.monitor is None, 3, "освобождения микрофона при скрытом окне")
    ui(app, app.open_window)
    wait(lambda: app.monitor is not None, 3, "шкал после повторного открытия")
    ui(app, app.main_action)
    wait(lambda: app.state == "recording", 3, "старта")
    wait(lambda: app.monitor is None, 3, "переключения шкал на запись")
    ui(app, app.cancel)
    wait(lambda: app.state == "idle", 5, "отмены")


@case(13, "повторный запуск показывает окно")
def t_second_instance(app):
    ui(app, app.root.withdraw)
    socket.create_connection(("127.0.0.1", n.PORT), timeout=2).close()
    wait(lambda: ui(app, app.root.state) == "normal", 3, "показа окна")


@case(14, "сбой расшифровки, «Расшифровать заново», «Скопировать для выжимки»")
def t_processing(app):
    fail_transcribe.append(1)
    try:
        ui(app, app.main_action)
        wait(lambda: app.state == "recording", 3, "старта")
        time.sleep(2.5)
        ui(app, app.main_action)
        wait(lambda: app.history[-1]["status"].startswith("ошибка"), 20, "статуса ошибки")
    finally:
        fail_transcribe.clear()
    i = len(app.history) - 1
    check("Расшифровать заново" in app.history[i]["status"], "в ошибке не сказано, что делать")
    select(app, i)
    check(state(app, app.copy_btn) == "disabled", "«Скопировать для выжимки» доступна, хотя расшифровки нет")
    check(state(app, app.retry_btn) == "normal", "у упавшей записи недоступна «Расшифровать заново»")
    ui(app, app.retranscribe)
    wait(lambda: app.history[i]["status"] == "расшифровка готова", 20, "расшифровки заново по кнопке")
    time.sleep(0.5)
    check(state(app, app.copy_btn) == "normal", "«Скопировать для выжимки» недоступна у готовой расшифровки")
    ui(app, app.copy_for_summary)
    clip = ui(app, app.root.clipboard_get)
    check(clip.startswith(n.SUMMARY_PROMPT) and "Я: проверка" in clip, "в буфере нет промта или расшифровки")
    check(ui(app, lambda: app.flash_lbl["text"]).startswith("Скопировано"), "не сказали, что скопировано")
    ui(app, lambda: app.tree.selection_remove(app.tree.selection()))
    time.sleep(0.5)
    check(state(app, app.copy_btn) == "disabled" and state(app, app.retry_btn) == "disabled"
          and state(app, app.open_btn) == "disabled", "кнопки доступны без выбранной встречи")


def make_file(path, seconds=3):
    """Запись «с диктофона»: настоящий файл нужного формата, кодирует FFmpeg (PyAV)."""
    import av, numpy as np
    fmt = {".m4a": ("ipod", "aac"), ".mp3": ("mp3", "mp3"), ".mp4": ("mp4", "aac"), ".wav": ("wav", "pcm_s16le")}
    container, codec = fmt[os.path.splitext(path)[1]]
    with av.open(path, "w", format=container) as f:
        st = f.add_stream(codec, rate=44100, layout="mono")
        t = np.arange(44100 * seconds) / 44100
        x = (0.2 * np.sin(2 * np.pi * 300 * t)).astype(np.float32)
        for k in range(0, len(x), 1024):
            fr = av.AudioFrame.from_ndarray(x[None, k:k + 1024], format="flt", layout="mono")
            fr.sample_rate = 44100
            for pkt in st.encode(fr):
                f.mux(pkt)
        for pkt in st.encode(None):
            f.mux(pkt)


@case(18, "файл на расшифровку: m4a, mp3, mp4, wav — кнопкой и через второй запуск")
def t_import(app):
    src = os.path.join(TMP, "диктофон")
    os.makedirs(src)
    files = [os.path.join(src, f"Встреча {ext[1:]}{ext}") for ext in (".m4a", ".mp3", ".mp4", ".wav")]
    for f in files:
        make_file(f)
    before = len(app.history)
    ui(app, lambda: app.import_files(files[:3]))
    with socket.create_connection(("127.0.0.1", n.PORT), timeout=2) as c:  # как «Открыть с помощью» при запущенном
        c.sendall(files[3].encode("utf-8"))
    wait(lambda: len(app.history) == before + 4, 5, "всех файлов в списке")
    new = app.history[before:]
    wait(lambda: all(h["status"] == "расшифровка готова" for h in new), 60, f"расшифровки файлов: {[h['status'] for h in new]}")
    for h in new:
        check(os.path.exists(os.path.join(h["folder"], n.AUDIO)), f"нет встреча.ogg для {h['when']}")
        check(h["mins"] == 0, f"длина файла не посчитана: {h['mins']}")
        check(os.path.exists(h["source"]), "исходный файл пользователя пропал")
    check(all(not ch for s, ch in transcribed[-4:]), "файл расшифрован как запись Notetaker'а (по каналам «я / собеседники»)")
    import soundfile as sf
    check(sf.info(os.path.join(new[0]["folder"], n.AUDIO)).duration > 2.5, "встреча.ogg из m4a короче исходника")
    wait(lambda: ui(app, lambda: app.tree.get_children()[0]) == str(len(app.history) - 1), 2, "последнего файла сверху списка")
    i = before
    select(app, i)
    check(state(app, app.retry_btn) == "normal", "у файла недоступна «Расшифровать заново»")
    os.remove(os.path.join(new[0]["folder"], n.AUDIO))  # даже без копии — из исходника
    ui(app, app.retranscribe)
    wait(lambda: app.history[i]["status"] == "расшифровка готова", 30, "повторной расшифровки файла")
    bad = os.path.join(src, "битый.m4a")
    with open(bad, "wb") as f:
        f.write(b"not audio")
    ui(app, lambda: app.import_files([bad]))
    wait(lambda: app.history[-1]["status"].startswith("ошибка"), 20, "ошибки на битом файле")


@case(19, "название из календаря, темы «О чём», переименование")
def t_title(app):
    calendar.append("Планёрка маркетинга")
    i = len(app.history)
    try:
        ui(app, app.main_action)
        wait(lambda: app.state == "recording", 3, "старта")
        time.sleep(2.5)
        ui(app, app.main_action)
        wait(lambda: len(app.history) > i and app.history[i]["status"] == n.DONE, 30, "расшифровки")
    finally:
        calendar.clear()
    h = app.history[i]
    check(n.split_when(h)[1] == "Планёрка маркетинга", f"название не из календаря: {n.split_when(h)}")
    check({"вебинар", "ITSM", "рассылка"} <= set(h.get("topics") or []), f"темы не нашлись: {h.get('topics')}")
    wait(lambda: ui(app, lambda: app.tree.exists(str(i)) and "вебинар" in app.tree.item(str(i), "values")[3]), 2,
         "тем в колонке «О чём»")
    path = os.path.join(h["folder"], n.TRANSCRIPT)
    check(open(path, encoding="utf-8").readline().startswith("# Расшифровка: Планёрка маркетинга — "),
          "в заголовке расшифровки нет названия")
    select(app, i)
    import tkinter.simpledialog as sd
    real, sd.askstring = sd.askstring, lambda *a, **k: "Итоги недели"
    try:
        ui(app, app.rename)
    finally:
        sd.askstring = real
    wait(lambda: ui(app, lambda: app.tree.item(str(i), "values"))[1] == "Итоги недели", 2, "нового названия в списке")
    check(open(path, encoding="utf-8").readline().startswith("# Расшифровка: Итоги недели — "),
          "переименование не дошло до расшифровки")
    manual = [x for x in app.history if "вручную" in x["when"] and not x.get("title") and not x.get("name")]
    check(not manual or n.split_when(manual[0])[1] == "Запись вручную", "без календаря название не по приложению")


@case(20, "запись кнопкой после конца встречи: вопрос, «Ещё пишем», без ответа — стоп и хвост отрезан")
def t_calendar_stop(app):
    saved = n.CAL_ASK_AFTER, n.CAL_WAIT
    n.CAL_ASK_AFTER, n.CAL_WAIT = 0, 6
    meeting_end.append(datetime.datetime.now() - datetime.timedelta(minutes=30))
    try:
        before = len(app.history)
        ui(app, app.main_action)
        wait(lambda: app.state == "recording", 3, "ручного старта")
        wait(lambda: ui(app, lambda: bool(app.ask_win)), 10, "вопроса «остановить?»")
        check(any("Остановить?" in t for t in app.icon.notes), "нет уведомления о конце встречи")
        ui(app, app.keep_recording)
        check(not ui(app, lambda: app.ask_win) and app.state == "recording", "«Ещё пишем» не оставил запись")
        time.sleep(n.MIN_LEN + 1)  # иначе обрезанная до вопроса запись короче минимума и не сохранится
        app.ask_not_before = app.cal_next = 0  # не ждать 15 мин до повторного вопроса
        wait(lambda: ui(app, lambda: bool(app.ask_win)), 10, "повторного вопроса")
        asked = app.ask_at
        wait(lambda: app.state == "idle", n.CAL_WAIT + 10, "остановки без ответа")
        wait(lambda: not ui(app, lambda: app.ask_win), 2, "закрытия окна вопроса после остановки")
        wait(lambda: len(app.history) == before + 1, 3, "встречи в списке")
        h = app.history[-1]
        rec_sec = (datetime.datetime.fromtimestamp(asked) - datetime.datetime.strptime(
            os.path.basename(h["folder"])[:16], "%Y-%m-%d %H.%M")).total_seconds()
        check(h["mins"] <= round(rec_sec / 60) + 1, "длина встречи посчитана не до вопроса")
        wait(lambda: app.history[-1]["status"] == "расшифровка готова", 20, "обработки")
    finally:
        n.CAL_ASK_AFTER, n.CAL_WAIT = saved
        meeting_end.clear()


@case(21, "Mac: приложение не отпустило микрофон после звонка — стоп по тишине, хвост отрезан, заново не пишет")
def t_quiet_stop(app):
    wait(lambda: not app.processing and not app.jobs.qsize(), 30, "конца обработки прошлых встреч")
    saved = n.QUIET_STOP_ON, n.QUIET_STOP, n.QUIET_TAIL
    n.QUIET_STOP_ON, n.QUIET_STOP, n.QUIET_TAIL = True, 3, 1
    try:
        before = len(app.history)
        call("skype", "Skype", time.time())
        wait(lambda: app.state == "recording", 5, "автостарта")
        rec = app.rec
        time.sleep(1)
        check(app.state == "recording", "остановил по тишине до первой речи — так обрезало бы ожидание собеседников")
        time.sleep(n.MIN_LEN + 1)
        rec.spoke, rec.last_speech = True, time.time()  # разговор был; дальше тишина, а микрофон держат
        spoke_at = rec.last_speech
        wait(lambda: app.state == "idle", n.QUIET_STOP + 5, "остановки по тишине при занятом микрофоне")
        check("skype" in mic, "тест сломан: микрофон должен оставаться занятым")
        wait(lambda: len(app.history) == before + 1, 3, "встречи в списке")
        h = app.history[-1]
        rec_sec = spoke_at + n.QUIET_TAIL - rec.t0
        check(h["mins"] <= round(rec_sec / 60) + 1, "длина посчитана не до последней речи")
        time.sleep(1.5)
        check(app.state == "idle", "после остановки по тишине снова начал писать тот же звонок")
        wait(lambda: app.history[-1]["status"] == "расшифровка готова", 20, "обработки")
    finally:
        hang_up("skype")
        n.QUIET_STOP_ON, n.QUIET_STOP, n.QUIET_TAIL = saved


@case(15, "флажок автозапуска")
def t_startup(app):
    ui(app, lambda: (app.startup_var.set(True), app.toggle_startup()))
    check(os.path.exists(n.STARTUP_LNK), "ярлык автозапуска не создан")
    ui(app, lambda: (app.startup_var.set(False), app.toggle_startup()))
    check(not os.path.exists(n.STARTUP_LNK), "ярлык автозапуска не удалён")


@case(9, "«Выход» во время записи")
def t_quit_recording(app):
    before = len(app.history)
    ui(app, app.main_action)
    wait(lambda: app.state == "recording", 3, "старта")
    time.sleep(2.5)
    t = time.time()
    ui(app, app.quit)
    wait(lambda: app.closed, 5, "закрытия")
    check(time.time() - t < 3, "выход занял больше 3 с")
    check(len(app.history) == before + 1, "встреча при выходе не сохранилась")


def recovery_case():
    """10: после «сбоя» — папка с дорожками без записи в истории, прерванная расшифровка (звук уже сжат)
    и запись, у которой звука нет совсем."""
    t0 = time.time()
    title = "брошенная запись и прерванная расшифровка подбираются при запуске"
    try:
        folder = os.path.join(n.MEETINGS_DIR, "2026-01-05 10.00")
        os.makedirs(folder, exist_ok=True)
        for f in ("me.wav", "them.wav"):
            with wave.open(os.path.join(folder, f), "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(n.RATE)
                w.writeframes(bytes(2 * n.RATE * 3))
        squeezed = os.path.join(n.MEETINGS_DIR, "2026-01-05 11.00")
        os.makedirs(squeezed, exist_ok=True)
        for f in ("me.wav", "them.wav"):
            with wave.open(os.path.join(squeezed, f), "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(n.RATE)
                w.writeframes(bytes(2 * n.RATE * 3))
        n.pack_audio(squeezed)
        empty = os.path.join(n.MEETINGS_DIR, "2026-01-05 09.00")
        os.makedirs(empty, exist_ok=True)
        hist = n.load_json(n.HISTORY, [])
        hist.append({"when": "05.01 09:00 · Teams", "mins": 5, "status": "расшифровка 40%…", "folder": empty})
        hist.append({"when": "05.01 11:00 · Teams", "mins": 5, "status": "различаю голоса…", "folder": squeezed})
        n.save_json(n.HISTORY, hist)
        app = start_app()
        find = lambda p: next(h for h in app.history if h["when"].startswith(p))  # noqa: E731
        wait(lambda: any(h["when"].startswith("05.01 10:00") for h in app.history), 3, "брошенной записи в списке")
        wait(lambda: find("05.01 10:00")["status"] == "расшифровка готова", 20, "обработки брошенной записи")
        wait(lambda: find("05.01 11:00")["status"] == "расшифровка готова", 20, "расшифровки прерванной записи")
        check(find("05.01 09:00")["status"].startswith("прервано"), "запись без звука не помечена «прервано»")
        rows = ui(app, lambda: list(app.tree.get_children()))
        check(rows == [str(i) for i in reversed(range(len(app.history)))],
              f"после перезапуска свежие встречи не сверху: {rows}")
        stop_app(app)
        results.append((10, title, True, "", time.time() - t0))
    except Exception as e:
        results.append((10, title, False, f"{e}", time.time() - t0))


# ---------------- запуск ----------------

def start_app():
    holder = {}
    ready = threading.Event()

    def main():
        app = n.App(hidden=True)
        app.icon = FakeIcon()
        app.closed = False
        orig_quit = app.quit

        def quit_():
            orig_quit()
            app.closed = True
        app.quit = quit_
        holder["app"] = app
        app.recover()
        app.build()
        for target in (app.watch, app.worker, app.listen):
            threading.Thread(target=target, daemon=True).start()
        ready.set()
        app.root.mainloop()
        app.closed = True

    threading.Thread(target=main, daemon=True).start()
    ready.wait(15)
    return holder["app"]


def stop_app(app):
    if not app.closed:
        app.root.after(0, app.quit)
        wait(lambda: app.closed, 5, "закрытия")
    n.PORT += 1  # старый сокет ещё держит порт


def run_all():
    cases = [t_auto_start, t_auto_stop, t_voice_note, t_cancel_recording, t_short, t_manual, t_switch,
             t_switch_sync, t_switch_at_stop, t_hop, t_auto_off, t_meters, t_second_instance, t_processing, t_title, t_calendar_stop, t_quiet_stop, t_import, t_startup,
             t_quit_recording]
    app = start_app()
    for c in cases:
        print(f"→ {c.num}. {c.title}", flush=True)
        t0 = time.time()
        try:
            c(app)
            results.append((c.num, c.title, True, "", time.time() - t0))
        except Exception as e:
            results.append((c.num, c.title, False, f"{e}\n{traceback.format_exc(limit=2)}", time.time() - t0))
            mic.clear()
            if app.state != "idle" and not app.closed:
                try:
                    app.cancelled = True
                    app.finish("сброс после сбоя теста")
                except Exception:
                    pass
        if app.closed:
            break
    # фоновая обработка старого окна не должна писать историю, когда сценарий 10 подкладывает свою
    wait(lambda: app.closed or (not app.processing and not app.jobs.qsize()), 60, "конца обработки перед сценарием 10")
    stop_app(app)
    recovery_case()


if __name__ == "__main__":
    try:
        run_all()
    finally:
        ok = sum(1 for r in results if r[2])
        for num, title, passed, err, sec in sorted(results):
            print(f"{'OK  ' if passed else 'FAIL'} {num:>2}. {title} ({sec:.1f} с)")
            if err:
                print("       " + err.strip().replace("\n", "\n       "))
        print(f"\nпрошло {ok} из {len(results)}; журнал теста: {n.LOG}", flush=True)
        shutil.rmtree(TMP, ignore_errors=True)
        os._exit(0 if ok == len(results) else 1)
