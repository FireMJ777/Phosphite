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


def run(cmd, cwd=None):
    print("+", " ".join(str(c) for c in cmd))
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


def get_matching_version(ug_core, cli_version):
    if cli_version:
        return cli_version
    ver_file = ug_core / "chromium_version.txt"
    if ver_file.exists():
        ver = ver_file.read_text(encoding="utf-8").strip()
        print(f"Detected matching Chromium version from upstream: {ver}")
        return ver
    raise FileNotFoundError(f"Could not find chromium_version.txt in {ug_core}")


def download_chromium(version, workdir):
    tarball = workdir / f"chromium-{version}-lite.tar.xz"
    if tarball.exists():
        print(f"Reusing tarball: {tarball}")
        return tarball
    url = f"{CHROMIUM_BASE}/chromium-{version}-lite.tar.xz"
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
                continue
            # Handle case-insensitive duplicate files (Windows) and read-only files.
            _safe_remove(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            member.name = rel
            try:
                tf.extract(member, src_dir, set_attrs=False)
            except Exception as exc:
                print(f"Warning: could not extract {rel}: {exc}")
                continue
    return src_dir


def find_patch_bin(src_dir=None):
    """Locate GNU patch. Prefer the downloaded Git for Windows copy."""
    if src_dir is not None:
        for candidate in (
            src_dir / "third_party" / "git" / "usr" / "bin" / "patch.exe",
            src_dir / "third_party" / "git" / "usr" / "bin" / "patch",
        ):
            if candidate.exists():
                return str(candidate)
    patch_path = shutil.which("patch")
    if patch_path:
        return patch_path
    git_path = shutil.which("git")
    if git_path:
        candidate = Path(git_path).resolve().parent.parent / "usr" / "bin" / "patch.exe"
        if candidate.exists():
            return str(candidate)
    return None


def unique_bases(ug_core, upstream_dir):
    """Return the core and platform repos without duplicates."""
    bases = []
    seen = set()
    for base in (ug_core, upstream_dir):
        resolved = base.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        bases.append(base)
    return bases


def _find_core_downloads_ini(ug_core):
    """Find a downloads INI that contains the [chromium] source archive."""
    for ini in sorted(ug_core.glob("downloads*.ini")):
        try:
            if "[chromium]" in ini.read_text(encoding="utf-8", errors="ignore"):
                return ini
        except OSError:
            continue
    return None


def _retrieve_and_unpack(downloads_py, ini_files, dl_cache, src_dir):
    """Use the official downloads.py to fetch and unpack archives."""
    if not downloads_py.exists() or not ini_files:
        return
    for ini in ini_files:
        print(f"Retrieving dependencies from {ini}...")
        run([sys.executable, str(downloads_py), "retrieve", "-i", str(ini), "-c", str(dl_cache)])
    for ini in ini_files:
        print(f"Unpacking dependencies from {ini}...")
        run([
            sys.executable,
            str(downloads_py),
            "unpack",
            "-i",
            str(ini),
            "-c",
            str(dl_cache),
            str(src_dir),
        ])


def run_upstream_steps(ug_core, upstream_dir, src_dir, workdir):
    """Run downloads, binary pruning, patching, and domain substitution."""
    bases = unique_bases(ug_core, upstream_dir)
    src_dir.mkdir(parents=True, exist_ok=True)

    dl_cache = workdir / "download-cache"
    dl_cache.mkdir(parents=True, exist_ok=True)
    downloads_py = ug_core / "utils" / "downloads.py"

    ini_files = []
    seen_inis = set()
    for base in bases:
        if not base.exists():
            continue
        for ini_path in sorted(base.glob("downloads*.ini")):
            resolved = ini_path.resolve()
            if resolved in seen_inis:
                continue
            seen_inis.add(resolved)
            ini_files.append(ini_path)

    _retrieve_and_unpack(downloads_py, ini_files, dl_cache, src_dir)

    prune_py = ug_core / "utils" / "prune_binaries.py"
    pruning_list = ug_core / "pruning.list"
    if not pruning_list.exists():
        pruning_list = upstream_dir / "pruning.list"
    if prune_py.exists() and pruning_list.exists():
        print(f"Pruning binaries using {pruning_list}...")
        run([sys.executable, str(prune_py), str(src_dir), str(pruning_list)])

    patches_py = ug_core / "utils" / "patches.py"
    patch_bin = find_patch_bin(src_dir)
    for base in bases:
        patch_dir = base / "patches"
        if patches_py.exists() and patch_dir.exists():
            print(f"Applying patches from {patch_dir}...")
            cmd = [sys.executable, str(patches_py), "apply"]
            if patch_bin:
                cmd.extend(["--patch-bin", patch_bin])
            cmd.extend([str(src_dir), str(patch_dir)])
            run(cmd)

    dom_py = ug_core / "utils" / "domain_substitution.py"
    for base in bases:
        dom_list = base / "domain_substitution.list"
        dom_regex = base / "domain_regex.list"
        if not dom_regex.exists():
            dom_regex = ug_core / "domain_regex.list"
        if not (dom_py.exists() and dom_regex.exists() and dom_list.exists()):
            continue
        dom_cache = workdir / f"dom-cache-{base.name}.tar.gz"
        if dom_cache.exists():
            dom_cache.unlink()
        print(f"Applying domain substitution from {dom_list}...")
        run([
            sys.executable,
            str(dom_py),
            "apply",
            "-r",
            str(dom_regex),
            "-f",
            str(dom_list),
            "-c",
            str(dom_cache),
            str(src_dir),
        ])


def _ensure_include(text, include_line):
    if include_line in text:
        return text
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if line.startswith("#include "):
            lines.insert(index, include_line + "\n")
            return "".join(lines)
    return include_line + "\n" + text


def apply_phosphite_tweaks(src_dir):
    """Inject Phosphite low-RAM/CPU flags and branding directly into Chromium source."""
    print("Applying Phosphite runtime defaults and branding...")

    main_cc = src_dir / "chrome/browser/chrome_browser_main.cc"
    if main_cc.exists():
        text = main_cc.read_text(encoding="utf-8", errors="ignore")
        anchor = "int ChromeBrowserMainParts::PreEarlyInitialization() {"
        injection = (
            "int ChromeBrowserMainParts::PreEarlyInitialization() {\n"
            "  // Phosphite: force ultra-lite memory and CPU defaults unless user overrides\n"
            "  base::CommandLine* phosphite_cmd = base::CommandLine::ForCurrentProcess();\n"
            "  if (!phosphite_cmd->HasSwitch(\"renderer-process-limit\")) {\n"
            "    phosphite_cmd->AppendSwitchASCII(\"renderer-process-limit\", \"4\");\n"
            "  }\n"
            "  if (!phosphite_cmd->HasSwitch(\"disable-background-networking\")) {\n"
            "    phosphite_cmd->AppendSwitch(\"disable-background-networking\");\n"
            "  }\n"
            "  if (!phosphite_cmd->HasSwitch(\"enable-features\")) {\n"
            "    phosphite_cmd->AppendSwitchASCII(\"enable-features\",\n"
            "        \"HighEfficiencyModeAvailable,BatterySaverModeAvailable\");\n"
            "  }\n"
        )
        if anchor in text and "phosphite_cmd" not in text:
            text = _ensure_include(text, '#include "base/command_line.h"')
            text = text.replace(anchor, injection, 1)
            main_cc.write_text(text, encoding="utf-8")
            print("Patched chrome_browser_main.cc with Phosphite lite defaults.")
        else:
            print("Warning: anchor not found or already patched in chrome_browser_main.cc")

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
    parser.add_argument("--chromium-version", default=None)
    parser.add_argument("--workdir", default=None)
    args = parser.parse_args()

    target = args.target or detect_target()
    workdir = Path(args.workdir) if args.workdir else (REPO_ROOT / "build-work")
    workdir.mkdir(parents=True, exist_ok=True)

    upstream_dir = clone_upstream(target, workdir)
    ug_core = upstream_dir / "ungoogled-chromium" if (upstream_dir / "ungoogled-chromium").exists() else upstream_dir

    src_dir = workdir / "chromium-src"
    marker = workdir / ".phosphite-prepared"

    if marker.exists() and (src_dir / "BUILD.gn").exists():
        print(f"Reusing prepared source tree: {src_dir}")
    else:
        # Start from a clean tree if a previous run was interrupted.
        if src_dir.exists():
            shutil.rmtree(src_dir, ignore_errors=True)
        core_ini = _find_core_downloads_ini(ug_core)
        if core_ini is not None:
            # Official downloads.py fetches and unpacks the Chromium archive
            # (it also handles Windows extraction safely).
            src_dir.mkdir(parents=True, exist_ok=True)
        else:
            # Fallback: fetch and unpack the archive ourselves.
            version = get_matching_version(ug_core, args.chromium_version)
            tarball = download_chromium(version, workdir)
            src_dir = extract_chromium(tarball, workdir)

        run_upstream_steps(ug_core, upstream_dir, src_dir, workdir)
        marker.write_text("ok", encoding="utf-8")

    apply_phosphite_tweaks(src_dir)

    print("\nDone. Source tree ready at:", src_dir)


if __name__ == "__main__":
    main()
