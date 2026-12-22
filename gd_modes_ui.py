"""Пульт режимов и встроенный редактор. Сохранение не применяет настройки к устройствам."""
from __future__ import annotations

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy,
    QSpinBox, QVBoxLayout, QWidget,
)

import gd_i18n as i18n
import gd_modes
import gd_presets
import gd_theme as th
from gd_dashboard_ui import NoWheelCombo
from gd_gamma_ui import gamma_action


def _label(text, style="Hint"):
    label = QLabel(text)
    label.setObjectName(style)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def _button(text, slot, style="Segment"):
    button = QPushButton(text)
    button.setObjectName(style)
    button.clicked.connect(slot)
    return button


def _combo(title):
    box = NoWheelCombo()
    box.setAccessibleName(title)
    box.setSizeAdjustPolicy(box.AdjustToMinimumContentsLengthWithIcon)
    box.setMinimumContentsLength(8)
    box.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    return box


def _items(box, choices, selected):
    blocked = box.blockSignals(True)
    box.clear()
    for key, label in choices:
        box.addItem(label, key)
    box.setCurrentIndex(max(0, box.findData(selected)))
    box.blockSignals(blocked)


class ModeCaption(QLabel):
    """Длинные названия не вытесняют действия и таймер за край окна."""

    def __init__(self, style):
        super().__init__()
        self.setObjectName(style)
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def set_caption(self, text):
        self.setAccessibleName(text)
        self._fit()

    def _fit(self):
        full = self.accessibleName()
        shown = self.fontMetrics().elidedText(full, Qt.ElideMiddle, self.contentsRect().width())
        self.setText(shown)
        self.setToolTip(full if shown != full else "")

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._fit()


class TrialBar(QFrame):
    """Вне отключённого стека страниц: подтверждение остаётся доступным с клавиатуры."""

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.setObjectName("Card")
        row = QHBoxLayout(self)
        row.setContentsMargins(th.SPACE_L, th.SPACE_S, th.SPACE_L, th.SPACE_S)
        self.message = ModeCaption("RowValue")
        row.addWidget(self.message, 1)
        self.cancel = _button(i18n.t("Вернуть как было"), lambda: host.changes.cancel())
        self.confirm = _button(i18n.t("Оставить"), lambda: host.changes.confirm(), "PrimaryButton")
        row.addWidget(self.cancel)
        row.addWidget(self.confirm)
        self.hide()

    def retranslate(self):
        self.cancel.setText(i18n.t("Вернуть как было"))
        self.confirm.setText(i18n.t("Оставить"))
        self.refresh()

    def refresh(self):
        session = self.host.changes
        if not session.preview:
            self.hide()
            return
        self.message.set_caption(i18n.t("{v0} · возврат через {v1} с", v0=session.preview.title, v1=session.seconds))
        if self.isHidden():
            self.show()
            self.cancel.setFocus(Qt.FocusReason.OtherFocusReason)


class Level(QSpinBox):
    def wheelEvent(self, event):  # noqa: N802
        event.ignore()


class ModeEditor(QFrame):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.host = panel.host
        self.setObjectName("Card")
        grid = QGridLayout(self)
        grid.setContentsMargins(*th.CARD_MARGINS)
        grid.setHorizontalSpacing(th.SPACE_M)
        grid.setVerticalSpacing(th.SPACE_XS)
        self.select = _combo(i18n.t("Режим"))
        self.name = QLineEdit()
        self.name.setMaxLength(48)
        self.name.setPlaceholderText(i18n.t("Название режима"))
        self.name.setAccessibleName(self.name.placeholderText())
        self.color = _combo(i18n.t("Гамма"))
        self.cpu = _combo(i18n.t("Профиль CPU"))
        self.gpu = _combo(i18n.t("Лимит GPU"))
        self.hz = _combo(i18n.t("Частота экрана"))
        self.ddc = Level()
        self.ddc.setRange(-1, 100)
        self.ddc.setSpecialValueText(i18n.t("не менять"))
        self.ddc.setSuffix("%")
        self.ddc.setAccessibleName(i18n.t("Подсветка монитора"))
        self.apps = QLineEdit()
        self.apps.setPlaceholderText("game.exe; editor.exe")
        self.apps.setAccessibleName(i18n.t("Приложения"))
        self._field_labels = {}
        pairs = ((self.select, self.name), (self.color, self.ddc), (self.cpu, self.gpu), (self.hz, self.apps))
        for row, pair in enumerate(pairs):
            for col, field in enumerate(pair):
                label = _label(field.accessibleName())
                label.setBuddy(field)
                self._field_labels[field] = label
                grid.addWidget(label, row * 2, col)
                grid.addWidget(field, row * 2 + 1, col)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self.hint = _label("")
        self.hint.setContentsMargins(0, th.SPACE_XS, 0, th.SPACE_XS)
        grid.addWidget(self.hint, 8, 0, 1, 2)
        actions = QHBoxLayout()
        actions.setSpacing(th.SPACE_S)
        self.preview = _button(i18n.t("Попробовать на 15 с"), self.try_mode)
        self.save = _button(i18n.t("Сохранить"), self.save_mode, "PrimaryButton")
        self.remove = _button(i18n.t("Удалить"), self.remove_mode, "DangerButton")
        actions.addWidget(self.remove)
        actions.addStretch()
        actions.addWidget(self.preview)
        actions.addWidget(self.save)
        grid.addLayout(actions, 9, 0, 1, 2)
        self.select.currentIndexChanged.connect(self.fill)
        self.reload()

    def reload(self, uid=""):
        choices = [("", i18n.t("Новый режим"))]
        choices.extend((key, label) for key, label in gd_modes.labels(self.host.config).items() if key != "normal")
        _items(self.select, choices, uid)
        self.fill()

    def fill(self):
        cfg = self.host.config
        uid = self.select.currentData()
        row = gd_modes.spec(cfg, uid) if uid else {}
        builtin = uid in gd_modes.BUILTINS
        self.name.setText(self.select.currentText() if builtin else row.get("name", ""))
        skip = ("", i18n.t("не менять"))
        colors = [skip, ("@original", i18n.t("Без коррекции цвета"))]
        colors += [(p["id"], p["name"]) for p in cfg["presets"]]
        if row.get("gamma") and not any(k == row["gamma"] for k, _ in colors):
            colors.append((row["gamma"], i18n.t("Профиль гаммы: пресет недоступен")))
        _items(self.color, colors, row.get("gamma", ""))
        _items(self.cpu, [skip, ("eco", i18n.t("Экономия")), ("normal", i18n.t("Обычный")),
                          ("boost", i18n.t("Производительность"))], row.get("cpu", ""))
        _items(self.gpu, [skip, ("quiet", i18n.t("Тихий")), ("default", i18n.t("Дефолт")),
                          ("game", i18n.t("Игровой")), ("max", i18n.t("Макс"))], row.get("gpu", ""))
        self.ddc.setValue(row.get("ddc", -1))
        self.rates(row.get("hz", 0))
        self.apps.setText("; ".join(app["exe"] for app in cfg["settings"].get("mode_apps", [])
                                    if app["mode_id"] == uid))
        for field in (self.name, self.color, self.cpu, self.gpu, self.hz, self.ddc):
            field.setEnabled(not builtin)
        self.remove.setVisible(bool(uid) and not builtin)
        self.hint.setText(i18n.t("Укажите имена .exe через точку с запятой. "
                                 "Режим действует, пока приложение на переднем плане."))

    def retranslate(self):
        # Пересобираем только подписи. Несохранённое имя и привязки — ввод пользователя.
        uid = self.select.currentData()
        values = {box: box.currentData() for box in (self.color, self.cpu, self.gpu, self.hz)}
        name, apps, ddc = self.name.text(), self.apps.text(), self.ddc.value()
        self.select.setAccessibleName(i18n.t("Режим"))
        self.name.setPlaceholderText(i18n.t("Название режима"))
        self.apps.setPlaceholderText("game.exe; editor.exe")
        self.name.setAccessibleName(self.name.placeholderText())
        self.apps.setAccessibleName(i18n.t("Приложения"))
        self.ddc.setSpecialValueText(i18n.t("не менять"))
        self.color.setAccessibleName(i18n.t("Гамма"))
        self.cpu.setAccessibleName(i18n.t("Профиль CPU"))
        self.gpu.setAccessibleName(i18n.t("Лимит GPU"))
        self.hz.setAccessibleName(i18n.t("Частота экрана"))
        self.ddc.setAccessibleName(i18n.t("Подсветка монитора"))
        for field, label in self._field_labels.items():
            label.setText(field.accessibleName())
        self.preview.setText(i18n.t("Попробовать на 15 с"))
        self.save.setText(i18n.t("Сохранить"))
        self.remove.setText(i18n.t("Удалить"))
        self.reload(uid)
        self.apps.setText(apps)
        if uid not in gd_modes.BUILTINS:
            self.name.setText(name)
            self.ddc.setValue(ddc)
            for box, value in values.items():
                box.setCurrentIndex(max(0, box.findData(value)))

    def rates(self, value):
        combo = self.host.hz_combo
        rates = [combo.itemData(i) for i in range(combo.count())] if combo is not None else []
        if type(value) is int and value > 1 and value not in rates:
            rates.append(value)
        choices = [(0, i18n.t("не менять")), ("max", i18n.t("Максимальная"))]
        choices += [(n, i18n.t("{v0} Гц", v0=n)) for n in rates if isinstance(n, int) and n > 1]
        _items(self.hz, choices, value)

    def draft(self, uid):
        if uid in gd_modes.BUILTINS:
            return gd_modes.spec(self.host.config, uid)
        return {"id": uid or gd_presets.new_id(), "name": self.name.text().strip(),
                "gamma": self.color.currentData(), "cpu": self.cpu.currentData(), "gpu": self.gpu.currentData(),
                "ddc": self.ddc.value(), "hz": self.hz.currentData()}

    def try_mode(self):
        uid = self.select.currentData()
        if uid in gd_modes.BUILTINS:
            self.host.changes.mode(uid, preview=True)
            return
        draft = self.draft(uid)
        if not draft["name"]:
            draft["name"] = i18n.t("Свой режим")
        if not gd_modes.valid_mode(draft):
            self.hint.setText(i18n.t("Выберите хотя бы один параметр."))
            return
        self.host.changes.mode(draft["id"], draft=draft, preview=True)

    def save_mode(self):
        uid = self.select.currentData()
        draft = self.draft(uid)
        cfg = self.host.config
        settings = cfg["settings"]
        modes = list(settings.get("modes", []))
        if uid not in gd_modes.BUILTINS:
            if not gd_modes.valid_mode(draft):
                self.hint.setText(i18n.t("Укажите название и выберите хотя бы один параметр."))
                return
            if any(k != uid and v.casefold() == draft["name"].casefold() for k, v in gd_modes.labels(cfg).items()):
                self.hint.setText(i18n.t("Это название уже занято."))
                return
            if uid:
                modes = [draft if m["id"] == uid else m for m in modes]
            else:
                modes.append(draft)
            uid = draft["id"]
        try:
            gd_modes.targets(cfg, uid, draft)
        except ValueError as exc:
            self.hint.setText(str(exc))
            return
        apps = [a for a in settings.get("mode_apps", []) if a["mode_id"] != uid]
        used = {a["exe"].casefold() for a in apps}
        for name in (token.strip() for token in self.apps.text().split(";")):
            if not name:
                continue
            if not gd_modes.valid_app(name) or name.casefold() in used:
                self.hint.setText(i18n.t("Укажите имя .exe без пути. Одному приложению можно назначить только один режим."))
                return
            apps.append({"mode_id": uid, "exe": name})
            used.add(name.casefold())
        self._commit(uid, modes, apps)

    def remove_mode(self):
        import gd_dialog
        uid = self.select.currentData()
        if not uid or uid in gd_modes.BUILTINS:
            return
        if not gd_dialog.confirm(self, i18n.t("Удалить режим"),
                                 i18n.t("Удалить режим «{v0}» и его привязки?", v0=self.select.currentText()),
                                 confirm_text=i18n.t("Удалить"), destructive=True):
            return
        settings = self.host.config["settings"]
        self._commit("", [m for m in settings["modes"] if m["id"] != uid],
                     [a for a in settings["mode_apps"] if a["mode_id"] != uid])

    def _commit(self, uid, modes, apps):
        settings = self.host.config["settings"]
        previous = settings.get("modes", []), settings.get("mode_apps", [])
        settings["modes"], settings["mode_apps"] = modes, apps
        if not self.host.save_settings():
            settings["modes"], settings["mode_apps"] = previous
            self.hint.setText(i18n.t("Настройки не сохранены: presets.json недоступен для записи."))
            return
        self.panel.reload(uid)
        self.hint.setText(i18n.t("Сохранено"))


class ModePanel(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(th.SPACE_S)
        top = QHBoxLayout()
        top.setSpacing(th.SPACE_S)
        self.title = ModeCaption("PageTitle")
        self.title.set_caption(i18n.t("Режим"))
        top.addWidget(self.title, 1)
        self.bypass = _button(i18n.t("Без коррекции цвета"),
                              lambda: gamma_action(host, i18n.t("Главный экран"), host.toggle_bypass), "ToggleButton")
        self.bypass.setCheckable(True)
        top.addWidget(self.bypass)
        self.back = _button(i18n.t("Вернуть как было"), lambda: self.choose("normal"), "GhostButton")
        top.addWidget(self.back)
        root.addLayout(top)
        row = QHBoxLayout()
        row.setSpacing(th.SPACE_XS)
        self.buttons = {}
        for uid, name in gd_modes.labels(host.config).items():
            if uid == "normal" or uid not in gd_modes.BUILTINS:
                continue
            button = _button(name, lambda checked=False, k=uid: self.choose(k))
            button.setCheckable(True)
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            self.buttons[uid] = button
            row.addWidget(button, 1)
        self.custom = _combo(i18n.t("Свой режим"))
        self.custom.activated[int].connect(self.pick)
        row.addWidget(self.custom, 1)
        root.addLayout(row)
        self.source = _label("")
        self.source.hide()
        root.addWidget(self.source)
        self.tools = bottom = QHBoxLayout()
        bottom.setSpacing(th.SPACE_S)
        self.note = _label("")
        bottom.addWidget(self.note, 1)
        self.edit = _button(i18n.t("Настроить режимы"), self.toggle, "PanelTool")
        self.edit.setCheckable(True)
        bottom.addWidget(self.edit)
        root.addLayout(bottom)
        self.editor = ModeEditor(self)
        self.editor.hide()
        root.addWidget(self.editor)
        self.reload()

    def retranslate(self):
        self.bypass.setText(i18n.t("Без коррекции цвета"))
        self.back.setText(i18n.t("Вернуть как было"))
        self.custom.setAccessibleName(i18n.t("Свой режим"))
        self.custom.setItemText(0, i18n.t("Свой режим"))
        self.edit.setText(i18n.t("Настроить режимы"))
        labels = gd_modes.labels(self.host.config)
        for uid, button in self.buttons.items():
            button.setText(labels[uid])
        self.editor.retranslate()
        self.refresh()

    def toggle(self, checked):
        self.editor.setVisible(checked)
        if checked:
            self.editor.select.setFocus(Qt.FocusReason.OtherFocusReason)

    def reload(self, uid=None):
        cfg = self.host.config
        items = [("", i18n.t("Свой режим"))]
        items.extend((m["id"], m["name"]) for m in cfg["settings"].get("modes", []))
        _items(self.custom, items, "")
        self.custom.setVisible(len(items) > 1)
        self.editor.reload(self.editor.select.currentData() if uid is None else uid)
        self.refresh()

    def choose(self, uid):
        self.host.changes.mode(uid)
        self.refresh()

    def pick(self, index):
        uid = self.custom.itemData(index)
        if uid:
            self.choose(uid)
        else:
            self.refresh()

    def refresh(self):
        session = getattr(self.host, "changes", None)
        if session is None:
            return
        trial = session.preview
        active = trial.layer.uid if trial else session.uid
        self.back.setVisible(not trial)
        self.editor.setVisible(self.edit.isChecked() and not trial)
        labels = gd_modes.labels(self.host.config)
        title = labels.get(active, i18n.t("Свой режим"))
        self.title.set_caption(i18n.t("Предпросмотр: {v0}", v0=trial.title) if trial else title)
        for uid, button in self.buttons.items():
            button.setChecked(active == uid)
        self.custom.setCurrentIndex(max(0, self.custom.findData(active)))
        self.bypass.setChecked(self.host._gamma_bypassed and self.host._gamma_applied_ok)
        note = session.note
        if note == i18n.t("Режим: {v0}", v0=title):
            note = ""
        self.note.setText(note or i18n.t("Режим на 15 с и привязка приложений"))
        source_fn = getattr(session, "active_source", None)
        source = source_fn() if callable(source_fn) else ""
        if source:
            self.source.setText(i18n.t("Включил: {v0}", v0=source))
            self.source.show()
        else:
            self.source.setText("")
            self.source.hide()
