# -*- coding: utf-8 -*-
"""Единый кэш живых метрик: GPU, CPU/RAM, DNS.

Зачем: раньше статусбар, тултип трея и вкладки независимо дёргали
``nvidia-smi`` и ``netsh`` прямо из GUI-потока — отсюда подвисания и
расхождение значений. Здесь один фоновой поток снимает метрики по TTL и
складывает их в общий снимок; UI читает его мгновенно и никогда не блокируется.

``snapshot()`` лениво запускает поток при первом обращении. ``stop()``
вызывается на ``QApplication.aboutToQuit``.

Темп опроса адаптивный (:func:`set_activity`): живая телеметрия стоит внешних
процессов — ``nvidia-smi`` ~40 мс CPU за запуск, — поэтому когда окно ушло в трей,
опрос редеет, а открытая вкладка GPU наоборот учащает.

DNS по таймеру не читается вовсе: его конфигурация тоже стоит внешнего процесса
(``netsh`` ~50 мс) и меняется редко. Чтение — только по запросу: :func:`request_dns`
(разово, в фоне) либо :func:`set_dns` — когда вкладка «DNS» прочитала её сама.
"""
from __future__ import annotations

import threading
import time

import gd_history

#: как часто обновлять источник (секунды)
CPU_TTL = 1.0
#: GPU: основной путь — внешний nvidia-smi (~40 мс CPU за запуск!), поэтому
#: частота привязана к тому, смотрит ли кто-то на цифры (см. set_activity)
GPU_TTL = 5.0
GPU_TTL_FOCUS = 2.0
#: окно ушло в трей: смотреть не на что — фон экономим
CPU_TTL_TRAY = 3.0
GPU_TTL_TRAY = 20.0
# DNS-таймера здесь нет намеренно: DNS читается только по запросу (request_dns)
#: если GPU не отвечает N раз подряд — уходим в редкий опрос (нет NVIDIA и т.п.)
GPU_MISS_LIMIT = 3
GPU_TTL_IDLE = 30.0
#: сколько раз подряд CPU-сенсоры могут упасть, прежде чем снимок CPU станет пустым
CPU_MISS_LIMIT = 3
#: шаг цикла: мельче, чем самый короткий TTL
_TICK = 0.5
_TICK_TRAY = 1.0

_lock = threading.Lock()
_start_lock = threading.Lock()
_state: dict = {"cpu": None, "ram": None, "gpu": None, "dns": None}
_ts: dict = {"cpu": 0.0, "gpu": 0.0, "dns": 0.0}
_thread: threading.Thread | None = None
_wake = threading.Event()
_stop = threading.Event()
_gpu_miss = 0                 # сколько раз подряд nvidia-smi не ответил
_gpu_last_success = 0.0
_cpu_miss = 0                 # сколько раз подряд не удалось снять CPU/RAM
_cpu_last_success = 0.0
_activity = {"visible": True, "gpu_focus": False}
_dns_request = False          # кто-то попросил разово прочитать DNS (см. request_dns)
_closing = False

_EMPTY = {
    "cpu": {"mhz": None, "perf_pct": None, "load_pct": None,
            "temp_c": None, "vrm_c": None},
    "ram": None,
    "gpu": None,
    "dns": None,
}


# -- публичный интерфейс ---------------------------------------------------


def start() -> None:
    """Запустить фоновой сборщик метрик (идемпотентно)."""
    global _thread
    with _start_lock:
        if _closing:
            return
        if _thread is not None and _thread.is_alive():
            return
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="gd-metrics", daemon=True)
        _thread.start()


def stop(timeout: float = 2.0) -> None:
    """Остановить сборщик (вызывается при выходе приложения)."""
    global _closing
    with _start_lock:
        _closing = True
        _stop.set()
        _wake.set()
        t = _thread
    if t is not None and t.is_alive():
        t.join(timeout)


def snapshot() -> dict:
    """Последний снимок метрик. Никогда не блокирует и не бросает исключений."""
    start()
    with _lock:
        snap = dict(_state)
        snap["ts"] = dict(_ts)
        if _gpu_miss >= GPU_MISS_LIMIT:
            snap["gpu"] = None
        if _cpu_miss >= CPU_MISS_LIMIT:
            snap["cpu"] = None
    return snap


def cpu() -> dict:
    """Снимок CPU-сенсоров (пустые поля, если данных ещё нет)."""
    return snapshot()["cpu"] or dict(_EMPTY["cpu"])


def ram() -> float | None:
    """Процент занятой памяти (None, если psutil недоступен)."""
    return snapshot()["ram"]


def gpu() -> dict | None:
    """Последний снимок GPU (None, если nvidia-smi недоступен)."""
    return snapshot()["gpu"]


def gpu_unavailable() -> bool:
    """True, если nvidia-smi не отвечает уже несколько попыток подряд (GPU нет)."""
    return _gpu_miss >= GPU_MISS_LIMIT


def gpu_status() -> dict:
    """Состояние источника отдельно от сохранённого последнего снимка."""
    start()
    with _lock:
        age = None if _gpu_last_success <= 0 else max(0, time.monotonic() - _gpu_last_success)
        available = _state["gpu"] is not None and _gpu_miss < GPU_MISS_LIMIT
        return {"state": _state["gpu"], "age": age, "available": available,
                "stale": not available or _gpu_miss > 0 or age is None or age > max(GPU_TTL_TRAY * 2, 10)}


def cpu_status() -> dict:
    """Состояние источника CPU отдельно от последнего удачного снимка."""
    start()
    with _lock:
        age = None if _cpu_last_success <= 0 else max(0, time.monotonic() - _cpu_last_success)
        available = _state["cpu"] is not None and _cpu_miss < CPU_MISS_LIMIT
        return {"state": _state["cpu"], "age": age, "available": available,
                "stale": not available or _cpu_miss > 0 or age is None or age > max(CPU_TTL_TRAY * 2, 10)}


def publish_gpu(state: dict) -> None:
    """Сразу положить в общий кэш снимок, прочитанный после записи лимита."""
    _record_gpu(dict(state), time.monotonic())


def _record_gpu(state, now):
    global _gpu_miss, _gpu_last_success

    recorded = False
    with _lock:
        if now < _gpu_last_success:  # фоновый опрос начался до подтверждённой записи
            return
        if state is not None:
            _state["gpu"] = state
            _gpu_last_success = now
            recorded = True
        _gpu_miss = _gpu_miss + 1 if state is None else 0
        _ts["gpu"] = now
    if recorded:
        try:
            gd_history.record_gpu(state, now)
        except Exception:  # noqa: BLE001 — история не должна ронять сбор метрик
            pass


def dns() -> dict | None:
    """Последнее прочитанное состояние DNS: {'iface','mode','servers'}.

    ``None``, пока DNS не читали: по таймеру он не читается (см. :func:`request_dns`).
    """
    return snapshot()["dns"]


def dns_age() -> float | None:
    """Сколько секунд назад читался DNS (None — не читался ни разу).

    Цифры DNS читаются только по запросу, поэтому их возраст — часть честного
    показа: статусбар дописывает его к значению (``DNS 1.1.1.1 (12 мин)``).
    """
    with _lock:
        ts = _ts["dns"]
    return None if ts <= 0.0 else max(time.monotonic() - ts, 0.0)


def request_dns() -> None:
    """Разово прочитать DNS-конфигурацию в фоне — периодического опроса нет.

    Чтение стоит внешнего процесса (``netsh`` ~50 мс), поэтому запускается только
    по явному запросу: открытие вкладки «DNS», смена/возврат конфигурации.
    """
    global _dns_request
    with _lock:
        _dns_request = True
    _wake.set()


def set_dns(st: dict | None) -> None:
    """Положить уже прочитанное состояние DNS в общий кэш — без нового чтения.

    Вкладка «DNS» читает конфигурацию сама (своим фоновым заданием); результат
    кладётся сюда, чтобы статусбар брал значение из кэша, а не запускал ``netsh``
    второй раз.
    """
    if not st:
        return
    with _lock:
        _state["dns"] = dict(st)
        _ts["dns"] = time.monotonic()


def refresh_now(what: str | None = None) -> None:
    """Сбросить TTL — ближайший проход цикла снимет метрику заново.

    ``what``: ``"gpu"`` | ``"cpu"`` | ``"dns"`` | None (всё). Для DNS это разовый
    запрос на чтение (периодического опроса DNS нет), для остальных — сброс TTL.
    """
    global _dns_request
    if what == "dns":
        request_dns()
        return
    with _lock:
        for k in ("cpu", "gpu") if what is None else [what]:
            if k in _ts:
                _ts[k] = 0.0
        if what is None:
            _dns_request = True          # «обновить всё» — заодно разово прочитать DNS
    _wake.set()


def set_activity(visible: bool, gpu_focus: bool = False) -> None:
    """Сказать сборщику, насколько живые цифры нужны прямо сейчас.

    ``visible`` — окно на экране (не свёрнуто в трей), ``gpu_focus`` — открыта
    вкладка GPU. Политика частот живёт здесь: каждый опрос GPU — запуск внешнего
    ``nvidia-smi`` (~40 мс CPU), поэтому в трее он редеет до :data:`GPU_TTL_TRAY`,
    а при открытой вкладке GPU учащается до :data:`GPU_TTL_FOCUS`.

    Смена режима будит поток сразу: иначе новая частота применилась бы только
    после текущего ``_wake.wait``.
    """
    changed = (_activity["visible"] != bool(visible)
               or _activity["gpu_focus"] != bool(gpu_focus))
    _activity["visible"] = bool(visible)
    _activity["gpu_focus"] = bool(gpu_focus)
    if changed:
        _wake.set()


# -- внутреннее ------------------------------------------------------------


def _ttls() -> tuple[float, float, float]:
    """Действующие TTL (cpu, gpu) и шаг цикла — по интересу к цифрам сейчас.

    DNS здесь нет намеренно: он не читается по таймеру (см. :func:`request_dns`).
    """
    if _activity["visible"]:
        gpu = GPU_TTL_FOCUS if _activity["gpu_focus"] else GPU_TTL
        return CPU_TTL, gpu, _TICK
    return CPU_TTL_TRAY, GPU_TTL_TRAY, _TICK_TRAY


def _dns_valid(st: object) -> bool:
    """Пригоден ли ответ gd_dns.current_state для кэша.

    Сбой чтения даёт ``{'mode': None, 'servers': []}`` (или бросает): такие
    данные не должны затирать последний известный DNS и его возраст.
    """
    return (isinstance(st, dict) and bool(st)
            and (st.get("mode") is not None or bool(st.get("servers"))))


def _loop() -> None:
    global _dns_request, _cpu_miss, _cpu_last_success

    from gd_sensors import CpuSensors, ram_usage

    sensors = None

    while not _stop.is_set():
        now = time.monotonic()
        # Снимаем пробуждение ДО чтения флагов под lock: иначе request_dns(),
        # пришедший между чтением и clear(), потеряет _wake и запрос повиснет до tick.
        _wake.clear()
        with _lock:
            due = {k: now - _ts[k] for k in ("cpu", "gpu")}
            dns_wanted, _dns_request = _dns_request, False

        cpu_ttl, gpu_ttl, tick = _ttls()
        if _gpu_miss >= GPU_MISS_LIMIT:
            gpu_ttl = GPU_TTL_IDLE          # GPU нет — не дёргаем nvidia-smi зря

        if due["cpu"] >= cpu_ttl:
            sample = None
            try:
                if sensors is None:
                    sensors = CpuSensors()
                sample = sensors.sample()
            except Exception:  # noqa: BLE001
                sample = None
            ram_ok = False
            ram_pct = None
            try:
                ram_pct = ram_usage()
                ram_ok = True
            except Exception:  # noqa: BLE001
                pass
            with _lock:
                if sample is not None:
                    _state["cpu"] = sample
                    _ts["cpu"] = now
                    _cpu_last_success = now
                    _cpu_miss = 0
                else:
                    # Старый снимок не становится свежее от неудачного чтения.
                    _cpu_miss = _cpu_miss + 1 if _cpu_miss < CPU_MISS_LIMIT else _cpu_miss
                if ram_ok:
                    _state["ram"] = ram_pct
            if sample is not None:
                try:
                    gd_history.record_cpu(sample, now)
                except Exception:  # noqa: BLE001 — история не должна ронять метрики
                    pass

        if due["gpu"] >= gpu_ttl:
            try:
                import gd_gpu

                st = gd_gpu.read_state()
            except Exception:  # noqa: BLE001
                st = None
            _record_gpu(st, now)

        if dns_wanted:                 # DNS — только по запросу, по таймеру не читаем
            try:
                import gd_dns

                st = gd_dns.current_state()
            except Exception:  # noqa: BLE001
                st = None
            if isinstance(st, dict) and _dns_valid(st):
                with _lock:
                    _state["dns"] = dict(st)
                    _ts["dns"] = now

        _wake.wait(tick)

    if sensors is not None:
        try:
            sensors.close()
        except Exception:  # noqa: BLE001
            pass
