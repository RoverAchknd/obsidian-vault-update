"""compat.py - v2 cross-platform and Obsidian compatibility probes (stdlib only, read-only, no side effects).

Design rules:
- No third-party packages; Windows, macOS and Linux each use only probes built into the system.
- A failed probe always returns None / unknown; callers degrade conservatively (manual steps)
  and never guess before writing config.
- Compatibility is decided mainly by the structure of `.obsidian` inside the vault, with the
  Obsidian version as a secondary check: the version only excludes clearly unsupported core
  plugins (<1.2 has no Bookmarks) and unknown future major versions (>=2).
"""
from __future__ import annotations

import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SUPPORTED_FAMILIES = ("windows", "macos", "linux")
TESTED_OBSIDIAN = "1.13.7"
MIN_BOOKMARK_GRAPH = (1, 2, 0)  # core Bookmarks (with graph bookmarks) ships since 1.2
_VER_RE = re.compile(r"^\s*v?(\d+)\.(\d+)(?:\.(\d+))?")


def platform_info() -> dict[str, Any]:
    """Current platform metadata (environment only, no user or host names)."""
    s = sys.platform
    if s.startswith("win"):
        family = "windows"
    elif s == "darwin":
        family = "macos"
    elif s.startswith("linux"):
        family = "linux"
    else:
        family = "other"
    return {
        "system": platform.system(),
        "family": family,
        "release": platform.release(),
        "python": platform.python_version(),
        "supported": family in SUPPORTED_FAMILIES,
        "path_sep": os.sep,
    }


def parse_version(text: Any) -> tuple[int, int, int] | None:
    if text is None:
        return None
    m = _VER_RE.match(str(text))
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def _win_obsidian_version() -> tuple[str | None, str]:
    """Read the Obsidian display version from the Windows uninstall registry keys; (None, reason) on failure."""
    try:
        import winreg  # type: ignore
    except Exception:  # noqa: BLE001
        return None, "winreg_unavailable"
    roots = [
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    views = [winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY]
    for root, path in roots:
        for view in views:
            try:
                key = winreg.OpenKey(root, path, 0, winreg.KEY_READ | view)
            except OSError:
                continue
            with key:
                sub_count = winreg.QueryInfoKey(key)[0]
                for i in range(sub_count):
                    try:
                        sub_name = winreg.EnumKey(key, i)
                        sub = winreg.OpenKey(key, sub_name)
                    except OSError:
                        continue
                    with sub:
                        try:
                            disp, _ = winreg.QueryValueEx(sub, "DisplayName")
                            ver, _ = winreg.QueryValueEx(sub, "DisplayVersion")
                        except OSError:
                            continue
                        if "obsidian" in str(disp).lower() and parse_version(ver):
                            return str(ver), "windows_registry"
    return None, "registry_not_found"


def _mac_obsidian_version() -> tuple[str | None, str]:
    candidates = [
        Path("/Applications/Obsidian.app/Contents/Info.plist"),
        Path.home() / "Applications" / "Obsidian.app" / "Contents" / "Info.plist",
    ]
    for p in candidates:
        try:
            with p.open("rb") as fh:
                info = plistlib.load(fh)
        except Exception:  # noqa: BLE001
            continue
        ver = info.get("CFBundleShortVersionString")
        if isinstance(ver, str) and parse_version(ver):
            return ver, "macos_info_plist"
    return None, "info_plist_not_found"


def obsidian_version_info() -> dict[str, Any]:
    """Best-effort Obsidian version detection. version=None when unknown; never guesses."""
    fam = platform_info()["family"]
    ver: str | None = None
    source = "unavailable"
    if fam == "windows":
        ver, source = _win_obsidian_version()
    elif fam == "macos":
        ver, source = _mac_obsidian_version()
    elif fam == "linux":
        env = os.environ.get("OBSIDIAN_VERSION")
        if env and parse_version(env):
            ver, source = env.strip(), "env:OBSIDIAN_VERSION"
    parsed = parse_version(ver)
    return {"version": ver, "parsed": parsed, "source": source}


def is_obsidian_running() -> bool | None:
    """Detect whether Obsidian is running.

    Returns True=running, False=confirmed closed, None=cannot tell.
    While running, Obsidian writes its in-memory config back to `.obsidian` on exit or
    on a timer; so callers treat None and True the same way (do not write, degrade to
    manual steps) to avoid an overwritten external write.
    """
    fam = platform_info()["family"]
    try:
        if fam == "windows":
            cp = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq Obsidian.exe", "/NH"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
            )
            if cp.returncode != 0:
                return None
            return "obsidian.exe" in (cp.stdout or "").lower()
        if fam in ("macos", "linux"):
            if shutil.which("pgrep") is None:
                return None
            names = ("Obsidian",) if fam == "macos" else ("obsidian", "Obsidian")
            unknown = False
            for name in names:
                cp = subprocess.run(["pgrep", "-x", name], capture_output=True, timeout=5)
                if cp.returncode == 0:
                    return True
                if cp.returncode != 1:
                    unknown = True
            return None if unknown else False
    except Exception:  # noqa: BLE001
        return None
    return None


def _read_json(path: Path) -> tuple[Any, str | None]:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig")), None
    except FileNotFoundError:
        return None, "missing"
    except Exception as exc:  # noqa: BLE001
        return None, f"invalid: {exc}"


def _bookmarks_enabled(core: Any) -> bool | None:
    """Parse core-plugins.json: newer builds use an object ({id: bool}), old ones an array of enabled ids."""
    if isinstance(core, dict):
        if "bookmarks" not in core:
            return False
        return bool(core.get("bookmarks"))
    if isinstance(core, list):
        return "bookmarks" in core
    return None


def _valid_bookmarks_shape(obj: Any) -> bool:
    if not isinstance(obj, dict) or not isinstance(obj.get("items"), list):
        return False
    for it in obj["items"]:
        if not isinstance(it, dict):
            return False
        if it.get("type") == "group" and not isinstance(it.get("items", []), list):
            return False
    return True


def check_bookmarks_support(vault: Path) -> dict[str, Any]:
    """Decide (read-only) whether this vault meets the structural conditions for auto-writing graph bookmarks."""
    cfg_dir = vault / ".obsidian"
    out: dict[str, Any] = {
        "ok": False,
        "reason": None,
        "message": "",
        "notes": [],
        "config_dir_exists": cfg_dir.is_dir(),
        "bookmarks_enabled": None,
        "bookmarks_file_exists": False,
        "bookmarks_schema_ok": None,
        "graph_config_ok": False,
        "obsidian_version": obsidian_version_info().get("version"),
        "version_supported": None,
    }
    if not cfg_dir.is_dir():
        out.update(reason="no_obsidian_config", message="No .obsidian directory under the vault; cannot confirm the Obsidian config structure")
        return out

    core, core_err = _read_json(cfg_dir / "core-plugins.json")
    if core_err == "missing":
        out.update(reason="core_plugins_missing", message="Missing .obsidian/core-plugins.json; cannot confirm the Bookmarks core plugin is enabled")
        return out
    if core_err:
        out.update(reason="core_plugins_invalid", message=f"core-plugins.json cannot be parsed: {core_err}")
        return out
    enabled = _bookmarks_enabled(core)
    out["bookmarks_enabled"] = enabled
    if enabled is None:
        out.update(reason="core_plugins_invalid", message="core-plugins.json has an unrecognized structure")
        return out
    if not enabled:
        out.update(reason="bookmarks_disabled",
                   message="The Obsidian core plugin Bookmarks is not enabled; enable it and retry, or save graph bookmarks with the manual steps")
        return out

    graph, graph_err = _read_json(cfg_dir / "graph.json")
    if graph_err or not isinstance(graph, dict):
        out.update(reason="graph_config_missing",
                   message="Missing or unparsable .obsidian/graph.json; cannot use the current graph options as the preset base")
        return out
    out["graph_config_ok"] = True

    bm_path = cfg_dir / "bookmarks.json"
    out["bookmarks_file_exists"] = bm_path.is_file()
    if bm_path.is_file():
        bm, bm_err = _read_json(bm_path)
        if bm_err or not _valid_bookmarks_shape(bm):
            out["bookmarks_schema_ok"] = False
            out.update(reason="bookmarks_schema_unsupported",
                       message=".obsidian/bookmarks.json has an unrecognized structure (possibly rewritten by another version or plugin); refusing to overwrite")
            return out
        out["bookmarks_schema_ok"] = True
    else:
        out["bookmarks_schema_ok"] = None
        out["notes"].append("bookmarks.json does not exist yet: it will be created with the managed bookmark group (no other config touched)")

    vinfo = obsidian_version_info()
    parsed = vinfo.get("parsed")
    if parsed:
        out["obsidian_version"] = vinfo.get("version")
        if parsed < MIN_BOOKMARK_GRAPH:
            out["version_supported"] = False
            out.update(reason="obsidian_version_unsupported",
                       message=f"Obsidian {vinfo.get('version')} is older than 1.2; core Bookmarks graph presets are unavailable")
            return out
        if parsed[0] >= 2:
            out["version_supported"] = False
            out.update(reason="obsidian_version_untested",
                       message=f"Obsidian {vinfo.get('version')} is an untested major version; refusing to auto-write config")
            return out
        out["version_supported"] = True
        tested = parse_version(TESTED_OBSIDIAN)
        if tested and parsed > tested:
            out["notes"].append(
                f"Obsidian {vinfo.get('version')} is newer than the tested version {TESTED_OBSIDIAN}: continuing after config structure validation; use the manual steps if the UI misbehaves"
            )
    else:
        out["notes"].append("Could not detect the local Obsidian version: compatibility is decided from the .obsidian config structure")

    out["ok"] = True
    out["reason"] = None
    out["message"] = "Compatible: native graph bookmark presets can be written"
    return out
