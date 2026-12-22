# -*- coding: utf-8 -*-
"""Экран «Питание CPU» (Gammadrilon v3).

Связь с системой — через процесс-компаньон gd_power_service.py (named pipe):
окно поднимает его при первом обращении, при закрытии окна просит откат
и останавливает компаньон (авто-откат при выходе — по ТЗ).
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from collections import deque
from ctypes import wintypes as wt
from multiprocessing.connection import Client, Listener

import gd_helper
import gd_proc

import gd_bg
import gd_devices

# фикс PyQt5 для не-ASCII пути к окружению (см. комментарий в main.py)
try:
    import sysconfig as _sysconfig

    _site = _sysconfig.get_paths().get("purelib", "")
    _qt_plugins = os.path.join(_site, "PyQt5", "Qt5", "plugins")
    if _site and not _site.isascii() and os.path.isdir(_qt_plugins):
        os.environ.setdefault("QT_PLUGIN_PATH", _qt_plugins)
except Exception:
    pass

from PyQt5.QtCore import Qt, QTimer, QPoint  # noqa: E402
from PyQt5.QtGui import QColor, QPainter, QPainterPath, QPen  # noqa: E402
from PyQt5.QtWidgets import (  # noqa: E402
    QButtonGroup,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
    QWhatsThis,
)

import gd_theme as th
import gd_history  # noqa: E402
import gd_i18n as i18n  # noqa: E402
from gd_history_ui import HistoryChart  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
PIPE_NAME = r"\\.\pipe\GammadrilonPower"

# Язык профиля становится известен после импорта, при создании окна.
BOOST_LABELS = ("Выключен", "Включён", "Агрессивный", "Эффективный", "Эффективный агрессивный")
COOL_LABELS = ("Пассивное", "Активное")
PROFILE_NAMES = {"eco": "ЭКО", "normal": "НОРМАЛ", "boost": "БУСТ", "custom": "СВОЙ"}

_TURBO_TIP = (
    i18n.t("99% — способ отключить Turbo Boost: частота держится ниже последнего P-state. На Intel работает предсказуемо, на AMD — частично (зависит от CPPC/PBO и BIOS). Температура при этом не гарантирована — смотрите сенсоры ниже.")
)


# --------------------------------------------------------------------------
# проверка владельца сервера named pipe
# --------------------------------------------------------------------------
#
# Канал питания носит фиксированное имя, поэтому процесс, занявший его раньше
# компаньона, мог бы представиться сервером. Перед первым запросом клиент
# проверяет через Windows API, что сервер — процесс нашего приложения из того
# же сеанса Windows и от того же пользователя. При любой ошибке проверки
# подключение отклоняется: лучше остаться без компаньона, чем доверять чужому.

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_QUERY_INFORMATION = 0x0400
TOKEN_QUERY = 0x0008
_TOKEN_USER_CLASS = 1
_IMAGE_BUFFER_CHARS = 32768


class _ServerCheckError(Exception):
    """Проверка сервера канала не прошла; текст исключения — для пользователя."""


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wt.DWORD)]


class _TOKEN_USER(ctypes.Structure):
    _fields_ = [("User", _SID_AND_ATTRIBUTES)]


def _bind_winapi(lib, name, argtypes, restype):
    """Привязать прототип функции, если она есть в этой версии Windows."""
    fn = getattr(lib, name, None) if lib is not None else None
    if fn is not None:
        fn.argtypes = argtypes
        fn.restype = restype


if os.name == "nt":
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
else:  # pragma: no cover — приложение только для Windows
    _kernel32 = None
    _advapi32 = None

_bind_winapi(_kernel32, "GetNamedPipeServerProcessId",
             [wt.HANDLE, ctypes.POINTER(wt.DWORD)], wt.BOOL)
_bind_winapi(_kernel32, "ProcessIdToSessionId",
             [wt.DWORD, ctypes.POINTER(wt.DWORD)], wt.BOOL)
_bind_winapi(_kernel32, "OpenProcess",
             [wt.DWORD, wt.BOOL, wt.DWORD], wt.HANDLE)
_bind_winapi(_kernel32, "CloseHandle", [wt.HANDLE], wt.BOOL)
_bind_winapi(_kernel32, "QueryFullProcessImageNameW",
             [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)], wt.BOOL)
_bind_winapi(_advapi32, "OpenProcessToken",
             [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)], wt.BOOL)
_bind_winapi(_advapi32, "GetTokenInformation",
             [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD,
              ctypes.POINTER(wt.DWORD)], wt.BOOL)


def _winapi(lib, name: str):
    fn = getattr(lib, name, None) if lib is not None else None
    if fn is None:
        raise _ServerCheckError(i18n.t(
            "система не поддерживает проверку владельца канала питания ({v0})", v0=name))
    return fn


def _close_handle(handle) -> None:
    close = getattr(_kernel32, "CloseHandle", None) if _kernel32 is not None else None
    if close is not None and handle:
        close(handle)


def _pipe_handle(conn) -> int:
    try:
        handle = int(conn.fileno())
    except (AttributeError, TypeError, ValueError, OSError) as exc:
        raise _ServerCheckError(i18n.t("не удалось получить дескриптор канала питания")) from exc
    if handle <= 0:
        raise _ServerCheckError(i18n.t("не удалось получить дескриптор канала питания"))
    return handle


def _pipe_server_pid(handle: int) -> int:
    api = _winapi(_kernel32, "GetNamedPipeServerProcessId")
    pid = wt.DWORD(0)
    if not api(handle, ctypes.byref(pid)):
        raise _ServerCheckError(i18n.t(
            "не удалось определить процесс сервера канала питания (код {v0})",
            v0=ctypes.get_last_error()))
    if not pid.value:
        raise _ServerCheckError(i18n.t("сервер канала питания не назвал свой процесс"))
    return int(pid.value)


def _process_session(pid: int) -> int:
    api = _winapi(_kernel32, "ProcessIdToSessionId")
    session = wt.DWORD(0)
    if not api(int(pid), ctypes.byref(session)):
        raise _ServerCheckError(i18n.t(
            "не удалось определить сеанс Windows процесса (код {v0})",
            v0=ctypes.get_last_error()))
    return int(session.value)


def _open_process(pid: int):
    api = _winapi(_kernel32, "OpenProcess")
    for access in (PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_QUERY_INFORMATION):
        handle = api(access, False, int(pid))
        if handle:
            return handle
    raise _ServerCheckError(i18n.t(
        "нет доступа к процессу сервера канала питания (код {v0})",
        v0=ctypes.get_last_error()))


def _token_sid(token) -> bytes:
    api = _winapi(_advapi32, "GetTokenInformation")
    size = wt.DWORD(0)
    api(token, _TOKEN_USER_CLASS, None, 0, ctypes.byref(size))
    if not size.value:
        raise _ServerCheckError(i18n.t(
            "не удалось прочитать владельца токена (код {v0})",
            v0=ctypes.get_last_error()))
    buf = ctypes.create_string_buffer(size.value)
    if not api(token, _TOKEN_USER_CLASS, buf, size, ctypes.byref(size)):
        raise _ServerCheckError(i18n.t(
            "не удалось прочитать владельца токена (код {v0})",
            v0=ctypes.get_last_error()))
    user = _TOKEN_USER.from_buffer(buf)
    if not user.User.Sid:
        raise _ServerCheckError(i18n.t("в токене процесса нет идентификатора пользователя"))
    header = ctypes.string_at(user.User.Sid, 2)
    length = 8 + 4 * header[1]
    sid = ctypes.string_at(user.User.Sid, length)
    if not sid:
        raise _ServerCheckError(i18n.t("не удалось разобрать идентификатор пользователя"))
    return sid


def _process_user_sid(pid: int) -> bytes:
    process = _open_process(pid)
    try:
        open_token = _winapi(_advapi32, "OpenProcessToken")
        token = wt.HANDLE()
        if not open_token(process, TOKEN_QUERY, ctypes.byref(token)):
            raise _ServerCheckError(i18n.t(
                "не удалось открыть токен сервера канала питания (код {v0})",
                v0=ctypes.get_last_error()))
        try:
            return _token_sid(token)
        finally:
            _close_handle(token)
    finally:
        _close_handle(process)


def _process_image(pid: int) -> str:
    api = _winapi(_kernel32, "QueryFullProcessImageNameW")
    process = _open_process(pid)
    try:
        size = wt.DWORD(_IMAGE_BUFFER_CHARS)
        buf = ctypes.create_unicode_buffer(size.value)
        if not api(process, 0, buf, ctypes.byref(size)):
            raise _ServerCheckError(i18n.t(
                "не удалось определить исполняемый файл сервера канала (код {v0})",
                v0=ctypes.get_last_error()))
        if not buf.value:
            raise _ServerCheckError(i18n.t("сервер канала не сообщил свой исполняемый файл"))
        return buf.value
    finally:
        _close_handle(process)


def _expected_server_images() -> set[str]:
    """Образы, которыми может быть процесс-компаньон питания.

    В собранном приложении компаньон — тот же exe. В dev-режиме это Python
    рядом с приложением: ``sys.executable`` может указывать на launcher
    виртуального окружения, а фактический образ процесса — базовый python.exe
    или pythonw.exe из того же каталога.
    """
    if getattr(sys, "frozen", False):
        candidates = {sys.executable}
    else:
        candidates = {sys.executable, gd_proc.python_exe()}
        base = getattr(sys, "_base_executable", "") or ""
        if base:
            candidates.add(base)
            folder = os.path.dirname(base)
            candidates.add(os.path.join(folder, "python.exe"))
            candidates.add(os.path.join(folder, "pythonw.exe"))
    return {os.path.normcase(os.path.abspath(path)) for path in candidates if path}


def _check_pipe_server(conn) -> None:
    handle = _pipe_handle(conn)
    server_pid = _pipe_server_pid(handle)
    own_pid = os.getpid()
    if server_pid == own_pid:
        raise _ServerCheckError(i18n.t(
            "канал питания обслуживает этот же процесс — это не компаньон"))
    if _process_session(server_pid) != _process_session(own_pid):
        raise _ServerCheckError(i18n.t(
            "сервер канала питания работает в другой сессии Windows"))
    if _process_user_sid(server_pid) != _process_user_sid(own_pid):
        raise _ServerCheckError(i18n.t(
            "сервер канала питания запущен от другого пользователя"))
    image = os.path.normcase(os.path.abspath(_process_image(server_pid)))
    if image not in _expected_server_images():
        raise _ServerCheckError(i18n.t(
            "канал питания занят посторонним процессом — подключение отклонено"))


def verify_pipe_server(conn) -> str | None:
    """Проверить, что сервер канала — наш компаньон из той же сессии.

    Возвращает ``None`` для своего сервера или текст причины отказа. Любая
    ошибка Windows API считается отказом: подключение к непроверенному каналу
    опаснее, чем отсутствие компаньона.
    """
    try:
        _check_pipe_server(conn)
    except _ServerCheckError as exc:
        return str(exc)
    except Exception:  # noqa: BLE001 — проверка не должна ронять окно
        return i18n.t("не удалось проверить владельца сервера канала питания")
    return None


# --------------------------------------------------------------------------
# клиент компаньона
# --------------------------------------------------------------------------


class PowerClient:
    def __init__(self, pipe: str = PIPE_NAME):
        self.pipe = pipe
        self._conn = None
        self._proc = None
        self._closing = threading.Event()
        self._was_connected = False
        # причина последнего отказа проверки сервера канала (для сообщения в UI)
        self._pipe_error: str | None = None
        # Один запрос — один ответ, и всё это на одном соединении. Из окна
        # запросы идут из разных фоновых потоков (применение профиля и опрос
        # статуса каждые 5 с), и без замка ответы доставались не тем, кто
        # спрашивал: опрос статуса получал ответ на ``apply``, где ``values`` —
        # просто числа, и вкладка падала на ``.get()``
        # (воспроизведение — _tmp_power_race.py).
        self._lock = threading.RLock()

    def ensure(self) -> bool:
        with self._lock:
            return not self._closing.is_set() and self._ensure_locked()

    def _connect_locked(self) -> bool:
        if self._conn is None:
            self._pipe_error = None
            try:
                conn = Client(address=self.pipe)
            except OSError:
                return False
            # Сначала убеждаемся, что на том конце — наш компаньон, и только
            # потом отдаём ему команды: имя канала фиксированное и его мог
            # занять посторонний процесс.
            problem = verify_pipe_server(conn)
            if problem is not None:
                self._pipe_error = problem
                try:
                    conn.close()
                except OSError:
                    pass
                return False
            self._conn = conn
            self._was_connected = True
            if self._proc is not None and self._proc.poll() is not None:
                self._proc = None
        return True

    def _ensure_locked(self) -> bool:
        """Подключиться к живому компаньону или поднять его (замок уже взят).

        Отдельным методом — чтобы ``call()`` держал замок непрерывно от
        соединения до ответа, а не отпускал его между шагами.
        """
        if self._connect_locked():
            return True
        svc = os.path.join(HERE, "gd_power_service.py")
        if getattr(sys, "frozen", False):
            # в собранном exe сервис — тот же исполняемый файл с флагом режима
            cmd = [sys.executable, "--power-service", "--ui-pid", str(os.getpid()), "--pipe", self.pipe]
            cwd = None
        else:
            # pythonw: консольный python.exe дал бы мелькающее окно
            cmd = [gd_proc.python_exe(), svc, "--ui-pid", str(os.getpid()), "--pipe", self.pipe]
            cwd = HERE
        try:
            self._proc = gd_proc.popen(cmd, cwd=cwd)
        except OSError:
            return False
        for _ in range(40):
            time.sleep(0.2)
            if self._connect_locked():
                return True
            if self._proc.poll() is not None:
                return False
        return False

    def call_existing(self, obj: dict, timeout: float = 10.0) -> dict:
        """Спросить уже работающего компаньона — процесс не поднимая.

        Для пассивного чтения состояния: фоновый опрос не должен рождать
        процесс до первого действия пользователя (см. :func:`read_status`).
        Нет живой сессии — честный отказ, без запуска и без UAC.
        """
        with self._lock:
            if self._closing.is_set():
                return {"ok": False, "error": i18n.t("компаньон завершает работу")}
            if not self._connect_locked():
                return {"ok": False, "error": self._pipe_error or i18n.t("компаньон не запущен")}
            return self._request_locked(obj, timeout)

    def call(self, obj: dict, timeout: float = 10.0) -> dict:
        with self._lock:
            if self._closing.is_set():
                return {"ok": False, "error": i18n.t("компаньон завершает работу")}
            if not self._ensure_locked():
                return {"ok": False, "error": self._pipe_error or i18n.t("компаньон не запустился")}
            return self._request_locked(obj, timeout)

    def _request_locked(self, obj: dict, timeout: float | None) -> dict:
        """Отправка и приём ответа в одном соединении (замок уже взят).

        Замок обязателен на всю пару «вопрос — ответ»: два потока, ждущих
        ответа из одного пайпа, разбирают их в произвольном порядке.
        """
        conn = self._conn
        try:
            gd_helper.send_message(conn, obj)
            if conn.poll(timeout):
                return gd_helper.recv_message(conn)
            error = i18n.t("таймаут ответа компаньона")
        except (OSError, EOFError, ValueError):
            # ValueError — пришло не наше сообщение (чужой процесс на канале)
            error = i18n.t("связь с компаньоном потеряна")
        self._disconnect_locked()
        return {"ok": False, "error": error}

    def _disconnect_locked(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            conn.close()

    def alive(self) -> bool:
        """Живой ли компаньон — без запуска и без обращений к пайпу.

        Учитываем открытое соединение и собственный процесс, который может
        оставаться жив после таймаута запроса. Проверка нужна футу сайдбара.
        """
        proc = self._proc
        return proc.poll() is None if proc is not None else self._conn is not None

    def recover_leftover(self) -> dict | None:
        with self._lock:
            if self._closing.is_set():
                return {"ok": False, "note": i18n.t("компаньон завершает работу")}
            if self._connect_locked() or self.alive():
                return None
            return self._recover_without_service_locked()

    def _recover_without_service_locked(self) -> dict | None:
        import gd_power

        # The service and this fallback must claim the same pipe before writing.
        try:
            guard = Listener(address=self.pipe, family="AF_PIPE")
        except OSError:
            return None
        with guard:
            return gd_power.restore_report()

    def clean_clones(self) -> dict:
        import gd_power

        with self._lock:
            if self._closing.is_set():
                return {"ok": False, "error": i18n.t("компаньон завершает работу")}
            if self._connect_locked():
                return self._request_locked({"cmd": "clean_clones"}, 10.0)
            if self.alive():
                return {"ok": False, "error": i18n.t("связь с компаньоном потеряна")}
            try:
                guard = Listener(address=self.pipe, family="AF_PIPE")
            except OSError:
                if self._connect_locked():
                    return self._request_locked({"cmd": "clean_clones"}, 10.0)
                return {"ok": False, "error": self._pipe_error or i18n.t("связь с компаньоном потеряна")}
            with guard:
                return {"ok": True, "data": gd_power.cleanup_clones()}

    def shutdown(self, restore: bool = True) -> dict:
        self._closing.set()
        with self._lock:
            if self._conn is None:
                if not self._was_connected and not self.alive():
                    return {"ok": True}
                if not self._connect_locked():
                    if not self.alive() and restore:
                        report = self._recover_without_service_locked()
                        if report is not None:
                            return {"ok": report["ok"], "data": report, "error": report["note"]}
                    return {"ok": False, "error": self._pipe_error or i18n.t("связь с компаньоном потеряна")}
            try:
                return self._request_locked({"cmd": "shutdown", "restore": restore}, timeout=None)
            finally:
                self._disconnect_locked()

    def shutdown_async(self, restore: bool = True) -> None:
        """Попросить компаньон завершиться с откатом, не дожидаясь ответа.

        Если компаньона нет (профиль не применяли) — откатывать нечего, молча
        выходим. Если есть: ждать ответа нельзя, а откат подстрахует watchdog
        компаньона по смерти UI-процесса.
        """
        self._closing.set()
        threading.Thread(target=self.shutdown, args=(restore,), daemon=True).start()


def read_status(client: PowerClient) -> dict:
    """Состояние питания: у живого компаньона или локально (без запуска).

    Порядок честный и дешёвый: сначала спрашиваем компаньона, если он уже
    работает (``call_existing`` — без спавна), иначе читаем powercfg сами
    (:func:`gd_power.state_snapshot`). Смысл: компаньон нужен только для записи
    и отката при краше UI, а вкладка CPU открыта с самого старта — раньше её
    опрос статуса поднимал процесс до первого действия пользователя.
    """
    resp = client.call_existing({"cmd": "status"})
    if resp.get("ok"):
        return resp
    try:
        import gd_power

        return {"ok": True, "data": gd_power.state_snapshot()}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}


def values_dict(raw) -> dict:
    """Значения настроек схемы из ответа компаньона: ``{имя: {'ac':…, 'dc':…}}``.

    Форма ответа зависит от команды: ``status`` отдаёт значения по каждому
    питанию (AC/DC), а ``apply`` — плоские числа профиля. Вкладка работает
    только с первой формой, и если в неё попадёт вторая (например, ответ
    достался не тому запросу), падать на ``.get()`` она не должна —
    непонятные блоки просто не обновляют контролы.
    """
    if not isinstance(raw, dict):
        return {}
    return {name: block for name, block in raw.items() if isinstance(block, dict)}


# --------------------------------------------------------------------------
# виджеты
# --------------------------------------------------------------------------


class Sparkline(QWidget):
    """Мини-график значений (частота CPU)."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(46)
        self._vals: deque = deque(maxlen=90)

    def push(self, v):
        self._vals.append(v)
        self.update()

    def paintEvent(self, _):
        if len(self._vals) < 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        vals = list(self._vals)
        vmin = min(vals) * 0.95
        vmax = max(vals) * 1.05
        rng = max(vmax - vmin, 1.0)
        path = QPainterPath()
        for i, v in enumerate(vals):
            x = 1 + i / (len(vals) - 1) * (w - 2)
            y = h - 3 - (v - vmin) / rng * (h - 6)
            path.moveTo(x, y) if i == 0 else path.lineTo(x, y)
        p.setPen(QPen(QColor(th.ACCENT), 1.6))
        p.drawPath(path)


def make_card(title: str, tip: str = ""):
    frame = QFrame()
    frame.setObjectName("Card")
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(*th.CARD_MARGINS)
    lay.setSpacing(th.CARD_SPACING)
    if title:
        row = QHBoxLayout()
        row.setSpacing(th.SPACE_XS)
        lbl = QLabel(title)
        lbl.setObjectName("CardLabel")
        lbl.setWordWrap(True)
        row.addWidget(lbl, 1)
        if tip:
            info = QPushButton("i")
            info.setObjectName("CardInfo")
            info.setAccessibleName(i18n.t("Пояснение: {v0}", v0=title))
            info.setToolTip(tip)
            info.setCursor(Qt.WhatsThisCursor)
            info.clicked.connect(lambda: QWhatsThis.showText(
                info.mapToGlobal(QPoint(0, info.height())), tip, info))
            row.addWidget(info)
        lay.addLayout(row)
    return frame, lay


# --------------------------------------------------------------------------
# окно
# --------------------------------------------------------------------------


def _submit_change(page, payload, update, on_done, background):
    page._apply_busy = True
    page._set_busy(True)
    page._mutation_worker = gd_bg.submit(
        lambda: gd_devices.perform("cpu", page.client, payload, background=background),
        lambda resp: gd_devices.finish(resp, update, on_done), parent=page)
    if page._mutation_worker is None:
        page._apply_busy = False
        page._set_busy(False)
        return False
    return True


class PowerWindow(QWidget):
    def __init__(self, standalone: bool = True):
        super().__init__()
        self.setObjectName("PanelRoot")
        self._standalone = standalone
        if standalone:
            self.setWindowTitle(i18n.t("Gammadrilon — Питание CPU"))
            self.resize(470, 680)
        self.client = PowerClient()
        self._profile = None
        self._orig_values = None
        self._custom_mode = False
        self._last_mhz = None
        self._freq_before = None

        self._started = False
        self._apply_busy = False       # идёт apply/restore (фон) — блокирует кнопки
        self._mutation_worker = None
        self._resetting = False
        # Компаньон пропал в работе (его смерть = профиль без сторожа отката):
        self._service_seen_alive = False    # был ли он жив в этой сессии
        self._service_gone_reported = False  # о смерти уже сказано — не повторяемся
        self._shutting_down = False          # выход приложения сам решает судьбу профиля
        self._leftover_checked = False  # смотрели ли профиль от прошлой сессии
        self._leftover_busy = False
        self._clones_checked = False    # искали ли свои копии схем в системе
        self._clones_busy = False
        self._clones_notified = False   # о найденных копиях сказано один раз
        self._state_note_shown = False  # о непригодном state сказано один раз
        self._active_is_clone = False   # активна наша копия схемы без живого профиля?
        self._tracked_clone_active = False
        self._clones: list = []
        self._build()

        self._sensor_timer = QTimer(self)
        self._sensor_timer.timeout.connect(self._tick)
        # статус — фоновой опрос чтением powercfg (read_status): компаньона он НЕ
        # поднимает, поэтому GUI ничего не ждёт; повторный запрос не стартует,
        # пока идёт предыдущий
        self._status_periodic = gd_bg.periodic(
            self, 5000, lambda: read_status(self.client), self._refresh_done
        )

        if standalone:
            self.activate()

    def activate(self):
        """Вкладка стала активной (или окно открылось): компаньон + сенсоры."""
        if not self._started:
            self._started = True
            self.status_name.setText(i18n.t("Читаю состояние питания…"))
            self._status_periodic.trigger()
        self._sensor_timer.start(1000)
        self._status_periodic.start()

    def deactivate(self):
        """Вкладка неактивна — сенсоры не тикают зря."""
        self._sensor_timer.stop()
        self._status_periodic.stop()

    def _set_busy(self, busy: bool) -> None:
        """Заблокировать управление, пока идёт операция (запуск компаньона + запись)."""
        busy = busy or getattr(self, "_resetting", False)
        for btn in self.profile_btns.values():
            btn.setEnabled(not busy)
        self.btn_apply_custom.setEnabled(not busy)
        self.btn_restore.setEnabled(not busy)
        self.btn_clean_clones.setEnabled(not busy)

    def _mutation_busy(self) -> bool:
        return (self._shutting_down or getattr(self, "_resetting", False) or getattr(self, "_change_locked", False)
                or self._apply_busy or self._leftover_busy or self._clones_busy)

    def set_resetting(self, resetting: bool) -> None:
        self._resetting = resetting
        self._set_busy(self._mutation_busy())

    # -- построение --------------------------------------------------------
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(*th.PAGE_MARGINS)
        root.setSpacing(th.PAGE_SPACING)

        head = QHBoxLayout()
        self._title = QLabel(i18n.t("Питание CPU"))
        self._title.setObjectName("Title")
        # во вкладке заголовок дублировал бы название таба — прячем
        self._title.setVisible(self._standalone)
        head.addWidget(self._title)
        head.addStretch(1)
        self.status_dot = QLabel("●")
        self.status_dot.setObjectName("Hint")
        self.status_name = QLabel("—")
        self.status_name.setObjectName("Hint")
        head.addWidget(self.status_dot)
        head.addWidget(self.status_name)
        root.addLayout(head)

        # --- профиль ---
        card, lay = make_card(
            i18n.t("ПРОФИЛЬ"),
            i18n.t("Профиль применяется к клону схемы: исходная не меняется, откат в один клик. Значения пишутся и в AC, и в DC."),
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        self.profile_group = QButtonGroup(self)
        self.profile_btns = {}
        for pid, label in (("eco", i18n.t("ЭКО 50%")), ("normal", i18n.t("НОРМА 99%")),
                           ("boost", i18n.t("БУСТ 100%")), ("custom", i18n.t("СВОЙ"))):
            b = QPushButton(label)
            b.setObjectName("Segment")
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, p=pid: self._on_profile_click(p))
            self.profile_group.addButton(b)
            self.profile_btns[pid] = b
            row.addWidget(b)
        lay.addLayout(row)

        self.profile_desc = QLabel(i18n.t("Профиль не применён — активна исходная схема."))
        self.profile_desc.setObjectName("Hint")
        self.profile_desc.setWordWrap(True)
        lay.addWidget(self.profile_desc)
        root.addWidget(card)

        # --- сейчас ---
        card2, lay2 = make_card(
            i18n.t("СЕЙЧАС"),
            i18n.t("Частота — оценка: номинал × % производительности (счётчик PDH). Температура недоступна: система не отдаёт датчик."),
        )
        metrics = QHBoxLayout()
        metrics.setSpacing(th.SPACE_L)
        self.lbl_freq = QLabel("—")
        self.lbl_load = QLabel("—")
        self.lbl_perf = QLabel("—")
        self.lbl_temp = QLabel(i18n.t("н/д"))
        for lbl, cap in ((self.lbl_freq, i18n.t("частота")), (self.lbl_load, i18n.t("загрузка")),
                         (self.lbl_perf, i18n.t("производит.")), (self.lbl_temp, i18n.t("температура"))):
            col = QVBoxLayout()
            col.setSpacing(th.SPACE_XS)
            lbl.setObjectName("SensorValue")
            c = QLabel(cap)
            c.setObjectName("Hint")
            col.addWidget(lbl)
            col.addWidget(c)
            metrics.addLayout(col, 1)
        lay2.addLayout(metrics)
        self.spark = Sparkline()
        lay2.addWidget(self.spark)
        root.addWidget(card2)

        # --- история за 5 минут: графики нагрузки и температуры ---
        card_hist, lay_hist = make_card(
            i18n.t("ИСТОРИЯ CPU — 5 МИНУТ"),
            i18n.t("Графики строятся по фоновым замерам за последние 5 минут: загрузка процессора и его температура. Нет датчика — линии нет, это не нулевая температура."),
        )
        self.lbl_hist_load = QLabel("—")
        self.lbl_hist_load.setObjectName("Value")
        self.chart_cpu_load = HistoryChart(gd_history.CPU_LOAD, 100.0)
        row_hist_load = QHBoxLayout()
        row_hist_load.addWidget(QLabel(i18n.t("Загрузка CPU")))
        row_hist_load.addStretch(1)
        row_hist_load.addWidget(self.lbl_hist_load)
        lay_hist.addLayout(row_hist_load)
        lay_hist.addWidget(self.chart_cpu_load)
        self.lbl_hist_temp = QLabel(i18n.t("н/д"))
        self.lbl_hist_temp.setObjectName("Value")
        self.chart_cpu_temp = HistoryChart(gd_history.CPU_TEMP, 110.0)
        row_hist_temp = QHBoxLayout()
        row_hist_temp.addWidget(QLabel(i18n.t("Температура CPU")))
        row_hist_temp.addStretch(1)
        row_hist_temp.addWidget(self.lbl_hist_temp)
        lay_hist.addLayout(row_hist_temp)
        lay_hist.addWidget(self.chart_cpu_temp)
        root.addWidget(card_hist)

        # --- точная настройка ---
        card3, lay3 = make_card(
            i18n.t("ТОЧНАЯ НАСТРОЙКА"),
            i18n.t("Точные значения профиля. «СВОЙ» — применить произвольную комбинацию."),
        )
        grid = QGridLayout()
        grid.setHorizontalSpacing(th.SPACE_M)
        grid.setVerticalSpacing(th.SPACE_S)

        grid.addWidget(self._hint(i18n.t("Макс. состояние"), _TURBO_TIP), 0, 0)
        self.sl_max = QSlider(Qt.Horizontal)
        self.sl_max.setAccessibleName(i18n.t("Макс. состояние"))
        self.sl_max.setRange(5, 100)
        self.sl_max.setToolTip(_TURBO_TIP)
        self.lbl_max = QLabel("100%")
        self.lbl_max.setObjectName("Value")
        self.lbl_max.setToolTip(_TURBO_TIP)
        grid.addWidget(self.sl_max, 0, 1)
        grid.addWidget(self.lbl_max, 0, 2)
        self.sl_max.valueChanged.connect(lambda v: self.lbl_max.setText(f"{v}%"))

        grid.addWidget(self._hint("EPP", i18n.t("Приоритет энергосбережения: 0 — максимальная производительность, 100 — максимальная экономия.")), 1, 0)
        self.sl_epp = QSlider(Qt.Horizontal)
        self.sl_epp.setAccessibleName("EPP")
        self.sl_epp.setRange(0, 100)
        self.lbl_epp = QLabel("0")
        self.lbl_epp.setObjectName("Value")
        grid.addWidget(self.sl_epp, 1, 1)
        grid.addWidget(self.lbl_epp, 1, 2)
        self.sl_epp.valueChanged.connect(lambda v: self.lbl_epp.setText(str(v)))

        lay3.addLayout(grid)
        root.addWidget(card3)

        # --- дополнительно ---
        card4, lay4 = make_card(
            i18n.t("ДОПОЛНИТЕЛЬНО"),
            i18n.t("Режим усиления, охлаждение и применение своей комбинации."),
        )
        grid4 = QGridLayout()
        grid4.setHorizontalSpacing(th.SPACE_M)
        grid4.setVerticalSpacing(th.SPACE_S)

        grid4.addWidget(self._hint(i18n.t("Режим усиления")), 0, 0)
        self.cb_boost = QComboBox()
        # скринридер читает только значение («Агрессивный») — без имени не ясно,
        # что именно выбрано; имя даёт контекст
        self.cb_boost.setAccessibleName(i18n.t("Режим усиления"))
        self.cb_boost.addItems([i18n.t(name) for name in BOOST_LABELS])
        grid4.addWidget(self.cb_boost, 0, 1, 1, 2)

        grid4.addWidget(self._hint(i18n.t("Охлаждение")), 1, 0)
        self.cb_cool = QComboBox()
        self.cb_cool.setAccessibleName(i18n.t("Охлаждение"))
        self.cb_cool.addItems([i18n.t(name) for name in COOL_LABELS])
        grid4.addWidget(self.cb_cool, 1, 1, 1, 2)

        lay4.addLayout(grid4)

        row3 = QHBoxLayout()
        self.btn_apply_custom = QPushButton(i18n.t("Применить как «СВОЙ»"))
        self.btn_apply_custom.setObjectName("PrimaryButton")
        self.btn_apply_custom.clicked.connect(self._apply_custom)
        row3.addWidget(self.btn_apply_custom)
        row3.addStretch(1)
        lay4.addLayout(row3)
        root.addWidget(card4)

        # --- низ ---
        bottom = QHBoxLayout()
        self.btn_restore = QPushButton(i18n.t("Вернуть как было"))
        self.btn_restore.clicked.connect(lambda: self.apply_profile("restore", source="UI"))
        bottom.addWidget(self.btn_restore)
        # кнопка видна только тогда, когда в системе нашлись свои копии схем
        # (остатки прошлых сессий) — иначе она была бы загадкой
        self.btn_clean_clones = QPushButton(i18n.t("Убрать мои копии схем"))
        self.btn_clean_clones.setObjectName("Segment")
        self.btn_clean_clones.setToolTip(
            i18n.t("Профиль применяется к копии схемы питания. Если файл состояния пропал, копия остаётся в системе — здесь её видно и можно убрать.")
        )
        self.btn_clean_clones.clicked.connect(self._clean_clones)
        self.btn_clean_clones.setVisible(False)
        bottom.addWidget(self.btn_clean_clones)
        bottom.addStretch(1)
        root.addLayout(bottom)

        self.bottom_status = QLabel("")
        self.bottom_status.setObjectName("Hint")
        self.bottom_status.setWordWrap(True)
        root.addWidget(self.bottom_status)

        root.addStretch(1)

    @staticmethod
    def _hint(text: str, tip: str = "") -> QLabel:
        lbl = QLabel(text)
        if tip:
            lbl.setToolTip(tip)
        return lbl

    # -- действия ----------------------------------------------------------
    def _on_profile_click(self, pid: str):
        if self._mutation_busy():
            return
        self._source = "UI"
        if pid == "custom":
            self._custom_mode = True
            self.profile_desc.setText(
                i18n.t("Режим «СВОЙ»: настройте параметры ниже и нажмите «Применить как «СВОЙ»».")
            )
            return
        self._custom_mode = False
        self._call_apply({"cmd": "apply", "profile": pid})

    def _apply_custom(self):
        if self._mutation_busy():
            return
        self._source = "UI"
        custom = {
            "max_state": self.sl_max.value(),
            "boost_mode": self.cb_boost.currentIndex(),
            "epp": self.sl_epp.value(),
            "cool_policy": self.cb_cool.currentIndex(),
        }
        self._call_apply({"cmd": "apply", "profile": "custom", "custom": custom})

    def _call_apply(self, payload: dict, *, on_done=None, background=False):
        if self._mutation_busy():
            return False
        self._freq_before = self._last_mhz
        self._set_bottom_status(i18n.t("Применяю профиль CPU…"), ok=True)
        return _submit_change(self, payload, lambda resp: self._apply_done(resp, payload), on_done, background)

    def _apply_done(self, resp: dict, payload: dict):
        self._apply_busy = False
        self._set_busy(False)
        if resp.get("ok"):
            self._set_bottom_status(i18n.t("Профиль применён. Проверяю реакцию частоты…"), ok=True)
            self._refresh_status()
            self._journal_apply(payload, resp)
            # реакцию частоты проверяем только когда сенсоры живы (вкладка открыта)
            if self._sensor_timer.isActive():
                QTimer.singleShot(4500, self._freq_reaction_check)
        else:
            err = i18n.t("Ошибка: {v0}", v0=resp.get('error'))
            self._set_bottom_status(err, ok=False)
            # профиль мог быть применён из трея, палитры или правила — окно в этот
            # момент свёрнуто, и статус карточки никто не увидит
            self._notify_failure(i18n.t("Профиль не применён: {v0}", v0=resp.get('error')))

    def _journal_apply(self, payload, reply):
        import gd_toast

        name = i18n.t(PROFILE_NAMES.get(payload.get("profile"), "CPU"))
        gd_devices.record(self, "cpu", reply, name, getattr(self, "_source", "UI"))
        before = gd_devices.describe("cpu", reply.get("before") or {})
        after = gd_devices.describe("cpu", reply.get("after") or {})
        gd_toast.show_toast(i18n.t("toast.cpu_profile", name=name, tail=f" ({before} → {after})"), "ok")

    def _freq_reaction_check(self):
        """Честность: показать, отреагировала ли частота на профиль (ТЗ 3.3)."""
        if not self._freq_before or not self._last_mhz:
            return
        delta = abs(self._last_mhz - self._freq_before) / self._freq_before
        if delta < 0.03:
            self._set_bottom_status(
                i18n.t("Профиль записан, но частота пока не отреагировала. Вероятные причины: AMD PBO / настройки BIOS / драйверный сервис перехватывает управление."),
                ok=False,
            )
        else:
            self._set_bottom_status(
                i18n.t("Реакция есть: {v0:.2f} → {v1:.2f} ГГц", v0=self._freq_before / 1000, v1=self._last_mhz / 1000),
                ok=True,
            )

    def _restore(self, *, on_done=None, background=False):
        if self._mutation_busy():
            return False
        self._set_bottom_status(i18n.t("Возвращаю исходную схему…"), ok=True)
        return _submit_change(self, {"cmd": "restore"}, self._restore_done, on_done, background)

    def _restore_done(self, resp: dict):
        self._apply_busy = False
        self._set_busy(False)
        if resp.get("ok"):
            self._profile = None      # фут честен сразу, не ждёт фонового опроса
            self._tracked_clone_active = False
            self._set_bottom_status(i18n.t("Схема возвращена к исходной."), ok=True)
            self._refresh_status()
            try:
                gd_devices.record(self, "cpu", resp, i18n.t("питание CPU"), getattr(self, "_source", "UI"), restore=True)
                import gd_toast

                gd_toast.show_toast(i18n.t("toast.cpu_restore"), "info")
            except Exception:  # noqa: BLE001
                pass
        else:
            self._set_bottom_status(i18n.t("Ошибка отката: {v0}", v0=resp.get('error')), ok=False)
            self._notify_failure(i18n.t("Ошибка отката: {v0}", v0=resp.get('error')))

    # -- внешнее управление (трей, палитра команд) -------------------------
    def apply_profile(self, pid: str, source: str = i18n.t("трей"), *, on_done=None, background=False):
        if self._mutation_busy():
            return False
        self._source = source
        if pid == "restore":
            return self._restore(on_done=on_done, background=background)
        self._custom_mode = False
        return self._call_apply({"cmd": "apply", "profile": pid}, on_done=on_done, background=background)

    def apply_custom(self, source: str = i18n.t("трей")):
        self._source = source
        self._custom_mode = True
        self._apply_custom()

    def current_profile(self):
        return getattr(self, "_profile", None)

    def active_is_clone(self) -> bool:
        """Активна наша копия схемы, но профиль в ней не числится (state потерян)."""
        return bool(getattr(self, "_active_is_clone", False) and not self.current_profile())

    def service_alive(self) -> bool:
        """Работает ли компаньон питания прямо сейчас (для фута сайдбара).

        Компаньон ленивый: до первого применения профиля его нет, и подпись
        «Служба питания активна» в этом состоянии была бы неправдой.
        """
        return self.client.alive()

    def check_service_gone(self) -> None:
        """Компаньон пропал в работе? Сказать честно и убрать остаток профиля.

        Компаньон — единственный сторож отката: он возвращает исходную схему, если
        окно умрёт. Пока окно свёрнуто, его смерть была видна только в футе
        сайдбара, которого свёрнутое окно не показывает: пользователь не узнавал
        ни о смерти службы, ни о том, что применённый профиль остался в системе
        без присмотра. Проверка — O(1) (состояние своего же процесса, без пайпа),
        поэтому живёт на двухсекундном тике статусбара (main._check_power_service_gone).

        Ленивый старт — не смерть: «компаньона ещё не поднимали» отличается от
        «компаньон был жив и пропал» (`_service_seen_alive`). Ошибка самой проверки
        и своя операция (она сама расскажет) тоже молчат.
        """
        if self.client.alive():
            self._service_seen_alive = True
            self._service_gone_reported = False   # служба снова есть — новый слёт сообщим
            return
        if not self._service_seen_alive or self._service_gone_reported:
            return
        if self._shutting_down or self._apply_busy or self._leftover_busy:
            return
        self._service_gone_reported = True
        try:
            import gd_toast

            gd_toast.show_toast(i18n.t("toast.power_service_gone"), "warn")
        except Exception:  # noqa: BLE001
            pass
        try:
            import gd_journal

            gd_journal.record(
                "power_service", i18n.t("компаньон питания"),
                why=i18n.t("служба питания остановилась вне приложения"),
                source=i18n.t("автооткат"), reversible=False,
            )
        except Exception:  # noqa: BLE001
            pass
        if self._tracked_clone_active:
            # сторожа отката больше нет: остаток профиля убираем сами (как при
            # профиле от прошлой сессии) — иначе клон схемы живёт вечно
            self._set_bottom_status(
                i18n.t("Служба питания остановилась вне приложения. "
                       "Остаток профиля откатываю сам — сторожа больше нет."),
                ok=False,
            )
            self._rollback_leftover()
        else:
            self._set_bottom_status(
                i18n.t("Служба питания остановилась вне приложения. "
                       "Откатывать нечего — профиль не применён."),
                ok=False,
            )

    def shutdown_for_exit(self) -> None:
        """Выход приложения: попросить компаньон вернуть схему и уйти.

        Снимаем сторожа до просьбы: после этого «компаньона нет» — ожидаемый
        результат выхода, а не новость (иначе получатся ложные тосты при закрытии).
        """
        self._shutting_down = True
        self.client.shutdown_async(restore=True)

    def _set_bottom_status(self, text: str, ok: bool = True):
        color = th.MUTED if ok else th.WARN
        self.bottom_status.setStyleSheet(f"color: {color};")
        self.bottom_status.setText(text)

    def _notify_failure(self, text: str) -> None:
        """Отказ профиля виден и при закрытом окне (трей, палитра, правило, API).

        Успех профиля показывается тостом, а отказ раньше жил только в строке
        статуса карточки — при свёрнутом окне он пропадал молча.
        """
        try:
            self._set_bottom_status(text, ok=False)
            import gd_toast

            gd_toast.show_toast(text, "warn")
        except Exception:  # noqa: BLE001
            pass

    # -- обновление --------------------------------------------------------
    def _refresh_status(self):
        """Перечитать состояние питания в фоне (чтение powercfg, без компаньона)."""
        self._status_periodic.trigger()

    def _refresh_done(self, resp):
        if not isinstance(resp, dict):
            resp = {}
        if not resp.get("ok"):
            self.status_name.setText(i18n.t("состояние питания недоступно"))
            return
        data = resp["data"]
        if not isinstance(data, dict):      # чужой ответ — не рисуем вымысел
            data = {}
        profile = data.get("profile")
        self._profile = profile
        self._active_is_clone = bool(data.get("active_is_clone"))
        clone = data.get("clone_scheme")
        self._tracked_clone_active = bool(profile or (clone and clone == data.get("active_scheme")))
        self._orig_values = values_dict(data.get("original_values")) or None

        # файл состояния есть, но непригоден: «профиль не применён» и «откатывать
        # нечем, а копия схемы может быть жива» — разные вещи, говорим один раз
        problem = data.get("state_problem")
        if problem and not self._state_note_shown:
            self._state_note_shown = True
            self._set_bottom_status(
                i18n.t("Файл состояния питания нечитаем ({v0}) — остаток профиля мог "
                       "остаться в системе.", v0=problem),
                ok=False,
            )

        # профиль от прошлой сессии, а компаньона (он сторожит откат) нет:
        # откатываем сами — иначе чужой клон схемы живёт до следующего
        # применения, а фут честно пишет «служба не запущена»
        if self._tracked_clone_active and not self._leftover_checked and not self._mutation_busy():
            self._leftover_checked = True
            if not self.client.alive():
                self._rollback_leftover()
                return

        # свои копии схем ищем один раз за сессию: файл состояния мог пропасть
        # или быть повреждённым, а копия при этом живёт в системе и в списке схем
        # Windows от пользовательской не отличается
        if not self._clones_checked:
            self._clones_checked = True
            self._scan_clones()

        for pid, btn in self.profile_btns.items():
            btn.setChecked(pid == profile and not self._custom_mode)

        if profile:
            self.status_dot.setStyleSheet(f"color: {th.GOOD};")
            self.status_name.setText(i18n.t(PROFILE_NAMES.get(profile, profile)))
        elif self._active_is_clone:
            # активна наша копия, но state её не помнит: это не «исходная схема»
            self.status_dot.setStyleSheet(f"color: {th.WARN};")
            self.status_name.setText(i18n.t("наша копия без профиля"))
        else:
            self.status_dot.setStyleSheet(f"color: {th.MUTED};")
            self.status_name.setText(i18n.t("исходная схема"))

        # значения слайдеров — из активной схемы
        vals = values_dict(data.get("values"))
        if not self._custom_mode:
            if vals.get("max_state", {}).get("ac") is not None:
                self.sl_max.setValue(vals["max_state"]["ac"])
            if vals.get("epp", {}).get("ac") is not None:
                self.sl_epp.setValue(vals["epp"]["ac"])
            bm = vals.get("boost_mode", {}).get("ac")
            if bm is not None and 0 <= bm < self.cb_boost.count():
                self.cb_boost.setCurrentIndex(bm)
            cp = vals.get("cool_policy", {}).get("ac")
            if cp is not None and 0 <= cp < self.cb_cool.count():
                self.cb_cool.setCurrentIndex(cp)

        # описание
        if profile and self._orig_values:
            o, n = self._orig_values, vals
            parts = []
            for key, label, unit in (("max_state", i18n.t("Макс"), "%"), ("boost_mode", "Boost", ""),
                                     ("epp", "EPP", ""), ("cool_policy", i18n.t("Охлаждение"), "")):
                ov, nv = o.get(key, {}).get("ac"), n.get(key, {}).get("ac")
                if ov is not None and nv is not None:
                    parts.append(f"{label}: {ov}{unit} → {nv}{unit}")
            self.profile_desc.setText(i18n.t("Применено — ") + " · ".join(parts) if parts else i18n.t("Профиль применён."))
        elif not profile and self._active_is_clone:
            self.profile_desc.setText(i18n.t(
                "Активна наша копия схемы, но файл состояния её не помнит — "
                "исходную схему автоматически не вернуть. Выберите схему в списке "
                "Windows или примените профиль заново."))
        elif not profile:
            self.profile_desc.setText(i18n.t("Профиль не применён — активна исходная схема."))

    # -- откат профиля прошлой сессии ---------------------------------------

    def _rollback_leftover(self) -> None:
        """Откатить профиль, оставшийся от прошлой сессии (компаньона нет).

        Профиль пишется в клон активной схемы, а схема переживает перезапуск
        приложения и перезагрузку системы: если UI упал вместе с компаньоном или
        машина выключилась с применённым профилем, откатывать некому. powercfg
        прав администратора не требует, поэтому откатываем сами — в фоне — и
        говорим об этом честно (журнал + строка состояния).
        """
        if self._mutation_busy():
            return
        self._leftover_busy = True
        self._set_busy(True)
        self.status_name.setText(i18n.t("откатываю профиль прошлой сессии…"))
        self._mutation_worker = gd_bg.submit(self.client.recover_leftover, self._rollback_done, parent=self)

    def _rollback_done(self, rep) -> None:
        self._leftover_busy = False
        self._set_busy(False)
        if rep is None:
            self._refresh_status()
            return
        if isinstance(rep, Exception):
            rep = {"ok": False, "note": str(rep)}
        if not isinstance(rep, dict):          # совместимость с простым bool
            rep = {"ok": bool(rep), "applied": bool(rep), "note": "", "clones": []}
        note = rep.get("note") or ""
        if not rep.get("ok"):
            self._set_bottom_status(
                i18n.t("Профиль прошлой сессии откатить не удалось: {v0}",
                       v0=note or i18n.t("причина неизвестна")),
                ok=False,
            )
        elif rep.get("applied"):
            self._set_bottom_status(
                i18n.t("Профиль прошлой сессии откатил — компаньона не было."), ok=True
            )
        else:
            self._set_bottom_status(i18n.t("Следов профиля не осталось."), ok=True)
        try:
            import gd_journal

            gd_journal.record(
                "cpu_profile",
                i18n.t("откат профиля прошлой сессии"),
                i18n.t("профиль применён"),
                i18n.t("исходная схема"),
                why=i18n.t("профиль остался от прошлой сессии, а компаньон не работал")
                + (f" — {note}" if note else ""),
                source=i18n.t("автооткат"),
                reversible=not rep.get("ok"),
            )
        except Exception:  # noqa: BLE001
            pass
        if rep.get("clones"):
            self._show_clones(rep["clones"])
        self._refresh_status()

    # -- свои копии схем питания в системе ------------------------------------

    def _scan_clones(self) -> None:
        """Найти свои копии схем, оставшиеся от прошлых сессий.

        Поиск по метке в имени (``gd_power.list_clones``) — единственный способ
        увидеть остаток, когда файл состояния потерян: без метки копия в списке
        схем Windows неотличима от пользовательской.
        """
        gd_bg.submit(self._do_scan_clones, self._clones_done, parent=self)

    @staticmethod
    def _do_scan_clones() -> list:
        import gd_power

        return gd_power.list_clones()

    def _clones_done(self, rows) -> None:
        self._clones = list(rows or [])
        if not self._clones:
            self.btn_clean_clones.setVisible(False)
            return
        self._show_clones(self._clones)
        # Свои копии схем — мусор приложения, а не выбор пользователя: убираем
        # сразу, не заставляя искать мелкую кнопку. Если что-то не удалится
        # (например, не нашлась обычная схема), кнопка останется для повтора.
        self._clean_clones()

    def _show_clones(self, rows) -> None:
        """Показать, что в системе остались наши копии схем питания."""
        self._clones = list(rows)
        names = ", ".join(r["name"] for r in rows if r.get("name"))
        self.btn_clean_clones.setVisible(True)
        self.btn_clean_clones.setToolTip(
            i18n.t("Копии в системе: {v0}", v0=names or i18n.t("без имени")))
        if self._clones_notified:
            return
        self._clones_notified = True
        self._set_bottom_status(
            i18n.t("В системе остались наши копии схем питания: {v0}. Это след прошлых "
                   "сессий — их можно убрать.", v0=len(rows)),
            ok=False,
        )
        try:
            import gd_journal

            gd_journal.record("cpu_profile", i18n.t("копии схем питания"),
                              None, None,
                              why=i18n.t("остатки прошлых сессий, файла состояния нет") + f": {names}",
                              source=i18n.t("вкладка CPU"), reversible=False)
        except Exception:  # noqa: BLE001
            pass

    def _clean_clones(self) -> None:
        """Убрать свои копии схем (явное действие пользователя)."""
        if self._mutation_busy():
            return
        self._clones_busy = True
        self._set_busy(True)
        self._set_bottom_status(i18n.t("Убираю свои копии схем питания…"), ok=True)
        self._mutation_worker = gd_bg.submit(self.client.clean_clones, self._clones_cleaned, parent=self)

    def _clones_cleaned(self, rep) -> None:
        self._clones_busy = False
        self._set_busy(False)
        rep = rep if isinstance(rep, dict) else {}
        if not rep.get("ok"):
            error = rep.get("error") or i18n.t("причина неизвестна")
            self._set_bottom_status(i18n.t("Ошибка: {v0}", v0=error), ok=False)
            return
        rep = rep["data"]
        removed = list(rep.get("removed") or [])
        failed = dict(rep.get("failed") or {})
        activated = rep.get("activated") or ""
        if failed:
            reasons = "; ".join(f"{guid}: {note}" for guid, note in failed.items())
            self._set_bottom_status(
                i18n.t("Убрано копий: {v0}. Не убрано: {v1}", v0=len(removed), v1=reasons),
                ok=False,
            )
        elif not removed:
            # нечего убирать (или осталась только рабочая копия профиля) —
            # не засоряем строку статуса пустой уборкой
            self.btn_clean_clones.setVisible(False)
        else:
            text = i18n.t("Убрано своих копий схем: {v0}.", v0=len(removed))
            if activated:
                text += " " + i18n.t("Активной снова стала обычная схема.")
            self._set_bottom_status(text, ok=True)
        # остались неубранные копии — кнопка нужна для повторной попытки
        self.btn_clean_clones.setVisible(bool(failed))
        if removed or failed:
            try:
                import gd_journal

                gd_journal.record("cpu_profile", i18n.t("уборка копий схем питания"),
                                  i18n.t("копий: {v0}", v0=len(removed) + len(failed)),
                                  i18n.t("убрано: {v0}", v0=len(removed)),
                                  why=i18n.t("явная уборка остатков") if not failed
                                  else "; ".join(failed.values()),
                                  source=i18n.t("вкладка CPU"), reversible=False)
            except Exception:  # noqa: BLE001
                pass
        if removed:
            import gd_toast

            gd_toast.show_toast(i18n.t("toast.clones_cleaned", count=len(removed)), "ok")
        self._refresh_status()

    def _tick(self):
        s = self._sensors_sample()
        if s["mhz"]:
            self._last_mhz = s["mhz"]
            self.lbl_freq.setText(i18n.t("{v0:.2f} ГГц", v0=s['mhz'] / 1000))
            self.spark.push(s["mhz"])
        else:
            self.lbl_freq.setText("—")
        self.lbl_load.setText(f"{s['load_pct']:.0f}%" if s["load_pct"] is not None else "—")
        self.lbl_perf.setText(f"{s['perf_pct']:.0f}%" if s["perf_pct"] is not None else "—")
        self.lbl_temp.setText(i18n.t("н/д") if s["temp_c"] is None else f"{s['temp_c']:.0f}°C")
        if getattr(self, "_standalone", False) and "load_pct" in s:
            try:
                gd_history.record_cpu(s)
            except Exception:  # noqa: BLE001
                pass
        hist_load = gd_history.latest(gd_history.CPU_LOAD)
        hist_temp = gd_history.latest(gd_history.CPU_TEMP)
        lbl = getattr(self, "lbl_hist_load", None)
        if lbl is not None:
            lbl.setText(
                f"{hist_load[1]:.0f}%" if hist_load is not None
                else (f"{s['load_pct']:.0f}%" if s.get("load_pct") is not None else "—"))
        lbl = getattr(self, "lbl_hist_temp", None)
        if lbl is not None:
            if hist_temp is not None:
                lbl.setText(f"{hist_temp[1]:.0f}°C")
            else:
                lbl.setText(i18n.t("н/д") if s.get("temp_c") is None
                            else f"{s['temp_c']:.0f}°C")
        for attr in ("chart_cpu_load", "chart_cpu_temp"):
            chart = getattr(self, attr, None)
            if chart is not None:
                chart.refresh()

    def _sensors_sample(self) -> dict:
        if not hasattr(self, "_sensors"):
            from gd_sensors import CpuSensors

            self._sensors = CpuSensors()
        return self._sensors.sample()

    # -- закрытие ----------------------------------------------------------
    def closeEvent(self, event):
        # standalone-режим: закрытие окна = выход приложения -> откат.
        # Во встроенном режиме компаньон живёт вместе с главным приложением,
        # откат выполняется при его выходе (quit_app) или watchdog'ом.
        if self._standalone:
            self.shutdown_for_exit()
        super().closeEvent(event)


if __name__ == "__main__":
    from PyQt5.QtWidgets import QApplication

    app = QApplication(sys.argv)
    app.setStyleSheet(th.STYLESHEET)
    win = PowerWindow()
    win.show()
    sys.exit(app.exec_())
