# -*- coding: utf-8 -*-
"""М1 ревью 3.6.3: три строки ошибок GPU имеют английский перевод."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gd_i18n as i18n  # noqa: E402

GPU_ERRORS = [
    ("Видеокарта не ответила: профиль не применён.",
     "GPU did not respond: profile not applied."),
    ("Драйвер не сообщил границы лимита: профиль не применён.",
     "The driver reported no power limits: profile not applied."),
    ("Профиль не применён: видеокарта не ответила.",
     "Profile not applied: GPU did not respond."),
]


@pytest.mark.parametrize("ru,en", GPU_ERRORS)
def test_gpu_profile_error_is_translated_to_english(ru, en):
    previous = i18n.current()
    try:
        i18n.set_language("en")
        assert i18n.t(ru) == en
        assert i18n.t(ru) != ru
    finally:
        i18n.set_language(previous)
