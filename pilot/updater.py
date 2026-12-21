"""GitHub Releases cloud auto-updater with China mirror failover and mandatory SHA-256 verification.

Supports:
  1. Checking `latest.json` from `https://github.com/<owner>/<repo>/releases/latest/download/latest.json`
     (zero GitHub API rate-limit, with automatic mirror fallback for mainland China).
  2. Automatically syncing newer `freefall-pilot.apk` (SHA-256 verified) to local cache so any
     friend's PC immediately pushes OTA updates to their own paired Android phone over SSE.
  3. Safe one-click self-update for portable frozen `FreefallPilot.exe` installs (SHA-256 verified).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx

from . import __version__
from .config import PilotConfig

logger = logging.getLogger("pilot.updater")

DEFAULT_UPDATE_REPO = "regret-1029/freefall-pilot"
DEFAULT_MIRROR_PREFIXES: tuple[str, ...] = (
    "",
    "https://gh-proxy.com/",
    "https://ghfast.top/",
    "https://mirror.ghproxy.com/",
)

_VER_NUM_RE = re.compile(r"\d+")


def parse_version_tuple(version: str) -> tuple[int, ...]:
    nums = [int(x) for x in _VER_NUM_RE.findall((version or "").strip().lstrip("vV"))]
    return tuple(nums) if nums else (0,)


def compare_versions(a: str, b: str) -> int:
    """Return >0 if a > b, 0 if equal, <0 if a < b (SemVer numeric comparison)."""
    ta = list(parse_version_tuple(a))
    tb = list(parse_version_tuple(b))
    n = max(len(ta), len(tb))
    ta.extend([0] * (n - len(ta)))
    tb.extend([0] * (n - len(tb)))
    return (ta > tb) - (ta < tb)


def build_release_urls(
    repo: str,
    filename: str,
    mirrors: tuple[str, ...] | list[str] = DEFAULT_MIRROR_PREFIXES,
) -> list[str]:
    clean_repo = (repo or DEFAULT_UPDATE_REPO).strip().strip("/")
    clean_file = filename.lstrip("/")
    raw = f"https://github.com/{clean_repo}/releases/latest/download/{clean_file}"
    out: list[str] = []
    for prefix in mirrors:
        p = (prefix or "").strip()
        if not p:
            url = raw
        else:
            url = f"{p.rstrip('/')}/{raw}"
        if url not in out:
            out.append(url)
    return out


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(256 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


class CloudUpdater:
    """Checks GitHub Releases, verifies SHA-256, syncs cloud APKs, and updates portable PC builds."""

    def __init__(self, cfg: PilotConfig, data_dir: Path) -> None:
        self.cfg = cfg
        self.data_dir = data_dir
        self._lock = asyncio.Lock()
        self._cached: dict[str, Any] | None = None
        self._cached_at: float = 0.0

    @property
    def repo(self) -> str:
        return (self.cfg.update_repo or DEFAULT_UPDATE_REPO).strip().strip("/")

    @property
    def mirrors(self) -> tuple[str, ...]:
        custom = getattr(self.cfg, "update_mirrors", None) or []
        if custom:
            return tuple(custom)
        return DEFAULT_MIRROR_PREFIXES

    def cached_snapshot(self) -> dict[str, Any]:
        if self._cached is not None:
            return dict(self._cached)
        return {
            "ok": False,
            "checked": False,
            "repo": self.repo,
            "current_version": __version__,
            "latest_version": "",
            "latest_version_code": 0,
            "pc_update_available": False,
            "release_page_url": f"https://github.com/{self.repo}/releases/latest",
            "apk": None,
            "win_zip": None,
            "mirror_used": "",
            "checked_at": None,
            "error": "",
        }

    async def check_latest(self, *, force: bool = False, cache_ttl_s: float = 3600.0) -> dict[str, Any]:
        now = time.monotonic()
        if not force and self._cached is not None and (now - self._cached_at) < cache_ttl_s:
            return dict(self._cached)

        async with self._lock:
            now = time.monotonic()
            if not force and self._cached is not None and (now - self._cached_at) < cache_ttl_s:
                return dict(self._cached)

            repo = self.repo
            release_page = f"https://github.com/{repo}/releases/latest"
            if not repo or "/" not in repo or "your-org" in repo:
                snap = {
                    **self.cached_snapshot(),
                    "ok": False,
                    "checked": True,
                    "error": "未配置有效的 GitHub 仓库地址",
                }
                self._cached = snap
                self._cached_at = now
                return dict(snap)

            timeout = httpx.Timeout(connect=3.5, read=6.5, write=4.0, pool=2.0)
            headers = {"User-Agent": f"freefall-pilot/{__version__}", "Accept": "application/json"}
            manifest: dict[str, Any] | None = None
            mirror_used = ""
            last_err = ""

            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=headers) as client:
                # 1. Primary path: latest.json directly from GitHub Releases (zero API rate-limit + China mirrors)
                for prefix in self.mirrors:
                    url = build_release_urls(repo, "latest.json", [prefix])[0]
                    try:
                        r = await client.get(url)
                        if r.status_code == 200:
                            parsed = r.json()
                            if isinstance(parsed, dict) and parsed.get("version"):
                                manifest = parsed
                                mirror_used = prefix or "direct"
                                break
                        last_err = f"HTTP {r.status_code}"
                    except Exception as exc:
                        last_err = str(exc)

                # 2. Fallback: GitHub REST API releases/latest (in case latest.json is absent on an older release)
                if manifest is None:
                    try:
                        r = await client.get(f"https://api.github.com/repos/{repo}/releases/latest")
                        if r.status_code == 200:
                            rel = r.json()
                            tag = str(rel.get("tag_name") or "").strip()
                            ver = tag.lstrip("vV")
                            assets = rel.get("assets") or []
                            apk_asset = next((a for a in assets if str(a.get("name", "")).endswith(".apk")), None)
                            zip_asset = next((a for a in assets if str(a.get("name", "")).endswith(".zip")), None)
                            if ver:
                                manifest = {
                                    "version": ver,
                                    "version_code": 0,
                                    "tag": tag,
                                    "published_at": rel.get("published_at") or "",
                                    "apk": {
                                        "name": apk_asset["name"],
                                        "size_bytes": int(apk_asset.get("size") or 0),
                                        "size_mb": round(int(apk_asset.get("size") or 0) / (1024 * 1024), 2),
                                        "sha256": "",
                                    } if apk_asset else None,
                                    "win_zip": {
                                        "name": zip_asset["name"],
                                        "size_bytes": int(zip_asset.get("size") or 0),
                                        "size_mb": round(int(zip_asset.get("size") or 0) / (1024 * 1024), 2),
                                        "sha256": "",
                                    } if zip_asset else None,
                                }
                                mirror_used = "github_api"
                    except Exception as exc:
                        last_err = str(exc)

            if manifest is None:
                snap = {
                    **self.cached_snapshot(),
                    "ok": False,
                    "checked": True,
                    "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "error": f"暂未获取到云端发布版本（{last_err or '网络不可达或尚未发布 Release'}）",
                }
                self._cached = snap
                self._cached_at = now
                return dict(snap)

            latest_ver = str(manifest.get("version") or "").strip().lstrip("vV")
            latest_code = int(manifest.get("version_code") or 0)
            apk_raw = manifest.get("apk") if isinstance(manifest.get("apk"), dict) else None
            zip_raw = manifest.get("win_zip") if isinstance(manifest.get("win_zip"), dict) else None

            apk_info = None
            if apk_raw and apk_raw.get("name"):
                apk_name = str(apk_raw["name"])
                apk_info = {
                    "name": apk_name,
                    "version": latest_ver,
                    "version_code": int(apk_raw.get("version_code") or latest_code),
                    "size_bytes": int(apk_raw.get("size_bytes") or 0),
                    "size_mb": float(apk_raw.get("size_mb") or round(int(apk_raw.get("size_bytes") or 0) / (1024 * 1024), 2)),
                    "sha256": str(apk_raw.get("sha256") or "").strip().lower(),
                    "urls": build_release_urls(repo, apk_name, self.mirrors),
                }

            zip_info = None
            if zip_raw and zip_raw.get("name"):
                zip_name = str(zip_raw["name"])
                zip_info = {
                    "name": zip_name,
                    "version": latest_ver,
                    "size_bytes": int(zip_raw.get("size_bytes") or 0),
                    "size_mb": float(zip_raw.get("size_mb") or round(int(zip_raw.get("size_bytes") or 0) / (1024 * 1024), 2)),
                    "sha256": str(zip_raw.get("sha256") or "").strip().lower(),
                    "urls": build_release_urls(repo, zip_name, self.mirrors),
                }

            snap = {
                "ok": True,
                "checked": True,
                "repo": repo,
                "current_version": __version__,
                "latest_version": latest_ver,
                "latest_version_code": latest_code,
                "pc_update_available": compare_versions(latest_ver, __version__) > 0,
                "release_page_url": release_page,
                "published_at": str(manifest.get("published_at") or ""),
                "apk": apk_info,
                "win_zip": zip_info,
                "mirror_used": mirror_used,
                "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "error": "",
            }
            self._cached = snap
            self._cached_at = now
            return dict(snap)

    async def _download_verified(self, urls: list[str], dest: Path, expected_sha256: str) -> tuple[bool, str]:
        exp = (expected_sha256 or "").strip().lower()
        if not exp or len(exp) != 64:
            return False, "云端更新清单缺少有效 SHA-256 校验值，已拒绝下载"
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp")
        timeout = httpx.Timeout(connect=5.0, read=60.0, write=10.0, pool=2.0)
        headers = {"User-Agent": f"freefall-pilot/{__version__}"}
        last_err = "所有镜像源均不可达"
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=headers) as client:
            for url in urls:
                try:
                    if tmp.exists():
                        tmp.unlink(missing_ok=True)
                    h = hashlib.sha256()
                    async with client.stream("GET", url) as resp:
                        if resp.status_code != 200:
                            last_err = f"HTTP {resp.status_code}"
                            continue
                        with tmp.open("wb") as f:
                            async for chunk in resp.aiter_bytes(131072):
                                if chunk:
                                    f.write(chunk)
                                    h.update(chunk)
                    got = h.hexdigest().lower()
                    if got != exp:
                        tmp.unlink(missing_ok=True)
                        last_err = "SHA-256 校验不一致"
                        continue
                    os.replace(tmp, dest)
                    return True, url
                except Exception as exc:
                    tmp.unlink(missing_ok=True)
                    last_err = str(exc)
        return False, last_err

    async def sync_cloud_apk_to_local(self, *, local_version_code: int = 0) -> dict[str, Any]:
        """Download newer cloud APK (SHA-256 verified) into `<data_dir>/updates/` for local SSE OTA push."""
        info = await self.check_latest(force=False)
        if not info.get("ok") or not info.get("apk"):
            return {"synced": False, "reason": info.get("error") or "no_cloud_apk"}
        apk = info["apk"]
        cloud_code = int(apk.get("version_code") or 0)
        if cloud_code <= int(local_version_code or 0):
            return {"synced": False, "reason": "up_to_date", "version": apk.get("version"), "version_code": cloud_code}

        updates_dir = self.data_dir / "updates"
        dest_apk = updates_dir / "freefall-pilot.apk"
        dest_meta = updates_dir / "freefall-pilot.apk.json"
        ok, detail = await self._download_verified(list(apk["urls"]), dest_apk, str(apk.get("sha256") or ""))
        if not ok:
            logger.warning("Cloud APK sync failed: %s", detail)
            return {"synced": False, "reason": detail}

        meta = {
            "version": apk["version"],
            "version_name": apk["version"],
            "version_code": cloud_code,
            "build_type": "debug",
            "signing": "debug",
            "sha256": apk["sha256"],
            "size_bytes": dest_apk.stat().st_size,
            "source": "github_release",
        }
        dest_meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        logger.info("Synced cloud APK v%s (code %s) to %s", apk["version"], cloud_code, dest_apk)
        return {"synced": True, "version": apk["version"], "version_code": cloud_code, "path": str(dest_apk)}

    async def apply_pc_portable_update(self) -> dict[str, Any]:
        """Download, SHA-256 verify, and atomically swap a frozen portable Windows `FreefallPilot.exe` folder."""
        info = await self.check_latest(force=True)
        if not info.get("ok"):
            return {"ok": False, "message": info.get("error") or "检查云端更新失败"}
        if not info.get("pc_update_available"):
            return {"ok": True, "already_latest": True, "message": f"当前已是最新版本 v{__version__}"}

        if not getattr(sys, "frozen", False) or sys.platform != "win32":
            return {
                "ok": False,
                "source_install": True,
                "release_page_url": info["release_page_url"],
                "message": f"检测到源码/Python 环境（当前 v{__version__}，最新 v{info['latest_version']}），请使用 git pull 或下载发布包升级",
            }

        win_zip = info.get("win_zip")
        if not win_zip or not win_zip.get("urls"):
            return {"ok": False, "message": "云端 Release 未包含 Windows 便携包"}

        stage_root = Path(tempfile.mkdtemp(prefix="ffp_pc_update_"))
        zip_path = stage_root / str(win_zip["name"])
        ok, detail = await self._download_verified(list(win_zip["urls"]), zip_path, str(win_zip.get("sha256") or ""))
        if not ok:
            shutil.rmtree(stage_root, ignore_errors=True)
            return {"ok": False, "message": f"下载或校验 Windows 更新包失败：{detail}"}

        extract_dir = stage_root / "extracted"
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(extract_dir)
        except Exception as exc:
            shutil.rmtree(stage_root, ignore_errors=True)
            return {"ok": False, "message": f"解压更新包失败：{exc}"}

        exe_candidates = list(extract_dir.rglob("FreefallPilot.exe"))
        if not exe_candidates:
            shutil.rmtree(stage_root, ignore_errors=True)
            return {"ok": False, "message": "更新包内未找到 FreefallPilot.exe，已取消替换"}

        new_bundle_dir = exe_candidates[0].parent
        target_dir = Path(sys.executable).resolve().parent
        cur_pid = os.getpid()
        helper_ps1 = stage_root / "apply_update.ps1"
        def _ps_quote(p: Path) -> str:
            return "'" + str(p).replace("'", "''") + "'"

        script = f"""
$ErrorActionPreference = 'SilentlyContinue'
$SrcDir = {_ps_quote(new_bundle_dir)}
$DstDir = {_ps_quote(target_dir)}
$StageRoot = {_ps_quote(stage_root)}
for ($i = 0; $i -lt 40; $i++) {{
    if (-not (Get-Process -Id {cur_pid} -ErrorAction SilentlyContinue)) {{ break }}
    Start-Sleep -Milliseconds 300
}}
Get-ChildItem -LiteralPath $SrcDir -Force | ForEach-Object {{
    Copy-Item -LiteralPath $_.FullName -Destination $DstDir -Recurse -Force
}}
Start-Process -FilePath (Join-Path $DstDir 'FreefallPilot.exe') -ArgumentList '--no-browser'
Start-Sleep -Seconds 2
Remove-Item -LiteralPath $StageRoot -Recurse -Force
"""
        helper_ps1.write_text(script, encoding="utf-8-sig")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(helper_ps1)],
            close_fds=True,
            creationflags=creationflags,
        )
        return {
            "ok": True,
            "restarting": True,
            "version": info["latest_version"],
            "message": f"已校验并准备升级至 v{info['latest_version']}，电脑端即将自动重启完成替换",
        }
