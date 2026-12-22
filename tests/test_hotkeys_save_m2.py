# -*- coding: utf-8 -*-
"""М2 и З8 для панелей «Клавиши» и «Правила».

М2: видимые подсказки обращаются к пользователю на «вы» — в том числе
конкретные строки «не забудьте сохранить» / «нажмите», а не только
«Отметь» / «Проверь».
З8: отказ save_settings() не оставляет новые сочетания в памяти,
не вызывает применение и показывает ошибку, а не «Сохранено».
"""
from __future__ import annotations

import ast
import copy
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# offscreen и пути плагинов — до PyQt5: без этого процесс падает молча
# с кодом 127 на не-ASCII пути (как в test_hotkeys_ui.py)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import main as _gd_main  # noqa: E402,F401  — выставляет QT_PLUGIN_PATH

from PyQt5.QtWidgets import QApplication  # noqa: E402

# QApplication держим в модульной переменной: локальный объект соберёт GC
_APP = QApplication.instance() or QApplication([])

import gd_hotkeys_ui as ui  # noqa: E402

# Обращения на «ты». Формы на «вы» («нажмите», «не забудьте») не совпадают
# из-за границы слова.
INFORMAL_ADDRESS = re.compile(
    r"\b(?:нажми|забудь|отметь|проверь|посмотри|выбери|укажи|введи|"
    r"подожди|попробуй|перезапусти|сохрани|верни|выйди|подтверди|обнови|разреши|измени|"
    r"ты|тебе|тебя|твой|твоя|твою|твои|твоё)\b",
    re.IGNORECASE,
)


def _literal_strings(name: str) -> list[str]:
    tree = ast.parse((ROOT / name).read_text(encoding="utf-8"))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


@pytest.mark.parametrize("name", ["gd_hotkeys_ui.py", "gd_rules_ui.py", "gd_modes_ui.py",
                                  "gd_session_ui.py", "gd_autoprofiles.py", "gd_utils_ui.py",
                                  "gd_changes.py", "gd_devices.py", "gd_palette.py"])
def test_visible_strings_use_formal_address(name):
    bad = [text for text in _literal_strings(name) if INFORMAL_ADDRESS.search(text)]
    assert not bad, f"{name}: остались обращения на «ты»: {bad[:3]}"


def test_specific_formal_strings_are_present():
    hotkeys = "\n".join(_literal_strings("gd_hotkeys_ui.py"))
    rules = "\n".join(_literal_strings("gd_rules_ui.py"))

    assert "Сочетание убрано — не забудьте сохранить." in hotkeys
    assert "Вернул умолчания — нажмите «Сохранить и применить»." in hotkeys
    assert "Правил пока нет — нажмите «Добавить…»" in rules


def _host(save_result):
    return NS(
        config={"settings": {"hotkeys": {
            "next_preset": "page up",
            "reset": "ctrl+alt+z",
        }}},
        save_settings=Mock(return_value=save_result),
        reload_hotkeys=Mock(),
    )


def test_hotkeys_save_false_rolls_back_and_reports_error():
    host = _host(False)
    panel = ui.HotkeysPanel(config=host.config, save_fn=host.save_settings,
                            apply_fn=host.reload_hotkeys)
    before = copy.deepcopy(host.config)
    panel._fields["reset"].setText("ctrl+alt+k")

    panel._save()

    host.save_settings.assert_called_once_with()
    host.reload_hotkeys.assert_not_called()
    assert host.config == before
    status = panel.lbl_status.text()
    assert "не сохранены" in status
    assert "Сохранено" not in status


def test_hotkeys_save_exception_rolls_back_and_reports_error():
    host = _host(False)
    host.save_settings.side_effect = OSError("disk full")
    panel = ui.HotkeysPanel(config=host.config, save_fn=host.save_settings,
                            apply_fn=host.reload_hotkeys)
    before = copy.deepcopy(host.config)
    panel._fields["reset"].setText("ctrl+alt+k")

    panel._save()

    host.reload_hotkeys.assert_not_called()
    assert host.config == before
    status = panel.lbl_status.text()
    assert "Не удалось сохранить настройки" in status
    assert "disk full" in status
    assert "Сохранено" not in status


def test_hotkeys_save_false_without_previous_hotkeys_removes_key():
    host = NS(config={"settings": {}}, save_settings=Mock(return_value=False),
              reload_hotkeys=Mock())
    panel = ui.HotkeysPanel(config=host.config, save_fn=host.save_settings,
                            apply_fn=host.reload_hotkeys)
    before = copy.deepcopy(host.config)

    panel._save()

    assert host.config == before
    assert "hotkeys" not in host.config["settings"]
    host.reload_hotkeys.assert_not_called()


def test_hotkeys_save_true_persists_values_and_reloads():
    host = _host(True)
    panel = ui.HotkeysPanel(config=host.config, save_fn=host.save_settings,
                            apply_fn=host.reload_hotkeys)
    panel._fields["reset"].setText("ctrl+alt+k")

    panel._save()

    assert host.config["settings"]["hotkeys"]["reset"] == "ctrl+alt+k"
    host.reload_hotkeys.assert_called_once_with()
    assert "Сохранено" in panel.lbl_status.text()
