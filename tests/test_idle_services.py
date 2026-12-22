from types import SimpleNamespace

import gd_bg
import gd_journal
import gd_profiles
import gd_rules


def test_no_scans_until_an_enabled_process_rule_and_no_false_start(monkeypatch):
    scans = []
    running = {'game.exe'}
    monkeypatch.setattr(gd_rules, 'scan_processes', lambda: scans.append(True) or running.copy())
    monkeypatch.setattr(gd_rules, '_env_fresh', lambda: False)
    engine = gd_rules.RuleEngine()
    rule = {**gd_rules.new_rule(), 'trigger': {'type': 'process_start', 'process': 'game.exe'}}
    for _ in range(10):
        assert not engine.evaluate([])
        assert not engine.evaluate([{**rule, 'enabled': False}])
    assert not scans
    assert not engine.evaluate([rule])
    running.clear()
    assert not engine.evaluate([rule])
    running.add('game.exe')
    assert [r for r, _ in engine.evaluate([rule])] == [rule]
    engine.evaluate([])
    assert not engine.evaluate([rule])


def test_unfinished_process_trigger_does_not_request_any_background_scan(monkeypatch):
    scans = []
    monkeypatch.setattr(gd_rules, 'scan_processes', lambda: scans.append(True) or set())
    monkeypatch.setattr(gd_rules, '_env_fresh', lambda: False)
    engine = gd_rules.RuleEngine()
    rule = gd_rules.new_rule()
    rule['condition'] = {'load_below': 50}
    for process in ('', '  ', None):
        rule['trigger']['process'] = process
        assert not engine.evaluate([rule])
        assert not scans and not gd_rules.env_need([rule])


def test_memory_poll_runs_without_page_and_never_requests_uac(monkeypatch):
    import gd_autoclean

    cfg = {'enabled': True, 'standby_mb': 256, 'free_mb': 256}
    monkeypatch.setattr(gd_profiles, '_read_autoclean', lambda: cfg.copy())
    writes, events, timer = [], [], []
    fake = SimpleNamespace(start=lambda: timer.append(True), stop=lambda: timer.append(False))
    monkeypatch.setattr(gd_bg, 'periodic', lambda *a: fake)
    monkeypatch.setattr(gd_journal, 'record', lambda *a, **kw: events.append(kw))
    client = SimpleNamespace(call_existing=lambda cmd: writes.append(cmd) or {'ok': True})
    owner = SimpleNamespace(_rule_client=lambda: client, _utils_page=None, is_quitting=False)
    service = gd_autoclean.AutoClean(owner)
    assert timer[-1]
    sample = {'Standby': 2000 * 2**20, 'Free': 50 * 2**20}
    monkeypatch.setattr(gd_autoclean, 'sample', lambda: sample)
    monkeypatch.setattr(gd_bg, 'submit', lambda fn, cb, **k: cb(fn()))
    service.done(service.poll())
    service.done(service.poll())
    assert writes == [{'cmd': 'purge_standby'}] and len(events) == 1
    service.next_try = 0
    sample['Free'] = None
    service.done(service.poll())
    assert len(writes) == 1
    sample['Free'] = 0
    stale = service.poll()
    cfg['enabled'] = False
    service.reload()
    assert not timer[-1]
    service.done(stale)
    assert len(writes) == 1
