# -*- coding: utf-8 -*-
"""Экран первого запуска (ТЗ 5): что утилита может менять и что будет без прав.

Показывается один раз; флаг хранится в presets.json (settings.first_run_done).
"""
from __future__ import annotations

import os
import sys

try:
    import sysconfig as _sysconfig

    _site = _sysconfig.get_paths().get("purelib", "")
    _qt_plugins = os.path.join(_site, "PyQt5", "Qt5", "plugins")
    if _site and not _site.isascii() and os.path.isdir(_qt_plugins):
        os.environ.setdefault("QT_PLUGIN_PATH", _qt_plugins)
except Exception:  # noqa: BLE001
    pass

from PyQt5.QtWidgets import (  # noqa: E402
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
)

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gd_theme as th  # noqa: E402
import gd_i18n as i18n  # noqa: E402

INTRO_SOURCE = (
    "Gammadrilon меняет настройки системы — всё обратимо и записывается в журнал:\n\n• Питание CPU — схема и лимиты процессора (откат в один клик).\n• Питание GPU — лимит мощности и мониторинг. По умолчанию лимит сохраняется после выхода и сбоя; для отката отключите «Не возвращать лимит при выходе».\n• DNS — смена резолверов с сохранением прежней конфигурации.\n• ОЗУ — очистка standby list и сжатие рабочих наборов (кэш файлов наполнится заново).\n\nЧасть операций (лимит GPU, DNS, очистка ОЗУ) требует прав администратора. Без них приложение честно скажет «нужны права» и НЕ сделает вид, что сработало: чтение и замеры работают всегда, изменения — только с разрешением."
)


#: причина последнего отказа сохранения настроек первого запуска
_last_save_error = ""


class FirstRunDialog(QDialog):
    def __init__(self, parent=None, startup_on: bool = False, startup_fn=None,
                 theme: str = "dark"):
        super().__init__(parent)
        self.setWindowTitle(i18n.t("Gammadrilon — первый запуск"))
        self.setMinimumWidth(460)
        self.resize(580, 500)
        self.startup_fn = startup_fn
        self._diag_worker = None

        root = QVBoxLayout(self)
        root.setContentsMargins(*th.DIALOG_MARGINS)
        root.setSpacing(th.DIALOG_SPACING)

        title = QLabel(i18n.t("Что умеет Gammadrilon"))
        title.setObjectName("DialogTitle")
        root.addWidget(title)

        body = QLabel(i18n.t(INTRO_SOURCE))
        body.setWordWrap(True)
        # На маленьком экране или после раскрытия диагностики последний абзац
        # с условиями доступа должен оставаться доступен для чтения.
        body.setObjectName("PageSub")
        intro = QScrollArea()
        intro.setFrameShape(QScrollArea.NoFrame)
        intro.setWidgetResizable(True)
        intro.setWidget(body)
        root.addWidget(intro, 1)

        self.chk = QCheckBox(i18n.t("Больше не показывать"))
        self.chk.setChecked(True)
        root.addWidget(self.chk)

        # тема и автозапуск: два решения, которые иначе ищут в настройках
        theme_row = QHBoxLayout()
        theme_row.addWidget(QLabel(i18n.t("Тема:")))
        self.theme_combo = QComboBox()
        self.theme_combo.addItem(i18n.t("Тёмная"), "dark")
        self.theme_combo.addItem(i18n.t("Светлая"), "light")
        saved_theme = self.theme_combo.findData(theme)
        if saved_theme >= 0:
            self.theme_combo.setCurrentIndex(saved_theme)
        theme_row.addWidget(self.theme_combo)
        theme_row.addStretch(1)
        root.addLayout(theme_row)

        self.chk_startup = QCheckBox(i18n.t("Запускать вместе с Windows"))
        self.chk_startup.setChecked(bool(startup_on))
        root.addWidget(self.chk_startup)

        # Проверка окружения прямо здесь: на чужом ПК это первый вопрос —
        # «почему у меня не так», и ответ лучше показать фактами
        self.btn_diag = QPushButton(i18n.t("Проверить окружение"))
        self.btn_diag.clicked.connect(self._run_diag)

        self.diag = QPlainTextEdit()
        self.diag.setReadOnly(True)
        self.diag.setVisible(False)
        self.diag.setMinimumHeight(170)
        root.addWidget(self.diag)

        row = QHBoxLayout()
        row.addWidget(self.btn_diag)
        row.addStretch(1)
        ok = QPushButton(i18n.t("Понятно"))
        ok.setObjectName("PrimaryButton")
        ok.setMinimumWidth(140)
        ok.clicked.connect(self.accept)
        row.addWidget(ok)
        root.addLayout(row)

    def _run_diag(self):
        """Диагностика в фоне: netsh, sc query и GPU не должны морозить диалог."""
        import gd_bg
        import gd_diagnose
        from PyQt5 import sip

        self.btn_diag.setEnabled(False)
        self.btn_diag.setText(i18n.t("Проверяю…"))

        def deliver(text):
            # диалог могли закрыть и удалить, пока шла проверка: результат
            # приходит уже некому — молча пропускаем, не трогая виджеты
            if sip.isdeleted(self):
                return
            self._diag_done(text)

        # parent=None: закрытие диалога во время проверки не должно уничтожать
        # работающий QThread (иначе «Destroyed while thread is still running»).
        # Ссылку держим до завершения; gd_bg дополнительно хранит воркер сам.
        self._diag_worker = gd_bg.submit(gd_diagnose.report_text, deliver, parent=None)

    def _diag_done(self, text):
        self.btn_diag.setEnabled(True)
        self.btn_diag.setText(i18n.t("Проверить окружение"))
        self.diag.setVisible(True)
        self.diag.setPlainText(text if isinstance(text, str) else str(text))


def last_save_error() -> str:
    """Причина последнего отказа save_fn. Пусто — сохранение прошло."""
    return _last_save_error


def _settings_of(config: dict) -> dict:
    """Раздел settings, устойчивый к отсутствию ключа и settings=None."""
    settings = config.get("settings") if isinstance(config, dict) else None
    if not isinstance(settings, dict):
        settings = {}
        if isinstance(config, dict):
            config["settings"] = settings
    return settings


def should_show(config: dict) -> bool:
    settings = config.get("settings") if isinstance(config, dict) else None
    if not isinstance(settings, dict):
        return True
    return not bool(settings.get("first_run_done", False))


def _save(config: dict, save_fn=None) -> str:
    """Сохранить конфиг; вернуть причину отказа либо пустую строку."""
    global _last_save_error
    _last_save_error = ""
    if save_fn is None:
        return ""
    try:
        saved = save_fn(config)
    except Exception as exc:  # noqa: BLE001
        _last_save_error = f"{type(exc).__name__}: {exc}"
    else:
        if saved is False:
            _last_save_error = "save_fn вернул False"
    return _last_save_error


def mark_done(config: dict, save_fn=None) -> dict:
    """Отметить первый запуск пройденным и сохранить конфиг.

    Отказ save_fn (исключение или False) не глотается молча:
    причина остаётся в last_save_error().
    """
    settings = _settings_of(config)
    settings["first_run_done"] = True
    _save(config, save_fn)
    return config


def _apply_theme(name: str, parent=None, apply_theme=None) -> str:
    """Применить тему: переданный колбэк, метод окна или палитра модуля."""
    try:
        if callable(apply_theme):
            apply_theme(name)
        else:
            method = getattr(parent, "apply_theme", None)
            if callable(method):
                method(name)
            else:
                th.apply(name)
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {exc}"
    return ""


def _report(parent, message: str) -> None:
    """Сказать об отказе без модального окна: статус окна или stderr."""
    if not message:
        return
    status = getattr(parent, "set_status", None)
    if callable(status):
        try:
            status(message, ok=False)
            return
        except Exception:  # noqa: BLE001
            pass
    try:
        print(message, file=sys.stderr)
    except Exception:  # noqa: BLE001
        pass


def run(config: dict, save_fn=None, parent=None, startup_fn=None, *,
        force: bool = False, apply_theme=None) -> bool:
    """Показать экран первого запуска. Возвращает True, если показывался.

    force=True показывает экран и после пройденного первого запуска — для
    команды палитры «Показать экран первого запуска». Тема и автозапуск
    применяются и сохраняются только после «Понятно» (accept): Esc или
    крестик ничего не меняют.
    """
    global _last_save_error
    _last_save_error = ""
    if not force and not should_show(config):
        return False
    settings = _settings_of(config)
    theme = settings.get("theme")
    if theme not in ("dark", "light"):
        theme = "dark"
    dlg = FirstRunDialog(parent, bool(settings.get("start_with_windows")),
                         startup_fn, theme=theme)
    if dlg.exec_() != QDialog.Accepted:
        return True

    errors = []
    was_done = bool(settings.get("first_run_done", False))
    changed = False

    # выбор темы и автозапуска применяем только по accept: иначе Esc или
    # крестик молча меняли бы настройки, а человек ничего не подтверждал
    chosen_theme = dlg.theme_combo.currentData()
    if chosen_theme in ("dark", "light"):
        if settings.get("theme") != chosen_theme:
            settings["theme"] = chosen_theme
            changed = True
        error = _apply_theme(chosen_theme, parent, apply_theme)
        if error:
            errors.append(i18n.t("Тема не применена: {v0}", v0=error))

    want_startup = bool(dlg.chk_startup.isChecked())
    had_startup = bool(settings.get("start_with_windows"))
    if want_startup != had_startup and callable(startup_fn):
        startup_error = ""
        try:
            result = startup_fn(want_startup)
        except Exception as exc:  # noqa: BLE001
            startup_error = f"{type(exc).__name__}: {exc}"
        else:
            if result is False:
                startup_error = i18n.t("Автозапуск не изменён")
            elif isinstance(result, str) and result:
                startup_error = result
        if startup_error:
            errors.append(i18n.t("Автозапуск не изменён: {v0}", v0=startup_error))
        else:
            settings["start_with_windows"] = want_startup
            changed = True
    elif had_startup != want_startup:
        settings["start_with_windows"] = want_startup
        changed = True

    if dlg.chk.isChecked():
        mark_done(config)       # без save_fn: сохраним одним вызовом ниже
        if not was_done:
            changed = True

    if changed:
        error = _save(config, save_fn)
        if error:
            errors.append(i18n.t(
                "Настройки первого запуска не сохранены: {v0}", v0=error))
    if errors:
        _report(parent, " ".join(errors))
    return True
