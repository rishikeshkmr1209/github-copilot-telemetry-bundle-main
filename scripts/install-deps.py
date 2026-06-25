#!/usr/bin/env python3
"""
install-deps.py — Download otelcol-contrib and prometheus binaries to a local
project directory. No sudo required.

Usage:
    python3 install-deps.py                  # Install both
    python3 install-deps.py --check          # Check if binaries are present
    python3 install-deps.py --json           # Output result as JSON

Binaries are placed in the .bin/ directory relative to the observability dir.

Part of the copilot-agents-observability bundle.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import urllib.error
import zipfile
from pathlib import Path

# ─── Configuration ───────────────────────────────────────────────────────────

OTELCOL_VERSION = "0.151.0"
PROMETHEUS_VERSION = "3.4.1"

SCRIPT_DIR = Path(__file__).resolve().parent
BIN_DIR = SCRIPT_DIR.parent / ".bin"

ARCH_MAP = {
    "arm64": "arm64",
    "aarch64": "arm64",
    "x86_64": "amd64",
    "AMD64": "amd64",
}


def log(msg: str):
    print(f"  {msg}", file=sys.stderr)


def get_arch() -> str:
    machine = platform.machine()
    arch = ARCH_MAP.get(machine)
    if not arch:
        raise RuntimeError(f"Unsupported architecture: {machine}")
    return arch


def get_os() -> str:
    system = platform.system().lower()
    if system not in ("darwin", "linux"):
        raise RuntimeError(f"Unsupported OS: {system}")
    return system


def download_file(url: str, dest: Path) -> bool:
    log(f"Downloading: {url}")
    try:
        req = urllib.request.Request(url)
        req.add_header("User-Agent", "copilot-agents-observability/1.0")
        with urllib.request.urlopen(req, timeout=120) as resp:
            total = int(resp.headers.get("Content-Length", 0))
            downloaded = 0
            with open(dest, "wb") as f:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    downloaded += len(chunk)
                    if total > 0:
                        pct = downloaded * 100 // total
                        mb = downloaded / (1024 * 1024)
                        total_mb = total / (1024 * 1024)
                        print(f"\r  [{pct:3d}%] {mb:.1f} / {total_mb:.1f} MB",
                              end="", file=sys.stderr, flush=True)
            if total > 0:
                print(file=sys.stderr)
        return True
    except urllib.error.URLError as e:
        if "CERTIFICATE_VERIFY_FAILED" in str(e) or "SSL" in str(e):
            log("SSL error, falling back to curl...")
            return _download_with_curl(url, dest)
        log(f"Download failed: {e}")
        return False
    except (urllib.error.HTTPError, OSError) as e:
        log(f"Download failed: {e}")
        return False


def _download_with_curl(url: str, dest: Path) -> bool:
    try:
        result = subprocess.run(
            ["curl", "-fSL", "--progress-bar", "-o", str(dest), url],
            timeout=300,
        )
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        log(f"curl failed: {e}")
        return False


def extract_binary(archive_path: Path, binary_name: str, dest_dir: Path) -> Path | None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        if str(archive_path).endswith((".tar.gz", ".tgz")):
            with tarfile.open(archive_path, "r:gz") as tf:
                tf.extractall(tmp_path, filter="data" if hasattr(tarfile, "data_filter") else None)
        elif str(archive_path).endswith(".zip"):
            with zipfile.ZipFile(archive_path, "r") as zf:
                zf.extractall(tmp_path)
        else:
            log(f"Unknown archive format: {archive_path}")
            return None

        for candidate in tmp_path.rglob(binary_name):
            if candidate.is_file():
                dest = dest_dir / binary_name
                shutil.copy2(candidate, dest)
                dest.chmod(0o755)
                return dest
    log(f"Binary '{binary_name}' not found in archive")
    return None


def install_otelcol(arch: str, os_name: str) -> dict:
    binary_path = BIN_DIR / "otelcol-contrib"
    if binary_path.exists():
        log(f"otelcol-contrib already installed at {binary_path}")
        return {"name": "otelcol-contrib", "status": "already_installed", "path": str(binary_path)}
    url = (
        f"https://github.com/open-telemetry/opentelemetry-collector-releases/"
        f"releases/download/v{OTELCOL_VERSION}/"
        f"otelcol-contrib_{OTELCOL_VERSION}_{os_name}_{arch}.tar.gz"
    )
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "otelcol-contrib.tar.gz"
        if not download_file(url, archive):
            return {"name": "otelcol-contrib", "status": "download_failed", "url": url}
        result = extract_binary(archive, "otelcol-contrib", BIN_DIR)
        if result:
            log(f"otelcol-contrib v{OTELCOL_VERSION} installed to {result}")
            return {"name": "otelcol-contrib", "status": "installed", "path": str(result), "version": OTELCOL_VERSION}
        return {"name": "otelcol-contrib", "status": "extract_failed"}


def install_prometheus(arch: str, os_name: str) -> dict:
    binary_path = BIN_DIR / "prometheus"
    if binary_path.exists():
        log(f"prometheus already installed at {binary_path}")
        return {"name": "prometheus", "status": "already_installed", "path": str(binary_path)}
    url = (
        f"https://github.com/prometheus/prometheus/"
        f"releases/download/v{PROMETHEUS_VERSION}/"
        f"prometheus-{PROMETHEUS_VERSION}.{os_name}-{arch}.tar.gz"
    )
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "prometheus.tar.gz"
        if not download_file(url, archive):
            return {"name": "prometheus", "status": "download_failed", "url": url}
        result = extract_binary(archive, "prometheus", BIN_DIR)
        if result:
            log(f"prometheus v{PROMETHEUS_VERSION} installed to {result}")
            return {"name": "prometheus", "status": "installed", "path": str(result), "version": PROMETHEUS_VERSION}
        return {"name": "prometheus", "status": "extract_failed"}


def check_binaries() -> dict:
    results = {}
    for name in ("otelcol-contrib", "prometheus"):
        local_path = BIN_DIR / name
        if local_path.exists():
            results[name] = {"available": True, "path": str(local_path), "source": "local"}
        elif shutil.which(name):
            results[name] = {"available": True, "path": shutil.which(name), "source": "PATH"}
        else:
            results[name] = {"available": False}
    return results


def main():
    json_mode = "--json" in sys.argv
    check_mode = "--check" in sys.argv

    if check_mode:
        result = check_binaries()
        if json_mode:
            print(json.dumps(result))
        else:
            for name, info in result.items():
                if info["available"]:
                    log(f"✓ {name}: {info['path']} ({info['source']})")
                else:
                    log(f"✗ {name}: not found")
        sys.exit(0 if all(v["available"] for v in result.values()) else 1)

    try:
        arch = get_arch()
        os_name = get_os()
    except RuntimeError as e:
        if json_mode:
            print(json.dumps({"error": str(e)}))
        else:
            log(f"Error: {e}")
        sys.exit(1)

    log(f"Platform: {os_name}/{arch}")
    results = [install_otelcol(arch, os_name), install_prometheus(arch, os_name)]

    if json_mode:
        print(json.dumps(results))
    else:
        print()
        for r in results:
            status = r["status"]
            name = r["name"]
            if status in ("installed", "already_installed"):
                log(f"✓ {name}: {r['path']}")
            else:
                log(f"✗ {name}: {status}")

    failed = any(r["status"] in ("download_failed", "extract_failed") for r in results)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
