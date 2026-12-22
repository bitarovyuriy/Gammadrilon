# -*- coding: utf-8 -*-
"""Матрица проверки главного экрана: сохранённая раскладка × окно × темы × 150%.

Запускать отдельным процессом: QT_QPA_PLATFORM=offscreen, QT_SCALE_FACTOR=1.5.
Ничего в профиль пользователя не пишет: копия реальной раскладки читается и
рендерится с подменённым путём dashboard.json во временной папке.
"""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import main as _gd_main  # noqa: E402,F401 — QT_PLUGIN_PATH

from PyQt5.QtCore import QPoint, QRect  # noqa: E402
from PyQt5.QtWidgets import QApplication, QPushButton  # noqa: E402

import gd_dashboard as model  # noqa: E402
import gd_dashboard_ui as ui  # noqa: E402
import gd_theme as th  # noqa: E402


def _all_tiles_short_layout():
    layout = model.default_layout()
    for tile_id in model.CATALOG:
        if tile_id not in model.tile_ids(layout):
            layout = model.add_tile(layout, tile_id)
    for row in layout.get("rows", []):
        row["h"] = "S"
    return model.normalize(layout)


def _button_outside(button: QPushButton, tile) -> str | None:
    if not button.isVisible() or button.width() <= 0 or button.height() <= 0:
        return None
    top_left = button.mapTo(tile, QPoint(0, 0))
    rect = QRect(top_left, button.size())
    if not tile.rect().adjusted(-1, -1, 1, 1).contains(rect):
        return (f"{button.text()!r} {rect.left()},{rect.top()} "
                f"{rect.width()}x{rect.height()} вне {tile.tile_id} "
                f"{tile.width()}x{tile.height()}")
    return None


def main() -> int:
    app = QApplication.instance() or QApplication([])

    actual_path = model.layout_path()
    saved = model.load_layout(actual_path)
    layouts = {
        "saved_user": saved,
        "all_tiles_short": _all_tiles_short_layout(),
    }
    tmp = Path(tempfile.mkdtemp(prefix="gd-dashboard-check-"))
    isolated_path = tmp / "dashboard.json"
    assert model.save_layout(saved, isolated_path)
    initial_bytes = isolated_path.read_bytes()
    model.layout_path = lambda: isolated_path
    ui.gd_metrics.start = lambda: None

    host = NS(config={"settings": {}, "presets": []})
    report = {
        "scale": os.environ.get("QT_SCALE_FACTOR", "1"),
        "user_layout_rows": len(saved.get("rows", [])),
        "checks": [],
        "violations": [],
    }

    for theme in ("dark", "light"):
        th.apply(theme)
        app.setStyleSheet(th.STYLESHEET)
        board = ui.DashboardWidget(host)
        board._timer.stop()
        board._on_tick = lambda: None
        board.show()
        app.processEvents()

        for name, layout in layouts.items():
            board.layout_model = copy.deepcopy(layout)
            board.editing = False
            board.reload()
            for width in (720, 1280):
                board.resize(width, 900)
                app.processEvents()
                for editing in (False, True):
                    board.set_edit(editing)
                    app.processEvents()
                    items = 0
                    for tile in board._tiles.values():
                        for button in tile.findChildren(QPushButton):
                            items += 1
                            problem = _button_outside(button, tile)
                            if problem:
                                report["violations"].append(
                                    f"{theme}/{name}/{width}/edit={editing}: {problem}")
                    report["checks"].append({
                        "theme": theme, "layout": name, "width": width,
                        "edit": editing, "buttons": items,
                        "rows": [w.height() for w in board._row_widgets],
                    })
                    # Выход из правки убирает ручки; для следующей итерации
                    # вернём обычное состояние до смены ширины.
                    if editing:
                        board.set_edit(False)
                        app.processEvents()
        board.close()
        board.deleteLater()
        app.processEvents()

    if isolated_path.read_bytes() != initial_bytes:
        report["violations"].append("dashboard.json изменён проверкой без правки")
    report["file_kept"] = isolated_path.read_bytes() == initial_bytes
    report["ok"] = not report["violations"]
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
