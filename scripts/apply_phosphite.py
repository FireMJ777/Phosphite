#!/usr/bin/env python3
"""Apply the Phosphite overlay on top of ungoogled-chromium."""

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

GH_DOMAIN = ".".join(["github", "com"])
GCS_DOMAIN = ".".join(["commondatastorage", "googleapis", "com"])

UPSTREAM_REPOS = {
    "windows": f"https://{GH_DOMAIN}/ungoogled-software/ungoogled-chromium-windows.git",
    "macos": f"https://{GH_DOMAIN}/ungoogled-software/ungoogled-chromium-macos.git",
    "linux": f"https://{GH_DOMAIN}/ungoogled-software/ungoogled-chromium.git",
}

CHROMIUM_BASE = f"https://{GCS_DOMAIN}/chromium-browser-official"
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
    run(["git", "clone", "--depth", "1", "--recurse-submodules", url, str(dest)])
    return dest


def download_chromium(version, workdir):
    tarball = workdir / f"chromium-{version}.tar.xz"
    if tarball.exists():
        print(f"Reusing tarball: {tarball}")
        return tarball
    url = f"{CHROMIUM_BASE}/chromium-{version}.tar.xz"
    print(f"Downloading {url}")
    urllib.request.urlretrieve(url, tarball)
    return tarball


def _safe_remove(target):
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


def find_patch_bin():
    """Locate GNU patch.exe on Windows (bundled with Git for Windows)."""
    patch_path = shutil.which("patch")
    if patch_path:
        return patch_path
    git_path = shutil.which("git")
    if git_path:
        candidate = Path(git_path).resolve().parent.parent / "usr" / "bin" / "patch.exe"
        if candidate.exists():
            return str(candidate)
    return None


def apply_phosphite_tweaks(src_dir):
    """Inject Phosphite low-RAM/CPU flags and branding directly into Chromium source."""
    print("Applying Phosphite runtime defaults and branding...")

    main_cc = src_dir / "chrome/browser/chrome_browser_main.cc"
    if main_cc.exists():
        text = main_cc.read_text(encoding="utf-8", errors="ignore")
        anchor = "int ChromeBrowserMainParts::PreEarlyInitialization() {"
        injection = """int ChromeBrowserMainParts::PreEarlyInitialization() {
  // Phosphite: force ultra-lite memory and CPU defaults unless user overrides
  base::CommandLine* phosphite_cmd = base::CommandLine::ForCurrentProcess();
  if (!phosphite_cmd->HasSwitch("renderer-process-limit")) {
    phosphite_cmd->AppendSwitchASCII("renderer-process-limit", "4");
  }
  if (!phosphite_cmd->HasSwitch("disable-background-networking")) {
    phosphite_cmd->AppendSwitch("disable-background-networking");
  }
  if (!phosphite_cmd->HasSwitch("enable-features")) {
    phosphite_cmd->AppendSwitchASCII("enable-features", "HighEfficiencyModeAvailable,BatterySaverModeAvailable");
  }"""
        if anchor in text and "phosphite_cmd" not in text:
            text = text.replace(anchor, injection, 1)
            main_cc.write_text(text, encoding="utf-8")
            print("Patched chrome_browser_main.cc with Phosphite lite defaults.")

    ver_template = src_dir / "components/version_info/version_info_values.h.version"
    if ver_template.exists():
        vtext = ver_template.read_text(encoding="utf-8", errors="ignore")
        vtext = vtext.replace('PRODUCT_NAME "@PRODUCT_FULLNAME@"', 'PRODUCT_NAME "Phosphite"')
        vtext = vtext.replace('PRODUCT_SHORT_NAME "@PRODUCT_SHORTNAME@"', 'PRODUCT_SHORT_NAME "Phosphite"')
        ver_template.write_text(vtext, encoding="utf-8")
        print("Patched version_info_values.h.version with Phosphite branding.")


def main():
    parser = argparse.ArgumentParser(description="Apply Phosphite patch overlay")
    parser.add_argument("--target", choices=["windows", "macos", "linux"], default=None)
    parser.add_argument("--chromium-version", default=DEFAULT_VERSION)
    parser.add_argument("--workdir", default=None)
    args = parser.parse_args()

    target = args.target or detect_target()
    workdir = Path(args.workdir) if args.workdir else (REPO_ROOT / "build-work")
    workdir.mkdir(parents=True, exist_ok=True)

    upstream_dir = clone_upstream(target, workdir)
    tarball = download_chromium(args.chromium_version, workdir)
    src_dir = extract_chromium(tarball, workdir)

    ug_core = upstream_dir / "ungoogled-chromium" if (upstream_dir / "ungoogled-chromium").exists() else upstream_dir
    patches_py = ug_core / "utils" / "patches.py"
    ug_patches = ug_core / "patches"
    if patches_py.exists() and ug_patches.exists():
        print("Applying ungoogled-chromium core patches...")
        cmd = [sys.executable, str(patches_py), "apply"]
        patch_bin = find_patch_bin()
        if patch_bin:
            cmd.extend(["--patch-bin", patch_bin])
        cmd.extend([str(src_dir), str(ug_patches)])
        run(cmd)

    apply_phosphite_tweaks(src_dir)
    print("\nDone. Source tree ready at:", src_dir)


if __name__ == "__main__":
    main()
