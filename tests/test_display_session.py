"""Контроллеры дисплея с подменой только граничных вызовов ОС."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import main
import gd_bg
import gd_dashboard_ui
import gd_winwatch


def test_exact_startup_ramp_is_not_synthesized_from_neutral_sliders():
    controller = main.GammaController()
    initial = tuple([min(i * 249 + k, 65535) for i in range(256)] for k in (3, 5, 7))
    writes = []
    controller.user32 = NS(GetDC=lambda _: 1, ReleaseDC=lambda *_: True)
    controller._read_from_hdc = lambda dc: writes[-1] if writes else initial
    controller._set_on_hdc = lambda dc, buf: writes.append(tuple(list(buf[n:n+256]) for n in (0, 256, 512))) or True
    assert controller.apply(1.17, 1.04)
    assert controller.apply(0.7, 0.9)
    assert writes[-1] != initial
    assert controller.restore_original()
    assert writes[-1] == initial and writes[-1] != controller.build_ramp(1, 1)
    controller._read_from_hdc = lambda dc: controller.build_ramp(1.2, 1.1)
    assert not controller.restore_original(), 'успех GDI без возврата LUT не подтверждает отключение'


def test_exit_restores_only_owned_displays_and_checks_the_result(monkeypatch):
    controller = main.GammaController()
    initial = controller.build_ramp(1.0, 0.94)
    outside = controller.build_ramp(0.82, 1.0)
    displays = {'first': initial, 'changed': initial, 'unknown': None}
    writes = []

    def write(dc, ramp):
        writes.append(dc)
        displays[dc] = (ramp[:256], ramp[256:512], ramp[512:])
        return True

    monkeypatch.setattr(controller, '_visit', lambda name, fn: fn(name))
    monkeypatch.setattr(controller, '_read_from_hdc', displays.get)
    monkeypatch.setattr(controller, '_set_on_hdc', write)
    for dc in displays:
        assert controller._apply_to(dc, dc, controller.ramp_array(*controller.build_ramp(1.17, 1.04)))
    displays['changed'] = outside
    writes.clear()
    assert not controller.restore_on_exit()
    assert writes == ['first'] and displays['first'] == initial and displays['changed'] == outside


def test_failed_preview_on_second_display_reverts_only_our_first_write(monkeypatch):
    import gd_changes

    controller = main.GammaController()
    original = controller.build_ramp(.95, .97)
    manual = controller.build_ramp(1.17, 1.04)
    outside = controller.build_ramp(.83, 1.03)
    screens = dict.fromkeys(("left", "right"), original)
    monkeypatch.setattr(controller, "_visit", lambda name, fn: fn(name))
    monkeypatch.setattr(controller, "_read_from_hdc", screens.get)

    def write(dc, ramp):
        screens[dc] = (ramp[:256], ramp[256:512], ramp[512:])
        return True

    monkeypatch.setattr(controller, "_set_on_hdc", write)
    for dc in screens:
        assert controller._apply_to(dc, dc, controller.ramp_array(*manual))

    def partial(dc, ramp):
        if dc == "right":
            screens[dc] = outside
            return False
        return write(dc, ramp)

    monkeypatch.setattr(controller, "_set_on_hdc", partial)
    result = gd_changes.change(gd_changes.Devices(gamma=controller), {"gamma": (.75, .9, 1, 4200, 0)})
    assert not result.ok
    assert screens == {"left": manual, "right": outside}
    assert not controller.restore_on_exit()
    assert screens == {"left": original, "right": outside}


def test_missing_original_is_not_claimed_or_replaced():
    c = main.GammaController()
    c.user32 = NS(GetDC=lambda _: 1, ReleaseDC=lambda *_: True)
    c._read_from_hdc = lambda dc: None
    c._set_on_hdc = Mock(return_value=True)
    assert c.apply(1.11, 1.01)
    assert not c.restore_original()
    assert c._set_on_hdc.call_count == 1


def test_gamma_commit_only_on_success_and_bypass_disarms_watchdog(monkeypatch):
    jobs = []
    monkeypatch.setattr(gd_bg, 'submit', lambda fn, done, **k: jobs.append((fn, done)))
    class Host:
        apply_values = main.MainWindow.apply_values
        _submit_gamma = main.MainWindow._submit_gamma
        _gamma_done = main.MainWindow._gamma_done
        _gamma_pending = None
        _gamma_applied_values = (1.17, 1.04, 1, 6500, 0)
        _gamma_applied_ok = True
        _gamma_failure_status = lambda self: 'failed'  # noqa: E731
    w = Host()
    w.gamma_controller = NS(apply=Mock(return_value=False), restore_original=Mock(return_value=True))
    w.gamma_animation_timer = Mock()
    w.gamma_animation_timer.isActive.return_value = False
    w.shadow_strength = lambda: 0
    w.set_status = Mock()
    w._save_config = Mock()
    w.config = {'settings': {'current': {'brightness': 1.17}}}
    w.apply_values(1.4, 1, 1, 6500)
    assert w.config['settings']['current']['brightness'] == 1.17
    fn, done = jobs.pop()
    done(fn())
    assert w._gamma_applied_values[0] == 1.17 and not w._gamma_applied_ok
    assert w.config['settings']['current']['brightness'] == 1.17
    main.MainWindow.bypass_gamma(w)
    fn, done = jobs.pop()
    done(fn())
    assert w._gamma_bypassed
    main.MainWindow.gamma_watch_tick(w)
    assert not jobs
    w.gamma_controller.apply.return_value = True
    w.apply_values(1.05, 1, 1, 6500)
    fn, done = jobs.pop()
    done(fn())
    assert w.config['settings']['current']['brightness'] == 1.05 and not w._gamma_bypassed


def test_unreadable_final_gamma_is_not_saved_or_reported_as_confirmed(monkeypatch):
    from gd_gamma_ui import GammaRequest

    monkeypatch.setattr(gd_bg, 'submit', lambda fn, done, **kw: done(fn()))
    saved = {'brightness': 1.17}
    finished = Mock()
    host = NS(_gamma_pending=GammaRequest((1.3, 1, 1, 6500, 0), save=True, finished=finished),
              gamma_controller=NS(apply=lambda *args: True, snapshot=lambda: None),
              config={'settings': {'current': saved}}, _save_config=Mock(), set_status=Mock(),
              _gamma_failure_status=lambda: 'not confirmed')
    host._submit_gamma = main.MainWindow._submit_gamma.__get__(host)
    host._gamma_done = main.MainWindow._gamma_done.__get__(host)
    host._submit_gamma()
    finished.assert_called_once_with(False)
    assert not host._gamma_applied_ok and not host._save_config.called
    assert host.config['settings']['current'] is saved


def test_pending_color_waits_for_slow_frequency_switch(monkeypatch):
    submit = Mock()
    monkeypatch.setattr(gd_bg, 'submit', submit)
    host = NS(_hz_busy=True, _gamma_busy=False, _gamma_pending=object(), gamma_controller=Mock(),
              _gamma_done=Mock(), _auto_hz_pending=False, _start_hz_probe=Mock(), hz_apply_button=Mock(),
              is_quitting=False, _gamma_applied_values=(1.17, 1.04, .9, 6200, 9),
              _gamma_applied_ok=True, gamma_animation_timer=NS(isActive=lambda: False))
    host._submit_gamma = main.MainWindow._submit_gamma.__get__(host)
    from gd_gamma_ui import GammaRequest
    request = host._gamma_pending = GammaRequest(host._gamma_applied_values)
    host._submit_gamma()
    assert not submit.called and host._gamma_pending is request
    main.MainWindow._finish_hz_operation(host)
    assert submit.call_count == 1 and host._gamma_active is request


def test_game_restores_manual_color_shadow_ddc_and_does_not_save(monkeypatch):
    presets = [{'id': 'p0', 'name': 'Normal'}, {'id': 'p1', 'name': 'play', 'ddc': 82}]
    cfg = {'presets': presets, 'settings': {'auto_profiles': [{'exe': 'x.exe', 'preset': 1}]}}
    old = (1.17, 1.04, 0.9, 6200, 9)
    w = NS(config=cfg, _auto_prev_index=None, _auto_prev_hz=None, is_quitting=False, _hz_busy=False,
           _fg_pid=1234, _ddc_last_ok=37, _ddc_pending=37, _ddc_monitor=object(), ddc_slider=Mock(),
           gamma_animation_timer=Mock(), _ddc_timer=Mock(), current_preset_index=0,
           _gamma_applied_ok=True, _gamma_applied_values=old, _auto_profiles=lambda: cfg['settings']['auto_profiles'],
           preset_combo=Mock(), values_from_ui=lambda: old[:4], shadow_strength=lambda: old[4],
           set_ui_values=Mock(), set_value_text=Mock(), ddc_value=Mock(), apply_preset_by_index=Mock())
    monkeypatch.setattr(gd_winwatch, 'process_path', lambda pid: 'x.exe' if pid == 1234 else 'shell.exe')
    main.MainWindow._auto_profile_tick(w)
    w.apply_preset_by_index.assert_called_once_with(1, auto=True)
    w._ddc_pending = w._ddc_last_ok = 82
    w._gamma_applied_values = (1.35, 1.05, 1, 6500, 0)
    w.current_preset_index = 1
    w._fg_pid = 2000
    main.MainWindow._auto_profile_tick(w)
    assert w.set_ui_values.call_args.args == old[:4]
    assert w.set_ui_values.call_args.kwargs['shadow'] == old[4]
    assert not w.set_ui_values.call_args.kwargs['save']
    assert w._ddc_pending == 37 and w._ddc_timer.start.called
    assert w._auto_prev_index is None and w.current_preset_index == 0


def test_tile_uses_confirmed_brightness_or_unknown_and_not_saved_value():
    host = NS(config={'settings': {'current': {'brightness': 1.17}}}, current_preset_index=1,
              _gamma_applied_ok=True, _gamma_applied_values=(1.35, 1.05, 1, 6500, 0))
    tile = NS(host=host, value=Mock(), line=Mock(), _sync_checked=Mock(), _applied_line=lambda *args: '')
    gd_dashboard_ui.GammaTile.update_metrics(tile, {})
    assert '1.35' in tile.value.setText.call_args.args[0]
    host._gamma_applied_ok = False
    gd_dashboard_ui.GammaTile.update_metrics(tile, {})
    assert '1.17' not in tile.value.setText.call_args.args[0] and '1.35' not in tile.value.setText.call_args.args[0]
    tile._sync_checked.assert_called_with(-1)
