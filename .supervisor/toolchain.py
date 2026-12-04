# ruff: noqa
# flake8: noqa
# pylint: skip-file
"""總管 CI 的版本管理器：照 `.supervisor/ci.toml` 的 [tools] 版本，把 Python／Node 下載到資料碟快取。

CI 架構評估方案 C 第 4 步（2026-11-20）。以前只會找機器上已經有的 python3.x、Node 一律用映像檔的 22：
Invest- 的定義要 Python 3.11，Render 只有 3.12，它的 PR 全部判「無法執行」。

- Python：uv（`uv python install`，python-build-standalone），裝到 DATA/toolcache/python
- Node：nodejs.org 官方安裝包，先核對 SHASUMS256.txt 再解開，裝到 DATA/toolcache/node/v<版本>
- 同一個版本只下載一次；下載／驗證失敗拋 ToolError，CI 判「無法執行」（環境問題，不算 PR 的錯）
- 不需要 Docker

模式（控制台 CI 頁切換，存在 DATA/toolchain.json）：
- trial：CI 照舊；遇到機器沒有的版本，背景下載一次並記錄花多久、佔多少空間，給你看實測結果
- on（2026-12-04 起預設）：CI 直接使用下載的版本；定義檔寫了 Node 就一律用版本管理器的（和 Home123 容器同一套解析）
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

TRIAL, ON = "trial", "on"
MODES = {TRIAL: "實測（CI 照舊，只在背景下載並記錄）", ON: "啟用（CI 使用下載的版本）"}
STATE = "toolchain.json"
NODE_DIST = os.getenv("SUP_NODE_DIST", "https://nodejs.org/dist")
TIMEOUT = int(os.getenv("SUP_TOOLCHAIN_TIMEOUT", "900"))
_LOCK = threading.Lock()


class ToolError(RuntimeError):
    """下載或安裝失敗：CI 判「無法執行」。"""


def _data(root=None) -> Path:
    return Path(root or os.getenv("DATA_DIR", "/data"))


def cache(root=None) -> Path:
    return _data(root) / "toolcache"


def _state(root=None) -> dict:
    try:
        data = json.loads((_data(root) / STATE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(root, data) -> None:
    path = _data(root) / STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def mode(root=None) -> str:
    value = os.getenv("SUP_CI_TOOLCHAIN") or _state(root).get("mode")
    # Joe 2026-12-04 同意「一個環境」：預設啟用，總管 CI、Home123 容器、任務 gate 都照 [tools] 用同一套版本
    return value if value in MODES else ON


def set_mode(root, value) -> None:
    if value not in MODES:
        raise ValueError(f"不認得的模式：{value}")
    data = _state(root)
    data["mode"] = value
    _save_state(root, data)


def trials(root=None) -> list:
    """實測紀錄（新的在前）：[{tool, version, ok, seconds, bytes, path／error, at}]。"""
    return list(reversed(_state(root).get("trials", [])))[:20]


def _record(root, entry) -> None:
    with _LOCK:
        data = _state(root)
        data["trials"] = (data.get("trials", []) + [entry])[-50:]
        _save_state(root, data)


def size_of(path) -> int:
    total = 0
    for dirpath, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


# ── Python（uv） ──────────────────────────────────────────────

def _uv():
    found = shutil.which("uv")
    if found:
        return found
    try:  # pip 裝的 uv 會附帶執行檔
        from uv import find_uv_bin  # type: ignore
        return find_uv_bin()
    except Exception:  # noqa: BLE001
        return None


def python(version, root=None, log=print) -> str:
    """回傳符合版本的 python 執行檔路徑；快取沒有就用 uv 下載。失敗拋 ToolError。"""
    if not re.fullmatch(r"\d+\.\d+(\.\d+)?", version or ""):
        raise ToolError(f"Python 版本格式不對：{version!r}")
    uv = _uv()
    if not uv:
        raise ToolError("這台機器沒有 uv（版本管理器），無法安裝 Python " + version)
    target = cache(root) / "python"
    target.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, UV_PYTHON_INSTALL_DIR=str(target), UV_PYTHON_BIN_DIR=str(target / "bin"),
               UV_PYTHON_PREFERENCE="only-managed",
               UV_NO_PROGRESS="1", UV_CACHE_DIR=str(cache(root) / "uv-cache"))

    def find():
        out = subprocess.run([uv, "python", "find", version], capture_output=True, text=True, env=env, timeout=60)
        path = out.stdout.strip().splitlines()[-1] if out.returncode == 0 and out.stdout.strip() else ""
        return path if path and Path(path).exists() and str(target) in path else ""

    with _LOCK:
        found = find()
        if found:
            return found
        log(f"⬇️ 版本管理器：下載 Python {version}（uv，存到資料碟，下次直接用）")
        try:
            done = subprocess.run([uv, "python", "install", version], capture_output=True, text=True, env=env,
                                  timeout=TIMEOUT)
        except subprocess.TimeoutExpired as error:
            raise ToolError(f"下載 Python {version} 超過 {TIMEOUT} 秒") from error
        if done.returncode:
            raise ToolError(f"uv 安裝 Python {version} 失敗：{(done.stderr or done.stdout).strip()[-300:]}")
        found = find()
        if not found:
            raise ToolError(f"uv 說裝好了，但找不到 Python {version}")
        return found


# ── Node（官方安裝包） ─────────────────────────────────────────

def _node_platform():
    system = {"linux": "linux", "darwin": "darwin", "windows": "win"}.get(platform.system().lower())
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
    if not system or not arch:
        raise ToolError(f"版本管理器不支援這個平台：{platform.system()} {platform.machine()}")
    return system, arch


def _fetch(url, timeout=60) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "supervisor-ci"})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - 固定的官方網址
        return response.read()


def _node_release(version):
    """'22' → 最新的 22.x；'22.11' → 最新的 22.11.x；'22.11.0' → 那一版。回傳 (完整版本, 檔名, sha256)。"""
    system, arch = _node_platform()
    folder = f"v{version}" if version.count(".") == 2 else f"latest-v{version.split('.')[0]}.x"
    try:
        sums = _fetch(f"{NODE_DIST}/{folder}/SHASUMS256.txt").decode()
    except Exception as error:  # noqa: BLE001
        raise ToolError(f"讀不到 Node {version} 的版本清單：{str(error)[:160]}") from error
    ext = "zip" if system == "win" else "tar.xz"
    pattern = re.compile(rf"^([0-9a-f]{{64}})\s+(node-v(\d+\.\d+\.\d+)-{system}-{arch}\.{re.escape(ext)})$", re.M)
    wanted = [m for m in pattern.finditer(sums) if (m.group(3) + ".").startswith(version + ".")]
    if not wanted:
        raise ToolError(f"nodejs.org 沒有 Node {version} 的 {system}-{arch} 安裝包")
    best = max(wanted, key=lambda m: tuple(int(x) for x in m.group(3).split(".")))
    return best.group(3), best.group(2), best.group(1), folder


def node(version, root=None, log=print) -> str:
    """回傳 Node 的 bin 目錄（加到 PATH 最前面用）；快取沒有就下載。失敗拋 ToolError。"""
    if not re.fullmatch(r"\d+(\.\d+){0,2}", version or ""):
        raise ToolError(f"Node 版本格式不對：{version!r}")
    base = cache(root) / "node"
    base.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        if version.count(".") < 2:  # 先看快取有沒有符合的（不用每次上網查最新版）
            have = sorted((p for p in base.glob("v*") if (p.name[1:] + ".").startswith(version + ".")
                           and (p / ".ok").exists()), key=lambda p: tuple(int(x) for x in p.name[1:].split(".")))
            if have:
                return str(_node_bin(have[-1]))
        full, filename, digest, folder = _node_release(version)
        home = base / f"v{full}"
        if (home / ".ok").exists():
            return str(_node_bin(home))
        log(f"⬇️ 版本管理器：下載 Node {full}（nodejs.org 官方安裝包，存到資料碟，下次直接用）")
        try:
            blob = _fetch(f"{NODE_DIST}/{folder}/{filename}", timeout=TIMEOUT)
        except Exception as error:  # noqa: BLE001
            raise ToolError(f"下載 Node {full} 失敗：{str(error)[:160]}") from error
        if hashlib.sha256(blob).hexdigest() != digest:
            raise ToolError(f"Node {full} 安裝包的 SHA256 不符，已丟棄")
        temp = base / f".tmp-{full}-{os.getpid()}"
        shutil.rmtree(temp, ignore_errors=True)
        temp.mkdir()
        archive = temp / filename
        archive.write_bytes(blob)
        try:
            if filename.endswith(".zip"):
                with zipfile.ZipFile(archive) as z:
                    z.extractall(temp)
            else:
                with tarfile.open(archive) as t:
                    t.extractall(temp, filter="data")
        except Exception as error:  # noqa: BLE001
            shutil.rmtree(temp, ignore_errors=True)
            raise ToolError(f"解開 Node {full} 失敗：{str(error)[:160]}") from error
        archive.unlink()
        inner = next((p for p in temp.iterdir() if p.is_dir() and p.name.startswith("node-v")), None)
        if inner is None:
            shutil.rmtree(temp, ignore_errors=True)
            raise ToolError(f"Node {full} 安裝包內容不對")
        shutil.rmtree(home, ignore_errors=True)
        inner.rename(home)
        shutil.rmtree(temp, ignore_errors=True)
        (home / ".ok").write_text(full)
        return str(_node_bin(home))


def _node_bin(home) -> Path:
    return home if (home / "node.exe").exists() else home / "bin"


# ── 實測 ─────────────────────────────────────────────────────

def trial(tool, version, root=None, log=print) -> dict:
    """實際裝一次並記錄：花幾秒、資料碟多用多少。"""
    before, started = size_of(cache(root)), time.time()
    entry = {"tool": tool, "version": version, "at": time.time()}
    try:
        path = python(version, root, log) if tool == "python" else node(version, root, log)
        entry.update(ok=True, path=path)
    except ToolError as error:
        entry.update(ok=False, error=str(error))
    except Exception as error:  # noqa: BLE001 - 實測不能讓服務出錯
        entry.update(ok=False, error=f"{type(error).__name__}：{str(error)[:200]}")
    entry.update(seconds=round(time.time() - started, 1), bytes=max(0, size_of(cache(root)) - before))
    _record(root, entry)
    log(("✅" if entry["ok"] else "⚠️") + f" 版本管理器實測 {tool} {version}："
        + (f"{entry['seconds']} 秒、{entry['bytes'] // 1_000_000} MB" if entry["ok"] else entry["error"]))
    return entry


_BACKGROUND = set()


def trial_async(tool, version, root=None, log=print) -> bool:
    """背景實測（同一個工具版本同時只跑一個）；回傳有沒有開始。"""
    key = (tool, version)
    with _LOCK:
        if key in _BACKGROUND:
            return False
        _BACKGROUND.add(key)

    def work():
        try:
            trial(tool, version, root, log)
        finally:
            _BACKGROUND.discard(key)

    threading.Thread(target=work, daemon=True).start()
    return True
