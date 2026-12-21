# -*- coding: utf-8 -*-
"""Проверка обновлений по GitHub Releases: по желанию, выключена по умолчанию.

Запрос уходит на ``api.github.com`` и не несёт ничего, кроме самого запроса: ни
версии приложения, ни идентификаторов, ни счётчиков. GitHub при этом видит IP —
поэтому галочка выключена, пока человек не поставит её сам («Утилиты» →
«Обновления»). Обещание «без облака и телеметрии» это не нарушает: без галочки
модуль не вызывается вообще.

Модуль ничего не знает про Qt: результат — обычный dict, пригодный и для
фонового вызова (:func:`gd_bg.submit`), и для теста.
"""
from __future__ import annotations

import html
import http.client
import json
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

import gd_i18n as i18n
import gd_net

#: канонический адрес: ссылки bonzeros/... ведут сюда же (старый аккаунт,
#: GitHub редиректит), но проверять версию лучше по текущему имени.
REPO = "bitarovyuriy/Gammadrilon"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
PAGE_URL = f"https://github.com/{REPO}/releases/latest"

#: ждать дольше смысла нет: проверка не срочная, а окно не должно «висеть»
TIMEOUT = 8.0

#: тихая проверка при запуске ходит в сеть не чаще раза в сутки: релизы выходят
#: реже, а лишние запросы к api.github.com человек не просил
CHECK_INTERVAL = 24 * 60 * 60


def due(last_check, now: float | None = None) -> bool:
    """Пора ли проверять снова: пустая или старая метка — да, свежая — нет.

    Непонятная метка (текст, ноль, отрицательное) считается отсутствием
    проверки: лучше лишний раз спросить сеть, чем молчать из-за битой настройки.
    """
    if now is None:
        now = time.time()
    if not isinstance(last_check, (int, float)) or last_check <= 0:
        return True
    return (now - last_check) >= CHECK_INTERVAL


def stamp(now: float | None = None) -> float:
    """Отметка «проверено в» для настроек — одна точка правды для формата."""
    return float(time.time() if now is None else now)


def parse_version(text: str) -> tuple[int, ...]:
    """«v3.10.2» → ``(3, 10, 2)``; непонятная строка («nightly», «») → ``()``.

    Сравнение кортежей даёт правильный порядок для 3.10 > 3.9 (в отличие от
    сравнения строк). Пустой кортеж означает «не разобрал» — такой тег всегда
    считается не новее установленного, чтобы не пугать ложным «есть обновление».
    """
    digits: list[int] = []
    for part in str(text or "").strip().lstrip("vV").split("."):
        num = ""
        for ch in part:
            if ch.isdigit():
                num += ch
            else:
                break
        digits.append(int(num) if num else 0)
    return tuple(digits) if any(digits) else ()


def _normalize_version(parts: tuple[int, ...]) -> tuple[int, ...]:
    """Убрать хвостовые нули: 3.1.0 и 3.1 — одна и та же версия."""
    while parts and parts[-1] == 0:
        parts = parts[:-1]
    return parts


def is_newer(latest: str, current: str) -> bool:
    """Строго новее: ``(3, 2) > (3, 1)``; равные — нет; непонятный тег — нет."""
    parsed = parse_version(latest)
    if not parsed:
        return False
    return (_normalize_version(parsed)
            > _normalize_version(parse_version(current)))


_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MD_REF_LINK_RE = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")


def _clean_markdown_line(raw: str) -> str:
    """Убрать markdown-разметку строки, оставив читаемый текст."""
    line = raw.strip()
    if not line or line.startswith("<!--"):
        return ""
    if re.match(r"^(?:\*\*)?Full Changelog\b", line, re.IGNORECASE):
        return ""
    line = re.sub(r"<!--.*?-->", "", line).strip()
    if not line:
        return ""
    while True:
        stripped = re.sub(r"^(?:#{1,6}\s*|>\s*|[-*+]\s+|\d+[.)]\s+)", "", line).strip()
        if stripped == line:
            break
        line = stripped
    if not line or line in ("-", "*", "+", ">"):
        return ""
    line = _MD_IMAGE_RE.sub(r"\1", line)
    line = _MD_LINK_RE.sub(r"\1", line)
    line = _MD_REF_LINK_RE.sub(r"\1", line)
    line = line.replace("`", "")
    line = line.replace("**", "").replace("__", "").replace("~~", "")
    line = line.replace("*", "")
    line = re.sub(r"(?<!\w)_([^_]+)_(?!\w)", r"\1", line)
    return " ".join(line.split())


def release_notes(info: dict | None, limit: int = 600) -> str:
    """Короткое «что нового» из описания релиза.

    GitHub отдаёт markdown целиком, включая заголовки и ссылки — в окне
    подтверждения это простыня. Обрезаем по границе строки и убираем
    служебные символы разметки, оставляя текст.
    """
    body = str((info or {}).get("body") or "").strip()
    if not body:
        return ""
    lines = []
    for raw in body.splitlines():
        line = _clean_markdown_line(raw)
        if line:
            lines.append(line)
    text = "\n".join(lines)
    if len(text) > limit:
        cut = text[:limit]
        newline = cut.rfind("\n")
        text = cut[:newline] if newline > limit // 2 else cut
        text = text.rstrip() + "…"
    return text


def _safe_release_url(raw) -> str:
    """Ссылка на релиз только http/https и безопасная для вставки в HTML."""
    url = str(raw or "").strip()
    if not url:
        return PAGE_URL
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        return PAGE_URL
    try:
        parsed = urlparse(url)
    except ValueError:
        return PAGE_URL
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return PAGE_URL
    return html.escape(url, quote=True)


def fetch_latest(timeout: float = TIMEOUT) -> dict:
    """Последний релиз с GitHub. Никогда не бросает: ``{"ok": bool, ...}``.

    Успех: ``{"ok": True, "tag", "name", "url", "published"}``.
    Отказ: ``{"ok": False, "error"}`` — текст готов для человека (его показывают
    в карточке «Обновления» и в тосте), а не для лога.
    """
    request = urllib.request.Request(
        API_URL,
        headers={
            # GitHub без User-Agent отвечает 403: представляемся честно
            "User-Agent": "Gammadrilon-update-check",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with gd_net.open_url(request, timeout=timeout) as response:
            raw_body = response.read()
        data = json.loads(raw_body.decode("utf-8", "replace"))
        if not isinstance(data, dict):
            return {"ok": False, "error": i18n.t(
                "GitHub вернул неожиданный ответ (ожидался JSON-объект)")}

        tag = str(data.get("tag_name") or "").strip()
        if not tag:
            return {"ok": False, "error": i18n.t("в ответе GitHub нет тега версии")}

        # Ассеты нужны автообновлению: имя, ссылка, размер и sha256 от GitHub.
        # Без них проверка умеет только открыть страницу релиза.
        assets = []
        raw_assets = data.get("assets")
        if not isinstance(raw_assets, list):
            raw_assets = []
        for raw in raw_assets:
            if not isinstance(raw, dict):
                continue
            name = str(raw.get("name") or "").strip()
            url = str(raw.get("browser_download_url") or "").strip()
            if not name or not url:
                continue
            try:
                size = int(raw.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            assets.append({
                "name": name,
                "url": url,
                "size": max(0, size),
                "digest": str(raw.get("digest") or "").strip(),
            })

        return {
            "ok": True,
            "tag": tag,
            "name": str(data.get("name") or tag),
            # описание релиза: показываем до обновления, а не после
            "body": release_notes({"body": data.get("body")}),
            "url": _safe_release_url(data.get("html_url")),
            "published": str(data.get("published_at") or "")[:10],
            "assets": assets,
        }
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": i18n.t("GitHub ответил {v0}", v0=exc.code)}
    except urllib.error.URLError as exc:
        return {"ok": False, "error": i18n.t("нет связи: {v0}", v0=exc.reason)}
    except (OSError, ValueError, http.client.HTTPException) as exc:
        # таймаут, обрыв (IncompleteRead/BadStatusLine), неразобранный JSON
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    except Exception as exc:  # noqa: BLE001 — контракт: наружу не бросать
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
