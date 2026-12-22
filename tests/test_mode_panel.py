"""Клики по настоящим кнопкам PyQt, без устройств и системных профилей."""
from copy import deepcopy
import os
from types import SimpleNamespace as NS
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import main  # noqa: E402
import gd_i18n as i18n  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

_APP = None


def make_panel():
    global _APP
    from gd_modes_ui import ModePanel
    _APP = QApplication.instance() or QApplication([])
    host = NS(config=deepcopy(main.DEFAULT_CONFIG), save_settings=Mock(return_value=True),
              set_status=Mock(), hz_combo=None, _auto_profile_tick=Mock(),
              changes=NS(mode=Mock(return_value=True), uid="normal", note="", preview=None),
              toggle_bypass=Mock(), _gamma_bypassed=False, _gamma_applied_ok=True)
    panel = ModePanel(host)
    return host, panel


def test_inline_editor_saves_custom_by_id_and_binds_an_app():
    import gd_modes
    h, panel = make_panel()
    panel.edit.click()
    editor = panel.editor
    assert not editor.isHidden()
    editor.name.setText("Кино")
    editor.color.setCurrentIndex(editor.color.findData("night"))
    editor.cpu.setCurrentIndex(editor.cpu.findData("eco"))
    editor.ddc.setValue(38)
    editor.apps.setText("Video.exe; Color.exe")
    editor.save.click()
    uid = gd_modes.for_app(h.config, "video.EXE")
    assert uid and uid == gd_modes.for_app(h.config, "color.exe")
    assert gd_modes.targets(h.config, uid)["ddc"] == 38
    assert gd_modes.targets(h.config, uid)["gamma"][0] == 0.75
    assert h.save_settings.call_count == 1 and not h.changes.mode.called
    assert panel.custom.findData(uid) > 0
    panel.custom.activated[int].emit(panel.custom.findData(uid))
    h.changes.mode.assert_called_once_with(uid)
    panel.buttons["eco"].click()
    h.changes.mode.assert_called_with("eco")
    panel.back.click()
    h.changes.mode.assert_called_with("normal")
    panel.bypass.click()
    h.toggle_bypass.assert_called_once()


def test_preview_is_not_a_persistent_edit_and_failed_save_is_atomic():
    h, panel = make_panel()
    panel.edit.click()
    editor = panel.editor
    editor.color.setCurrentIndex(editor.color.findData("@original"))
    editor.name.setText("Тест")
    editor.preview.click()
    assert h.changes.mode.call_args.kwargs["preview"]
    assert h.changes.mode.call_args.kwargs["draft"]["gamma"] == "@original"
    assert not h.save_settings.called
    editor.apps.setText("../bad.exe")
    editor.save.click()
    assert not h.save_settings.called
    editor.apps.setText("ok.exe")
    h.save_settings.return_value = False
    editor.save.click()
    assert h.save_settings.called and h.config["settings"]["modes"] == []
    assert h.config["settings"]["mode_apps"] == []


def test_binding_builtin_does_not_duplicate_modes_or_steal_another_binding():
    import gd_modes
    h, panel = make_panel()
    panel.edit.click()
    editor = panel.editor
    editor.select.setCurrentIndex(editor.select.findData("edit"))
    editor.apps.setText("Premiere.exe")
    editor.save.click()
    assert gd_modes.for_app(h.config, "premiere.exe") == "edit"
    assert h.config["settings"]["modes"] == []
    editor.select.setCurrentIndex(editor.select.findData("game"))
    editor.apps.setText("premiere.exe")
    editor.save.click()
    assert gd_modes.for_app(h.config, "premiere.exe") == "edit"
    assert h.save_settings.call_count == 1


def test_mode_panel_shows_summary_note_not_old_template():
    h, panel = make_panel()
    note = "Монтаж: применено: CPU, Гамма; не применено: GPU — нужны права администратора"
    h.changes = NS(mode=Mock(return_value=True), uid="normal", note=note, preview=None)
    panel.refresh()
    assert panel.note.text() == note


def test_mode_panel_shows_who_enabled_the_mode():
    h, panel = make_panel()
    h.changes = NS(mode=Mock(return_value=True), uid="game", note="", preview=None,
                   active_source=lambda: "Автопрофиль: cs2.exe")
    panel.refresh()
    assert panel.source.text() == i18n.t("Включил: {v0}", v0="Автопрофиль: cs2.exe")

    h.changes = NS(mode=Mock(return_value=True), uid="normal", note="", preview=None,
                   active_source=lambda: "")
    panel.refresh()
    assert panel.source.text() == ""


def test_filled_editor_keeps_visible_field_names_and_translation():
    host, panel = make_panel()
    panel.edit.click()
    editor = panel.editor
    editor.name.setText("Cut")
    editor.apps.setText("cut.exe")
    grid = editor.layout()
    for field in (editor.select, editor.name, editor.apps):
        label = editor._field_labels[field]
        assert label.text() and label.buddy() is field and grid.indexOf(label) >= 0
    assert editor.apps.text() == "cut.exe" and editor.name.text() == "Cut"
