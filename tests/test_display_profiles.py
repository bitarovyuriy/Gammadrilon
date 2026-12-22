"""Приёмка импорта через настоящий обработчик окна, без обращения к дисплею."""
import copy
import json
from types import SimpleNamespace

import pytest

import gd_journal
import gd_profiles
import gd_rules
import main


@pytest.fixture
def profile(monkeypatch, tmp_path):
    p = tmp_path / 'presets.json'
    p.write_text(json.dumps(main.DEFAULT_CONFIG), encoding='utf-8')
    monkeypatch.setattr(main.gd_paths, 'migrate_legacy_config', lambda: None)
    monkeypatch.setattr(main, 'config_path', lambda: p)
    monkeypatch.setattr(gd_journal, 'record', lambda *a, **k: {})
    monkeypatch.setattr(gd_rules, 'rules_path', lambda: tmp_path / 'rules.json')
    return p, SimpleNamespace(config=copy.deepcopy(main.DEFAULT_CONFIG),
                              _sanitize_presets=main.MainWindow._sanitize_presets)


@pytest.mark.parametrize('bad', [[None], [True], 'oops', [{'exe': [], 'preset': 1}],
                                  [{'exe': 'a.exe', 'preset': True}], [{'exe': 'a.exe', 'preset': 1, 'hz': []}]])
def test_transfer_invalid_auto_is_rejected_before_backup_or_rule_write(profile, bad):
    p, w = profile
    original = p.read_bytes()
    payload = {'app': gd_profiles.APP_TAG, 'format': gd_profiles.FORMAT_VERSION,
               'settings': {'settings': {'auto_profiles': bad}}, 'rules': []}
    transfer = p.with_name('import.json')
    transfer.write_text(json.dumps(payload), encoding='utf-8')
    ok, note = gd_profiles.import_all(transfer, apply_settings=lambda cfg: main.MainWindow.import_app_settings(w, cfg))
    assert not ok and 'auto_profiles' in note
    assert p.read_bytes() == original and w.config == main.DEFAULT_CONFIG
    assert not gd_rules.rules_path().exists()
    assert not p.with_name('presets.before-import.json').exists()


def test_transfer_with_invalid_unicode_is_refused_before_any_backup(profile):
    p, w = profile
    original = p.read_bytes()
    incoming = {'presets': [{'name': '\udfff'}]}
    ok, note = main.MainWindow.import_app_settings(w, incoming)
    assert not ok and note
    assert p.read_bytes() == original and w.config == main.DEFAULT_CONFIG
    assert not p.with_name('presets.before-import.json').exists()


def test_dirty_disk_keeps_good_bindings_on_restart(profile):
    p, w = profile
    w.config['settings']['auto_profiles'] = [None, {'exe': 'x.exe', 'preset': 1}, {'exe': {}, 'preset': 2}]
    w.config['settings']['current']['temperature'] = float('inf')
    p.write_text(json.dumps(w.config), encoding='utf-8')
    clean = main.load_config()
    assert [r['exe'] for r in clean['settings']['auto_profiles']] == ['x.exe']
    assert clean['settings']['current']['temperature'] == 6500
    assert main.load_config() == clean


def test_old_auto_and_rules_follow_id_after_deletion(profile):
    p, w = profile
    for preset in w.config['presets']:
        preset.pop('id', None)
    w.config['settings']['auto_profiles'] = [{'exe': 'game.exe', 'preset': 1}]
    p.write_text(json.dumps(w.config), encoding='utf-8')
    cfg = main.load_config()
    ids = [row['id'] for row in cfg['presets']]
    assert len(set(ids)) == 3
    assert ids == [row['id'] for row in main.load_config()['presets']]
    action = {'kind': 'gamma_preset', 'preset': 1}
    assert gd_rules.save_rules([{'trigger': {'type': 'schedule'}, 'action': action}])
    assert gd_rules.bind_presets(cfg['presets'])
    auto = cfg['settings']['auto_profiles'][0]
    saved = gd_rules.load_rules()[0]['action']
    assert auto['preset_id'] == saved['preset_id'] == ids[1]
    del cfg['presets'][0]
    for link in (auto, saved):
        assert main.gd_presets.resolve(cfg['presets'], link) == 0
    applied = []
    host = SimpleNamespace(config=cfg, apply_preset_by_index=lambda index, **kw: applied.append(index),
                           _report_failure=lambda *a: None)
    main.MainWindow._run_rule_action(host, {'action': saved})
    assert applied == [0]
    del cfg['presets'][0]
    main.MainWindow._run_rule_action(host, {'action': saved})
    assert applied == [0], 'не подменять удалённый пресет соседом'


def test_transfer_ids_round_trip_and_duplicate_id_rejected(profile):
    p, w = profile
    data = {'presets': [{'name': 'work', 'id': 'p1'}, {'name': 'play', 'id': 'p2'}],
            'settings': {'auto_profiles': [{'exe': 'a.exe', 'preset_id': 'p2', 'hz': 120}]}}
    assert main.MainWindow.import_app_settings(w, data)[0]
    assert main.load_config()['presets'][1]['id'] == 'p2'
    data['presets'][0]['id'] = 'p2'
    before = p.read_bytes()
    assert not main.MainWindow.import_app_settings(w, data)[0]
    assert before == p.read_bytes()


def test_legacy_transfer_binds_rules_to_imported_presets_before_restart(profile):
    p, w = profile
    payload = {
        'app': gd_profiles.APP_TAG,
        'settings': {'presets': [{'name': 'work'}, {'name': 'play'}],
                     'settings': {'auto_profiles': [{'exe': 'a.exe', 'preset': 1}]}},
        'rules': [{'trigger': {'type': 'schedule'}, 'action': {'kind': 'gamma_preset', 'preset': 1}}],
    }
    transfer = p.with_name('import.json')
    transfer.write_text(json.dumps(payload), encoding='utf-8')
    ok, note = gd_profiles.import_all(transfer, apply_settings=lambda cfg: main.MainWindow.import_app_settings(w, cfg))
    assert ok, note
    uid = w.config['presets'][1]['id']
    assert uid == w.config['settings']['auto_profiles'][0]['preset_id']
    assert gd_rules.load_rules()[0]['action'] == {'kind': 'gamma_preset', 'preset_id': uid}
    assert uid == main.load_config()['presets'][1]['id']


def test_legacy_name_does_not_take_an_existing_id_later_in_the_list(profile):
    _, window = profile
    data = {'presets': [{'name': 'Normal'}, {'name': 'Работа', 'id': 'normal'}],
            'settings': {'auto_profiles': [{'exe': 'a.exe', 'preset_id': 'normal'},
                                           {'exe': 'b.exe', 'preset': 0}]}}
    assert main.MainWindow.import_app_settings(window, data)[0]
    cfg = main.load_config()
    presets = cfg['presets']
    names = [presets[main.gd_presets.resolve(presets, rule)]['name']
             for rule in cfg['settings']['auto_profiles']]
    assert names == ['Работа', 'Normal']
    assert presets[1]['id'] == 'normal' and presets[0]['id'] != 'normal'


def test_legacy_links_are_not_shifted_by_corrupt_preset(profile):
    p, w = profile
    w.config["presets"] = [None, {"name": "first"}, {"name": "second"}]
    w.config["settings"]["auto_profiles"] = [{"exe": "x.exe", "preset": 1}]
    p.write_text(json.dumps(w.config), encoding="utf-8")
    cfg = main.load_config()
    index = main.gd_presets.resolve(cfg["presets"], cfg["settings"]["auto_profiles"][0])
    assert index >= 0 and cfg["presets"][index]["name"] == "first"


def test_tile_resolves_id_even_if_old_button_fires_after_reorder():
    import gd_dashboard_ui
    applied = []
    items = [{"id": "night"}, {"id": "game"}]
    host = SimpleNamespace(apply_preset_by_index=applied.append)
    tile = SimpleNamespace(host=host, _presets=lambda: items, _index={"night": 1}, _sync_checked=lambda i: None)
    gd_dashboard_ui.GammaTile._pick(tile, "night")
    assert applied == [0]
    items.pop(0)
    gd_dashboard_ui.GammaTile._pick(tile, "night")
    assert applied == [0]


def test_bad_legacy_transfer_does_not_redirect_rules(profile):
    p, w = profile
    data = {"presets": [None, {"name": "one"}, {"name": "two"}],
            "settings": {"auto_profiles": [{"exe": "a.exe", "preset": 1}]}}
    assert main.MainWindow.import_app_settings(w, data)[0] is False
    assert json.loads(p.read_bytes()) == main.DEFAULT_CONFIG
