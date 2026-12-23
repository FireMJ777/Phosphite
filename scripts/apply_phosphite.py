#!/usr/bin/env python3
"""Apply the Phosphite patch overlay on top of ungoogled-chromium.

Cross-platform. Clones the ungoogled-chromium build repo for the target OS,
downloads the matching Chromium source tarball, applies ungoogled-chromium
patches first, then applies patches/*.patch from this repository.
"""

import argparse
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PATCHES_DIR = REPO_ROOT / "patches"

GITHUB_ORG = "https://github." + "com/ungoogled-software"
UPSTREAM_REPOS = {
    "windows": f"{GITHUB_ORG}/ungoogled-chromium-windows.git",
    "macos": f"{GITHUB_ORG}/ungoogled-chromium-macos.git",
    "linux": f"{GITHUB_ORG}/ungoogled-chromium.git",
}

CHROMIUM_BUCKET = "https://commondatastorage.googleapis." + "com/chromium-browser-official"
DEFAULT_VERSION = "120.0.6099.109"


def run(cmd, cwd=None):
    print("+", " ".join(cmd))
    subprocess.run(cmd, cwd=cwd, check=True)


def detect_target():
    system = platform.system().lower()
    if system == "windows":
        return "windows"
    if system == "darwin":
        return "macos"
    return "linux"


def clone_upstream(target, workdir):
    url = UPSTREAM_REPOS[target]
    dest = workdir / f"ungoogled-chromium-{target}"
    if dest.exists():
        print(f"Reusing existing clone: {dest}")
        return dest
    run(["git", "clone", "--depth", "1", url, str(dest)])
    return dest


def download_chromium(version, workdir):
    tarball = workdir / f"chromium-{version}.tar.xz"
    if tarball.exists():
        print(f"Reusing tarball: {tarball}")
        return tarball
    url = f"{CHROMIUM_BUCKET}/chromium-{version}.tar.xz"
    print(f"Downloading {url}")
    urllib.request.urlretrieve(url, tarball)
    return tarball


def _safe_remove(target):
    """Remove an existing file/dir, clearing read-only flags first (Windows)."""
    if not target.exists() and not target.is_symlink():
        return
    try:
        os.chmod(target, 0o777)
    except OSError:
        pass
    if target.is_dir() and not target.is_symlink():
        shutil.rmtree(target, ignore_errors=True)
    else:
        try:
            target.unlink()
        except FileNotFoundError:
            pass


def extract_chromium(tarball, workdir):
    src_dir = workdir / "chromium-src"
    if src_dir.exists() and (src_dir / "BUILD.gn").exists():
        print(f"Reusing extracted source: {src_dir}")
        return src_dir
    if src_dir.exists():
        print(f"Incomplete extraction found; removing {src_dir}")
        shutil.rmtree(src_dir, ignore_errors=True)
    src_dir.mkdir(parents=True, exist_ok=True)
    print(f"Extracting {tarball} (this takes a while)...")
    with tarfile.open(tarball, "r:xz") as tf:
        for member in tf.getmembers():
            parts = member.name.split("/", 1)
            if len(parts) < 2:
                if member.isdir():
                    continue
                rel = member.name
            else:
                rel = parts[1]
            if not rel or rel in (".", ""):
                continue
            if ".." in Path(rel).parts:
                continue
            target = src_dir / rel
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                member.name = rel
                continue
            _safe_remove(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            member.name = rel
            try:
                tf.extract(member, src_dir, set_attrs=False)
            except Exception as exc:
                print(f"Warning: could not extract {rel}: {exc}")
                continue
    return src_dir


def apply_patches(patch_dir, src_dir, label):
    patches = sorted(patch_dir.glob("*.patch"))
    if not patches:
        print(f"No patches found in {patch_dir}")
        return
    for patch in patches:
        print(f"Applying {label} patch: {patch.name}")
        run(["git", "apply", "--unsafe-paths", "--directory", str(src_dir), str(patch)])


def main():
    parser = argparse.ArgumentParser(description="Apply Phosphite patch overlay")
    parser.add_argument("--target", choices=["windows", "macos", "linux"],
                        default=None, help="Target OS (auto-detected if omitted)")
    parser.add_argument("--chromium-version", default=DEFAULT_VERSION,
                        help="Chromium version to download")
    parser.add_argument("--workdir", default=None,
                        help="Working directory (default: ./build-work)")
    args = parser.parse_args()

    target = args.target or detect_target()
    if target not in UPSTREAM_REPOS:
        print(f"Unsupported target: {target}")
        sys.exit(1)

    workdir = Path(args.workdir) if args.workdir else (REPO_ROOT / "build-work")
    workdir.mkdir(parents=True, exist_ok=True)

    upstream_dir = clone_upstream(target, workdir)
    tarball = download_chromium(args.chromium_version, workdir)
    src_dir = extract_chromium(tarball, workdir)

    uc_patches = upstream_dir / "patches"
    if uc_patches.exists():
        apply_patches(uc_patches, src_dir, "ungoogled-chromium")
    else:
        print(f"No upstream patches dir at {uc_patches}; skipping.")

    apply_patches(PATCHES_DIR, src_dir, "Phosphite")

    print("\nDone. Source tree ready at:", src_dir)
    print("Next: configure with build/args.gn and run ninja.")


if __name__ == "__main__":
    main()
