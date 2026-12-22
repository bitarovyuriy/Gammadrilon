# -*- coding: utf-8 -*-
"""Автообновление портативной сборки: скачать, проверить, заменить, откатить.

Обновление заменяет только ``Gammadrilon.exe`` и ``_internal`` (или один exe в
onefile-сборке). Настройки, журнал, правила и state-файлы остаются на
месте — даже если что-то пойдёт не так.

Запущенный exe нельзя заменить на Windows. Поэтому приложение скачивает и
распаковывает обновление во временную папку, пишет маленький PowerShell-helper
и выходит. Helper ждёт смерти процесса, делает резервные копии, подменяет
файлы, запускает новую версию и откатывается, если она упала на старте.

Модуль не знает про Qt: его можно звать из фонового потока и тестировать без
окна.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from http.client import HTTPException
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

import gd_i18n as i18n
import gd_net
import gd_paths

APP_EXE = "Gammadrilon.exe"
CONFIG_BACKUP = "presets.before-update.json"
INTERNAL = "_internal"
BACKUP_INTERNAL = "_internal.old"
BACKUP_SUFFIX = ".old"
LOG_NAME = "Gammadrilon-update.log"

#: сколько ждать выхода приложения перед заменой файлов
WAIT_SECONDS = 90

#: сколько проверять, что helper не упал сразу после запуска
HELPER_START_GRACE = 0.6
HELPER_POLL_INTERVAL = 0.05

#: хосты, которым разрешено отдавать файл обновления
ALLOWED_ASSET_HOSTS = (
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
)


class UpdateError(Exception):
    """Ошибка, текст которой можно показать человеку как есть."""


# --- окружение -------------------------------------------------------------

def app_root() -> Path:
    """Папка приложения: рядом с exe в сборке, папка проекта из исходников."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def install_mode(root: Path | None = None) -> str:
    """``onedir`` / ``onefile`` / ``dev`` — от этого зависит способ замены."""
    frozen = bool(getattr(sys, "frozen", False))
    if not frozen and root is None:
        return "dev"
    base = Path(root) if root is not None else app_root()
    return "onedir" if (base / INTERNAL).is_dir() else "onefile"


def exe_name() -> str:
    """Имя запущенного exe: пользователь мог переименовать файл."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).name
    return APP_EXE


# --- выбор файла релиза ----------------------------------------------------

def asset_for(mode: str, assets) -> dict | None:
    """Выбрать из ассетов релиза тот, которым обновляется эта сборка.

    Стабильные имена (``Gammadrilon-portable.zip`` / ``Gammadrilon.exe``)
    важнее версионированных: их проще прикреплять к каждому релизу.
    """
    if not isinstance(assets, list):
        return None

    clean = []
    for item in assets:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        url = str(item.get("url") or "").strip()
        if not name or not url.lower().startswith("https://"):
            continue
        clean.append(dict(item, name=name, url=url))

    if mode == "onefile":
        ordered = ("gammadrilon.exe",)
        # установщик — не новый exe: замена программы файлом Setup превратила
        # бы приложение в установщик, поэтому «setup»/«install» отбрасываем
        candidates = [a for a in clean if a["name"].lower().endswith(".exe")
                      and a["name"].lower().startswith("gammadrilon")
                      and "setup" not in a["name"].lower()
                      and "install" not in a["name"].lower()]
    elif mode == "onedir":
        ordered = ("gammadrilon-portable.zip", "gammadrilon.zip")
        candidates = [a for a in clean if a["name"].lower().endswith(".zip")]
    else:
        return None

    for wanted in ordered:
        for item in candidates:
            if item["name"].lower() == wanted:
                return item
    # версионированный вариант: Gammadrilon-v3.4-portable.zip
    for item in candidates:
        lower = item["name"].lower()
        if mode == "onedir" and lower.endswith("-portable.zip"):
            return item
    return candidates[0] if candidates else None


def safe_asset_name(raw) -> str:
    """Проверить имя ассета из сетевого JSON и вернуть безопасное basename.

    Имя не должно быть пустым, содержать путь, ``..``, букву диска или
    управляющие символы: оно используется как имя файла в рабочей папке.
    """
    name = str(raw or "").strip()
    if not name or name in (".", ".."):
        raise UpdateError(i18n.t("Недопустимое имя файла обновления."))
    normalized = name.replace("\\", "/")
    if (normalized.startswith("/") or "/" in normalized or ":" in normalized
            or any(ord(ch) < 32 or ord(ch) == 0x7F for ch in name)
            or name.endswith((".", " "))):
        raise UpdateError(i18n.t("Недопустимое имя файла обновления: {v0}", v0=name))
    return name


def digest_hex(asset) -> str:
    """``sha256:...`` из GitHub API → строка hex. Пусто — проверять нечем."""
    raw = str((asset or {}).get("digest") or "").strip().lower()
    if raw.startswith("sha256:"):
        raw = raw[7:].strip()
    if len(raw) == 64 and all(ch in "0123456789abcdef" for ch in raw):
        return raw
    return ""


# --- скачивание и проверка -------------------------------------------------

def sha256_file(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_host(url: str) -> None:
    """Не ходить за обновлением на произвольный хост и только по https."""
    from urllib.parse import urlparse

    try:
        parsed = urlparse(url)
    except ValueError as exc:
        raise UpdateError(i18n.t("Неожиданный адрес обновления: {v0}", v0=url)) from exc
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https":
        raise UpdateError(i18n.t("Неожиданный адрес обновления: {v0}", v0=url))
    if host not in ALLOWED_ASSET_HOSTS:
        raise UpdateError(i18n.t("Неожиданный адрес обновления: {v0}", v0=host or url))


def download_asset(asset: dict, destination: Path, timeout: float = 30.0, *,
                   transfer=None) -> Path:
    """Скачать ассет GitHub в файл. Бросает UpdateError с понятным текстом."""
    url = str(asset.get("url") or "")
    if not url.lower().startswith("https://"):
        raise UpdateError(i18n.t("В релизе нет ссылки на файл обновления."))
    _check_host(url)

    request = urllib.request.Request(url, headers={
        "User-Agent": "Gammadrilon-auto-update",
        "Accept": "application/octet-stream",
    })
    expected = received = 0
    part = None

    def open_response():
        return gd_net.open_url(request, timeout=timeout)

    def on_headers(url, headers):
        nonlocal expected
        _check_host(url)
        expected = int(headers.get("Content-Length") or 0)

    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=destination.parent, prefix=f"{destination.name}.", suffix=".part", delete=False,
        ) as fh:
            part = Path(fh.name)

            def write(chunk):
                nonlocal received
                fh.write(chunk)
                received += len(chunk)

            if transfer is None:
                with open_response() as response:
                    on_headers(response.geturl(), response.headers)
                    for chunk in iter(lambda: response.read(256 * 1024), b""):
                        write(chunk)
            else:
                transfer(open_response, write, on_headers, 256 * 1024)

        if not received:
            raise UpdateError(i18n.t("скачался пустой файл"))
        if expected and received != expected:
            raise UpdateError(i18n.t("Файл скачался не целиком: {v0} из {v1} байт.",
                                     v0=received, v1=expected))
        size = int(asset.get("size") or 0)
        if size and received != size:
            raise UpdateError(i18n.t("Размер файла не совпал с релизом."))
        os.replace(part, destination)
    except InterruptedError:
        raise
    except urllib.error.HTTPError as exc:
        raise UpdateError(i18n.t("GitHub ответил {v0}", v0=exc.code)) from exc
    except urllib.error.URLError as exc:
        raise UpdateError(i18n.t("нет связи: {v0}", v0=exc.reason)) from exc
    except (OSError, HTTPException, ValueError) as exc:
        raise UpdateError(i18n.t("не удалось скачать файл: {v0}", v0=exc)) from exc
    finally:
        try:
            if part is not None:
                part.unlink(missing_ok=True)
        except OSError:
            pass
    return destination


def verify_digest(path, expected: str) -> None:
    if not expected:
        raise UpdateError(i18n.t(
            "В релизе нет контрольной суммы sha256 — автообновление отключено."))
    actual = sha256_file(path)
    if actual.lower() != expected.lower():
        raise UpdateError(i18n.t(
            "Контрольная сумма не совпала: файл повреждён или подменён."))


# --- распаковка ------------------------------------------------------------

def _members(zf: zipfile.ZipFile):
    """Проверить имена файлов zip: без абсолютных путей и ``..``."""
    checked = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        raw = info.filename.replace("\\", "/").strip()
        if not raw or raw.startswith("/") or (len(raw) > 1 and raw[1] == ":"):
            raise UpdateError(i18n.t("В архиве недопустимый путь: {v0}", v0=info.filename))
        parts = PurePosixPath(raw).parts
        if not parts or any(part in ("", ".", "..") for part in parts):
            raise UpdateError(i18n.t("В архиве недопустимый путь: {v0}", v0=info.filename))
        checked.append((info, parts))
    if not checked:
        raise UpdateError(i18n.t("Архив обновления пуст."))
    return checked


def extract_onedir(zip_path, destination: Path) -> Path:
    """Распаковать портативный zip, проверив структуру и защиту от zip-slip."""
    destination = Path(destination)
    try:
        with zipfile.ZipFile(zip_path) as zf:
            members = _members(zf)
            roots = {parts[0].lower() for _info, parts in members}
            if roots != {"gammadrilon"}:
                raise UpdateError(i18n.t(
                    "В архиве ожидалась папка Gammadrilon, а найдено: {v0}.",
                    v0=", ".join(sorted(roots))[:80]))
            files = {"/".join(parts).lower() for _info, parts in members}
            if "gammadrilon/gammadrilon.exe" not in files:
                raise UpdateError(i18n.t("В архиве нет Gammadrilon.exe."))
            if not any(name.startswith("gammadrilon/_internal/") for name in files):
                raise UpdateError(i18n.t("В архиве нет папки _internal."))
            destination.mkdir(parents=True, exist_ok=True)
            zf.extractall(destination, [info for info, _parts in members])
    except zipfile.BadZipFile as exc:
        raise UpdateError(i18n.t("Архив обновления повреждён.")) from exc

    root = destination / "Gammadrilon"
    if not (root / "Gammadrilon.exe").is_file():
        raise UpdateError(i18n.t("После распаковки не найден Gammadrilon.exe."))
    return root


def _read_build_info(path: Path) -> dict | None:
    """Прочитать build_info.json; битый/пустой — None (старый формат архива)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _check_pe(path: Path) -> None:
    try:
        with open(path, "rb") as fh:
            if fh.read(2) != b"MZ":
                raise UpdateError(i18n.t("Скачанный файл не похож на exe."))
    except OSError as exc:
        raise UpdateError(i18n.t("не удалось прочитать файл: {v0}", v0=exc)) from exc


# --- подготовка ------------------------------------------------------------

def _free_space(path: Path) -> int:
    try:
        return int(shutil.disk_usage(path).free)
    except OSError:
        return 0


def _copy_settings_backup(root: Path) -> Path | None:
    """Сохранить активный конфиг или последний доступный конфиг старой схемы."""
    active = gd_paths.config_path()
    candidates = (active,) if gd_paths.portable_enabled() else (active, *gd_paths.legacy_config_paths(root))
    source = next((path for path in candidates if path.is_file()), None)
    if source is None:
        return None
    backup = source.with_name(CONFIG_BACKUP)
    staged = None
    try:
        with source.open("rb") as original, tempfile.NamedTemporaryFile(
            mode="wb", dir=backup.parent, prefix=backup.name + ".", suffix=".tmp", delete=False,
        ) as destination:
            staged = Path(destination.name)
            shutil.copyfileobj(original, destination)
            destination.flush()
            os.fsync(destination.fileno())
        os.replace(staged, backup)
    except OSError as exc:
        raise UpdateError(i18n.t("Не удалось сохранить копию настроек: {v0}", v0=exc)) from exc
    finally:
        if staged is not None:
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                pass
    return backup


def cleanup_work_dir(plan_or_path) -> bool:
    """Удалить временную папку обновления, если она осталась после сбоя."""
    if isinstance(plan_or_path, dict):
        raw = plan_or_path.get("work_dir")
    else:
        raw = plan_or_path
    if not raw:
        return False
    try:
        path = Path(raw)
    except TypeError:
        return False
    if not path.name or path.name in (".", ".."):
        return False
    try:
        if path.resolve() == Path(path.resolve().anchor):
            return False
        if path.is_dir():
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()
    except OSError:
        shutil.rmtree(path, ignore_errors=True)
    return not path.exists()


def prepare_update(info: dict, mode: str | None = None, *,
                   root: Path | None = None, work_root: Path | None = None,
                   download=download_asset, before_stage=None) -> dict:
    """Скачать и подготовить обновление. Возврат — dict для GUI.

    Всё, что может упасть (сеть, диск, хэш, структура архива), превращается в
    ``{"ok": False, "error": "текст"}``: вызывающий не обязан ловить исключения.
    """
    work = None
    created_work = False
    successful = False
    try:
        if not isinstance(info, dict) or not info.get("ok"):
            raise UpdateError(i18n.t("Нет данных о новом релизе."))
        mode = mode or install_mode()
        if mode not in ("onedir", "onefile"):
            raise UpdateError(i18n.t("Автообновление работает только в собранной версии."))

        base = Path(root) if root is not None else app_root()
        asset = asset_for(mode, info.get("assets"))
        if asset is None:
            raise UpdateError(i18n.t(
                "В релизе нет файла для автообновления — скачайте вручную."))
        expected = digest_hex(asset)
        if not expected:
            raise UpdateError(i18n.t(
                "В релизе нет контрольной суммы sha256 — автообновление отключено."))

        filename = safe_asset_name(asset.get("name"))
        if work_root is None:
            work = Path(tempfile.mkdtemp(prefix="Gammadrilon-update-"))
            created_work = True
        else:
            work = Path(work_root)
            existed = work.exists()
            work.mkdir(parents=True, exist_ok=True)
            created_work = not existed

        asset_size = int(asset.get("size") or 0)
        free = _free_space(work)
        if free and asset_size and free < asset_size * 3 + 50 * 1024 * 1024:
            raise UpdateError(i18n.t(
                "Мало места на диске: нужно примерно {v0} МБ, свободно {v1} МБ.",
                v0=(asset_size * 3) // (1024 * 1024) + 50,
                v1=free // (1024 * 1024)))

        package = work / filename
        download(asset, package)
        if before_stage is not None:
            before_stage()
        verify_digest(package, expected)

        staging = work / "staging"
        staging.mkdir(parents=True, exist_ok=True)
        expected_build_id = str(info.get("build_id") or "").strip()
        if mode == "onedir":
            source_dir = extract_onedir(package, staging)
            source_exe = ""
            # build_info.json лежит в корне портативной папки: номер сборки
            # нового архива сверяется helper-ом с фактическим exe после замены.
            staged_info = _read_build_info(source_dir / "build_info.json")
            if staged_info:
                staged_id = str(staged_info.get("build_id") or "").strip()
                if staged_id:
                    if expected_build_id and expected_build_id != staged_id:
                        raise UpdateError(i18n.t(
                            "Номер сборки в архиве не совпал с ожидаемым: {v0} ≠ {v1}.",
                            v0=staged_id, v1=expected_build_id))
                    expected_build_id = staged_id
        else:
            _check_pe(package)
            source_dir = ""
            source_exe = staging / APP_EXE
            shutil.copy2(package, source_exe)

        backup = _copy_settings_backup(base)

        plan = {
            "ok": True,
            "version": str(info.get("tag") or ""),
            "mode": mode,
            "expected_build_id": expected_build_id,
            "expected_version": str(info.get("tag") or ""),
            "target_dir": str(base),
            "source_dir": str(source_dir) if source_dir else "",
            "source_exe": str(source_exe) if source_exe else "",
            "exe_name": exe_name(),
            "app_pid": os.getpid(),
            "log_path": str(Path(tempfile.gettempdir()) / LOG_NAME),
            "work_dir": str(work),
            "restart": True,
            "wait_seconds": WAIT_SECONDS,
            "settings_backup": str(backup) if backup else "",
            "settings_path": str(backup.with_name(gd_paths.CONFIG_NAME)) if backup else "",
        }
        plan["script_path"] = str(_write_helper(work))
        plan["config_path"] = str(_write_config(work, plan))
        successful = True
        return {"ok": True, "plan": plan, "version": plan["version"]}
    except UpdateError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 — сеть/диск умеют удивлять
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    finally:
        if not successful and work is not None and created_work:
            cleanup_work_dir(work)


def _write_config(work: Path, plan: dict) -> Path:
    config = work / "update.json"
    config.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    return config


def _write_helper(work: Path) -> Path:
    script = work / "apply_update.ps1"
    script.write_text(UPDATE_SCRIPT, encoding="utf-8")
    return script


# --- запуск helper ---------------------------------------------------------

def helper_command(script_path, config_path) -> list:
    """Команда PowerShell. Отдельная функция — её проще проверить тестом."""
    return [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-WindowStyle", "Hidden",
        "-File", str(script_path),
        "-Config", str(config_path),
    ]


def _wait_helper_early_exit(proc, grace: float | None = None) -> int | None:
    """Вернуть код выхода, если helper умер в стартовом окне, иначе None."""
    if grace is None:
        grace = HELPER_START_GRACE
    deadline = time.monotonic() + max(0.0, float(grace))
    while True:
        code = proc.poll()
        if code is None:
            code = getattr(proc, "returncode", None)
        if code is not None:
            return code
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        time.sleep(min(HELPER_POLL_INTERVAL, remaining))


def launch_helper(plan: dict) -> None:
    """Запустить helper и убедиться, что он не упал сразу.

    Helper должен пережить стартовое окно и ждать выхода приложения. Ранний
    выход с любым кодом (в том числе 0 или 3) — ошибка запуска: рабочую папку
    после этого не оставляем.
    """
    script = Path(plan["script_path"])
    config = Path(plan["config_path"])
    if not script.is_file() or not config.is_file():
        cleanup_work_dir(plan)
        raise UpdateError(i18n.t("Файлы обновления не найдены."))

    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        proc = subprocess.Popen(
            helper_command(script, config),
            cwd=str(Path(plan["work_dir"])),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **kwargs,
        )
    except OSError as exc:
        cleanup_work_dir(plan)
        raise UpdateError(i18n.t("Не удалось запустить обновление: {v0}", v0=exc)) from exc

    # PowerShell с запрещённой политикой падает сразу. Проверяем процесс в
    # течение стартового окна: если он вышел — это ошибка с его кодом.
    code = _wait_helper_early_exit(proc, HELPER_START_GRACE)
    if code is not None:
        cleanup_work_dir(plan)
        raise UpdateError(i18n.t(
            "Обновление не запустилось (код {v0}). Скачайте архив вручную.",
            v0=code))


# --- PowerShell helper -----------------------------------------------------
# Скрипт намеренно на ASCII: его читает Windows PowerShell 5.1, а пути с
# кириллицей приходят из update.json в UTF-8.

UPDATE_SCRIPT = r'''param([string]$Config)
$ErrorActionPreference = "Stop"
$cfg = Get-Content -LiteralPath $Config -Raw -Encoding UTF8 | ConvertFrom-Json

function Write-Log([string]$Message) {
    try {
        $line = "{0} {1}" -f (Get-Date).ToString("yyyy-MM-dd HH:mm:ss"), $Message
        Add-Content -LiteralPath $cfg.log_path -Value $line -Encoding UTF8
    } catch { }
}

function Remove-Any([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.PSIsContainer) {
        Remove-Item -LiteralPath $Path -Recurse -Force
    } else {
        Remove-Item -LiteralPath $Path -Force
    }
}

function Move-WithRetry([string]$Source, [string]$Destination) {
    $last = $null
    for ($i = 0; $i -lt 24; $i++) {
        try {
            Move-Item -LiteralPath $Source -Destination $Destination -Force
            return
        } catch {
            $last = $_
            Start-Sleep -Milliseconds 500
        }
    }
    throw $last
}

function Copy-WithRetry([string]$Source, [string]$Destination, [switch]$Directory) {
    $last = $null
    for ($i = 0; $i -lt 24; $i++) {
        try {
            # Copy-Item nests the source if a partial destination directory exists.
            if ($Directory -and $i -gt 0) { Remove-Any $Destination }
            Copy-Item -LiteralPath $Source -Destination $Destination -Recurse -Force
            return
        } catch {
            $last = $_
            Start-Sleep -Milliseconds 500
        }
    }
    throw $last
}

function Restore-Item([string]$Destination, [string]$Backup, [bool]$BackedUp, [bool]$CopyStarted) {
    if (-not ($BackedUp -or $CopyStarted)) { return $true }
    try {
        Remove-Any $Destination
        if ($BackedUp) { Move-WithRetry $Backup $Destination }
        return $true
    } catch {
        Write-Log ("rollback failed for {0}: {1}" -f $Destination, $_.Exception.Message)
        return $false
    }
}

$target = [string]$cfg.target_dir
$exePath = Join-Path $target ([string]$cfg.exe_name)
$internal = Join-Path $target "_internal"
$backupInternal = Join-Path $target "_internal.old"
$backupExe = $exePath + ".old"
$presets = [string]$cfg.settings_path
$presetsBackup = [string]$cfg.settings_backup
$sourceDir = [string]$cfg.source_dir
$sourceExe = [string]$cfg.source_exe
$workDir = [string]$cfg.work_dir
$srcBuildInfo = if ($sourceDir) { Join-Path $sourceDir "build_info.json" } else { "" }
$targetBuildInfo = Join-Path $target "build_info.json"
$backupBuildInfo = $targetBuildInfo + ".old"
$buildInfoBackedUp = $false
$buildInfoCopyStarted = $false

Write-Log ("start mode={0} target={1}" -f $cfg.mode, $target)

$proc = $null
if ([int]$cfg.app_pid -gt 0) {
    try {
        $proc = Get-Process -Id ([int]$cfg.app_pid) -ErrorAction SilentlyContinue
    } catch { }
    if ($proc) {
        $null = $proc.WaitForExit([int]$cfg.wait_seconds * 1000)
        if (-not $proc.HasExited) {
            Write-Log "app did not exit; abort"
            try { Remove-Any $workDir } catch { }
            exit 3
        }
    }
}
Start-Sleep -Milliseconds 900

# Компаньоны питания/GPU запускаются тем же exe. Обычно они уже вышли; если
# нет — не даём им держать старые файлы.
try {
    $baseName = [IO.Path]::GetFileNameWithoutExtension([string]$cfg.exe_name)
    $left = Get-CimInstance Win32_Process -Filter ("Name='" + $baseName + ".exe'") -ErrorAction SilentlyContinue
    foreach ($p in $left) {
        if ($p.ExecutablePath -and ($p.ExecutablePath -ieq $exePath) -and ([int]$p.ProcessId -ne [int]$cfg.app_pid)) {
            try {
                Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
                Write-Log ("stopped leftover {0}" -f $p.ProcessId)
            } catch { }
        }
    }
} catch { }

# Учесть настройки, сохранённые приложением во время выхода.
if ($presets -and $presetsBackup -and (Test-Path -LiteralPath $presets -PathType Leaf)) {
    $pendingBackup = $presetsBackup + "." + [guid]::NewGuid().ToString("N") + ".tmp"
    try {
        [IO.File]::WriteAllBytes($pendingBackup, [IO.File]::ReadAllBytes($presets))
        Move-Item -LiteralPath $pendingBackup -Destination $presetsBackup -Force
    } catch {
        Write-Log ("settings backup refresh failed: {0}" -f $_.Exception.Message)
    } finally {
        try { Remove-Item -LiteralPath $pendingBackup -Force -ErrorAction SilentlyContinue } catch { }
    }
}

$swapped = $false
$internalBackedUp = $false
$exeBackedUp = $false
$internalCopyStarted = $false
$exeCopyStarted = $false
try {
    if ($cfg.mode -eq "onedir") {
        $srcExe = Join-Path $sourceDir "Gammadrilon.exe"
        $srcInternal = Join-Path $sourceDir "_internal"
        if (-not (Test-Path -LiteralPath $srcExe)) { throw "new exe missing in staging" }
        if (-not (Test-Path -LiteralPath $srcInternal)) { throw "new _internal missing in staging" }

        Remove-Any $backupInternal
        Remove-Any $backupExe
        Remove-Any $backupBuildInfo
        if (Test-Path -LiteralPath $internal) {
            Move-WithRetry $internal $backupInternal
            $internalBackedUp = $true
        }
        if (Test-Path -LiteralPath $exePath) {
            Move-WithRetry $exePath $backupExe
            $exeBackedUp = $true
        }
        $internalCopyStarted = $true
        Copy-WithRetry $srcInternal $internal -Directory
        $exeCopyStarted = $true
        Copy-WithRetry $srcExe $exePath
        if (Test-Path -LiteralPath $srcBuildInfo) {
            if (Test-Path -LiteralPath $targetBuildInfo) {
                Move-WithRetry $targetBuildInfo $backupBuildInfo
                $buildInfoBackedUp = $true
            }
            $buildInfoCopyStarted = $true
            Copy-WithRetry $srcBuildInfo $targetBuildInfo
        }
    } elseif ($cfg.mode -eq "onefile") {
        if (-not (Test-Path -LiteralPath $sourceExe)) { throw "new exe missing in staging" }
        Remove-Any $backupExe
        if (Test-Path -LiteralPath $exePath) {
            Move-WithRetry $exePath $backupExe
            $exeBackedUp = $true
        }
        $exeCopyStarted = $true
        Copy-WithRetry $sourceExe $exePath
    } else {
        throw "unknown mode"
    }
    $swapped = $true
    Write-Log "files swapped"
} catch {
    Write-Log ("swap failed: {0}" -f $_.Exception.Message)
}

if (-not $swapped) {
    Write-Log "rollback before swap"
    $restoredInternal = Restore-Item $internal $backupInternal $internalBackedUp $internalCopyStarted
    $restoredExe = Restore-Item $exePath $backupExe $exeBackedUp $exeCopyStarted
    $restoredBuildInfo = if ($buildInfoBackedUp -or $buildInfoCopyStarted) {
        Restore-Item $targetBuildInfo $backupBuildInfo $buildInfoBackedUp $buildInfoCopyStarted
    } else { $true }
    if ($restoredInternal -and $restoredExe -and $restoredBuildInfo) { Write-Log "rollback done" }
    exit 2
}

$ok = $false
if ($cfg.restart) {
    try {
        # Номер сборки: новый exe обязан назвать тот же build id, который
        # лежал в архиве/ожидался релизом. Подмена/смесь файлов ловится до
        # selftest и откатывается.
        $buildReport = Join-Path $workDir "build_id.txt"
        try { Remove-Item -LiteralPath $buildReport -Force -ErrorAction SilentlyContinue } catch { }
        $bproc = Start-Process -FilePath $exePath -ArgumentList @("--build-id-file", $buildReport) -Wait -PassThru -WindowStyle Hidden
        if ($null -ne $bproc -and $null -ne $bproc.ExitCode -and $bproc.ExitCode -ne 0) {
            throw ("build id query exit {0}" -f $bproc.ExitCode)
        }
        $actualBuildId = ""
        if (Test-Path -LiteralPath $buildReport) {
            $actualBuildId = (Get-Content -LiteralPath $buildReport -Raw -Encoding UTF8).Trim()
        }
        $expectedBuildId = [string]$cfg.expected_build_id
        $expectedVersion = [string]$cfg.expected_version
        if ($expectedBuildId -or $expectedVersion) {
            if (-not $actualBuildId) { throw "new exe did not report build id" }
            if ($expectedBuildId -and ($actualBuildId -ne $expectedBuildId)) {
                throw ("build id mismatch: expected {0}, got {1}" -f $expectedBuildId, $actualBuildId)
            }
            if ($expectedVersion -and -not $expectedBuildId) {
                $tag = $expectedVersion.Trim()
                if (-not (($actualBuildId -eq $tag) -or $actualBuildId.StartsWith($tag + "+"))) {
                    throw ("build id version mismatch: expected {0}, got {1}" -f $tag, $actualBuildId)
                }
            }
            Write-Log ("build id ok: {0}" -f $actualBuildId)
        } else {
            Write-Log "build id check skipped (legacy plan)"
        }

        # Самопроверка нового exe: окно может открыться, а подсистемы — нет
        # (нет плагина Qt, битая _internal). Такой релиз лучше откатить сразу,
        # пока человек не начал работать.
        $st = Start-Process -FilePath $exePath -ArgumentList "--selftest" -Wait -PassThru -WindowStyle Hidden
        if ($st.ExitCode -ne 0) {
            throw ("selftest exit {0}" -f $st.ExitCode)
        }
        Write-Log "selftest ok"

        $newProc = Start-Process -FilePath $exePath -WorkingDirectory $target -PassThru
        Start-Sleep -Seconds 6
        if ($newProc.HasExited) {
            throw ("new app exited with code {0}" -f $newProc.ExitCode)
        }
        Write-Log "restart ok"
        $ok = $true
    } catch {
        Write-Log ("restart failed: {0}" -f $_.Exception.Message)
    }
} else {
    Write-Log "restart disabled"
    $ok = $true
}

if ($ok) {
    if ($cfg.restart) {
        if ($internalBackedUp) { try { Remove-Any $backupInternal } catch { } }
        if ($exeBackedUp) { try { Remove-Any $backupExe } catch { } }
        if ($buildInfoBackedUp) { try { Remove-Any $backupBuildInfo } catch { } }
        try { Remove-Any $workDir } catch { }
    }
    exit 0
}

# Новая версия не поднялась — возвращаем старые файлы и запускаем их.
Write-Log "rollback after failed restart"
$restoredInternal = Restore-Item $internal $backupInternal $internalBackedUp $internalCopyStarted
$restoredExe = Restore-Item $exePath $backupExe $exeBackedUp $exeCopyStarted
$restoredBuildInfo = if ($buildInfoBackedUp -or $buildInfoCopyStarted) {
    Restore-Item $targetBuildInfo $backupBuildInfo $buildInfoBackedUp $buildInfoCopyStarted
} else { $true }
if ($restoredInternal -and $restoredExe -and $restoredBuildInfo) {
    Write-Log "rollback done"
    if ($exeBackedUp) {
        try {
            Start-Process -FilePath $exePath -WorkingDirectory $target | Out-Null
        } catch {
            Write-Log ("previous app restart failed: {0}" -f $_.Exception.Message)
        }
    }
}
exit 2
'''
