#!/usr/bin/env python3
"""Prepare a Chromium source tree and apply the Phosphite overlay.

The preparation follows the upstream ungoogled-chromium platform build
scripts:

  1. Retrieve the Chromium archive and the platform downloads into one cache.
  2. Unpack the Chromium source archive.
  3. Prune binaries and tool folders before the platform downloads are
     unpacked. Pruning after unpacking deletes the downloaded tools
     (typescript, LLVM, Rust, Node, ...).
  4. Apply the ungoogled-chromium patches, then the platform patches.
  5. Apply domain substitution.
  6. Unpack the platform downloads (Windows, macOS) and link the tools that
     Chromium expects.
  7. Apply the Phosphite runtime defaults and branding.
  8. Write out/Release/args.gn from the upstream flags and build/args.gn.
"""

import argparse
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

GH_DOMAIN = ".".join(["github", "com"])

UPSTREAM_REPOS = {
    "windows": f"https://{GH_DOMAIN}/ungoogled-software/ungoogled-chromium-windows.git",
    "macos": f"https://{GH_DOMAIN}/ungoogled-software/ungoogled-chromium-macos.git",
    "linux": f"https://{GH_DOMAIN}/ungoogled-software/ungoogled-chromium.git",
}

OUT_DIR_NAME = "Release"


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


def _on_rm_error(func, path, _exc_info):
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
    except OSError:
        pass
    func(path)


def remove_tree(path):
    """Remove a file or directory, clearing read-only flags (Windows) first."""
    if path.is_symlink() or path.is_file():
        try:
            os.chmod(path, 0o777)
        except OSError:
            pass
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path, onerror=_on_rm_error)


def replace_symlink(target, link):
    if link.is_symlink() or link.exists():
        remove_tree(link)
    link.symlink_to(target)


def macos_host_arch():
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        return "arm64"
    if machine in ("x86_64", "amd64"):
        return "x86-64"
    raise RuntimeError(f"Unsupported macOS architecture: {platform.machine()}")


def downloads_retrieve(downloads_py, ini_paths, cache_dir):
    for ini in ini_paths:
        print(f"Retrieving downloads from {ini} ...")
        run([
            sys.executable,
            str(downloads_py),
            "retrieve",
            "-i",
            str(ini),
            "-c",
            str(cache_dir),
        ])


def downloads_unpack(downloads_py, ini_paths, cache_dir, src_dir):
    for ini in ini_paths:
        print(f"Unpacking downloads from {ini} ...")
        run([
            sys.executable,
            str(downloads_py),
            "unpack",
            "-i",
            str(ini),
            "-c",
            str(cache_dir),
            str(src_dir),
        ])


def platform_download_inis(target, upstream_dir):
    """Return the platform downloads.ini files for the host."""
    if target == "windows":
        return [upstream_dir / "downloads.ini"]
    if target == "macos":
        arch = macos_host_arch()
        return [upstream_dir / f"downloads-{arch}.ini"]
    return []


def prune_binaries(ug_core, src_dir):
    """Prune binaries using the core pruning list (tarball builds)."""
    prune_py = ug_core / "utils" / "prune_binaries.py"
    pruning_list = ug_core / "pruning.list"
    if not prune_py.exists() or not pruning_list.exists():
        print("Warning: prune_binaries.py or pruning.list not found; skipping prune.")
        return
    print(f"Pruning binaries using {pruning_list} ...")
    # Do not prune the contingent test folders. On Windows the keep list in
    # prune_binaries.py does not match because paths use backslashes. That
    # deletes v8/test/torque/test-torque.tq, and ninja then fails at build time.
    run([
        sys.executable,
        str(prune_py),
        "--keep-contingent-paths",
        str(src_dir),
        str(pruning_list),
    ])


def apply_upstream_patches(ug_core, upstream_dir, src_dir):
    """Apply all upstream patch sets in one patches.py call (core first)."""
    patches_py = ug_core / "utils" / "patches.py"
    patch_dirs = []
    for base in unique_bases(ug_core, upstream_dir):
        patch_dir = base / "patches"
        if (patch_dir / "series").exists():
            patch_dirs.append(patch_dir)
    if not patches_py.exists() or not patch_dirs:
        print("Warning: patches.py or patch directories not found; skipping patches.")
        return
    patch_bin = find_patch_bin(src_dir)
    cmd = [sys.executable, str(patches_py), "apply"]
    if patch_bin:
        cmd.extend(["--patch-bin", patch_bin])
    cmd.append(str(src_dir))
    cmd.extend(str(patch_dir) for patch_dir in patch_dirs)
    run(cmd)


def apply_domain_substitution(ug_core, src_dir, workdir):
    """Apply domain substitution once, using the core lists (tarball builds)."""
    dom_py = ug_core / "utils" / "domain_substitution.py"
    dom_regex = ug_core / "domain_regex.list"
    dom_list = ug_core / "domain_substitution.list"
    if not (dom_py.exists() and dom_regex.exists() and dom_list.exists()):
        print("Warning: domain substitution files not found; skipping.")
        return
    dom_cache = workdir / "dom-substitution-cache.tar.gz"
    if dom_cache.exists() or dom_cache.is_symlink():
        dom_cache.unlink()
    print(f"Applying domain substitution from {dom_list} ...")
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


def prepare_windows_source(src_dir, upstream_dir, downloads_py, cache_dir):
    """Remove stale tool folders, then unpack the Windows downloads."""
    for rel in (
        "third_party/microsoft_dxheaders/src",
        "third_party/devtools-frontend/src/third_party/esbuild",
    ):
        path = src_dir / rel
        remove_tree(path)
        path.mkdir(parents=True, exist_ok=True)
    downloads_unpack(downloads_py, platform_download_inis("windows", upstream_dir), cache_dir, src_dir)


def populate_windows_rust_toolchain(src_dir):
    """Copy the downloaded Rust toolchains into third_party/rust-toolchain."""
    rust_dst = src_dir / "third_party" / "rust-toolchain"
    src64 = src_dir / "third_party" / "rust-toolchain-x64"
    src86 = src_dir / "third_party" / "rust-toolchain-x86"
    srcarm = src_dir / "third_party" / "rust-toolchain-arm"
    src64_dev = src_dir / "third_party" / "rust-toolchain-x64-dev"
    host_is_64_bit = sys.maxsize > 2**32
    if not src64.exists():
        print("Warning: third_party/rust-toolchain-x64 not found; skipping Rust setup.")
        return
    for rust_src in (src64, src86, srcarm):
        if not rust_src.exists():
            continue
        for dir_name in ("bin", "lib"):
            if dir_name == "bin" and host_is_64_bit != (rust_src == src64):
                continue
            target_dir = rust_dst / dir_name
            target_dir.mkdir(parents=True, exist_ok=True)
            for item in rust_src.glob(f"*/{dir_name}/*"):
                target = target_dir / item.name
                if item.is_dir():
                    shutil.copytree(item, target, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, target)
    if src64_dev.exists():
        for item in src64_dev.glob("*/lib/*"):
            if item.is_dir():
                shutil.copytree(item, rust_dst / "lib" / item.name, dirs_exist_ok=True)
    rustc = src64 / "rustc" / "bin" / "rustc.exe"
    if rustc.exists():
        result = subprocess.run(
            [str(rustc), "--version"],
            check=True,
            stdout=subprocess.PIPE,
            universal_newlines=True,
        )
        (rust_dst / "INSTALLED_VERSION").write_text(result.stdout, encoding="utf-8")
    else:
        print("Warning: rustc.exe not found; cannot write INSTALLED_VERSION.")


def prepare_macos_source(src_dir, upstream_dir, downloads_py, cache_dir):
    """Unpack the macOS downloads and create the links Chromium expects."""
    for rel in (
        "third_party/llvm-build/Release+Asserts",
        "third_party/rust-toolchain",
        "third_party/node/mac",
        "third_party/node/mac_arm64",
    ):
        remove_tree(src_dir / rel)
    (src_dir / "third_party/llvm-build/Release+Asserts").mkdir(parents=True, exist_ok=True)
    (src_dir / "third_party/rust-toolchain/crubit/lib/third_party").mkdir(parents=True, exist_ok=True)
    arch = macos_host_arch()
    if arch == "arm64":
        node_dir = src_dir / "third_party/node/mac_arm64/node-darwin-arm64"
        rust_name = "aarch64-apple-darwin"
        dawn_go_platform = "mac-arm64"
    else:
        node_dir = src_dir / "third_party/node/mac/node-darwin-x64"
        rust_name = "x86_64-apple-darwin"
        dawn_go_platform = "mac-amd64"
    node_dir.mkdir(parents=True, exist_ok=True)
    downloads_unpack(downloads_py, platform_download_inis("macos", upstream_dir), cache_dir, src_dir)
    link_macos_rust_toolchain(src_dir, rust_name, dawn_go_platform)


def link_macos_rust_toolchain(src_dir, rust_name, dawn_go_platform):
    rust_dir = src_dir / "third_party" / "rust-toolchain"
    if not (rust_dir / "rustc").exists():
        print("Warning: third_party/rust-toolchain/rustc not found; skipping links.")
        return
    rust_bin_dir = rust_dir / "bin"
    rust_bin_dir.mkdir(parents=True, exist_ok=True)
    (rust_dir / "lib").mkdir(parents=True, exist_ok=True)
    rust_lib_dir = rust_dir / f"rust-std-{rust_name}" / "lib" / "rustlib" / rust_name / "lib"
    rustc_lib_dir = rust_dir / "rustc" / "lib" / "rustlib" / rust_name / "lib"

    replace_symlink(rust_dir / "rustc" / "bin" / "rustc", rust_bin_dir / "rustc")
    replace_symlink(rust_dir / "cargo" / "bin" / "cargo", rust_bin_dir / "cargo")
    if (rust_dir / "rustfmt-preview").exists():
        replace_symlink(rust_dir / "rustfmt-preview" / "bin" / "rustfmt", rust_bin_dir / "rustfmt")
        replace_symlink(rust_dir / "rustc" / "lib", rust_dir / "rustfmt-preview" / "lib")
    replace_symlink(rust_lib_dir, rustc_lib_dir)
    replace_symlink(rust_dir / "rustc" / "lib" / "rustlib", rust_dir / "lib" / "rustlib")

    # Add the rustc_private crates from rustc-dev to the host sysroot (Crubit).
    rustc_dev_lib_dir = rust_dir / "rustc-dev" / "lib" / "rustlib" / rust_name / "lib"
    if rustc_dev_lib_dir.is_dir():
        for lib in rustc_dev_lib_dir.iterdir():
            lib.rename(rust_lib_dir / lib.name)
    llvm_tools_lib = (
        rust_dir / "llvm-tools-preview" / "lib" / "rustlib" / rust_name / "lib" / "libLLVM.dylib"
    )
    if llvm_tools_lib.exists():
        llvm_tools_lib.rename(rust_lib_dir / "libLLVM.dylib")

    # Chromium's build expects install_name_tool next to the LLVM binaries.
    llvm_bin_dir = src_dir / "third_party" / "llvm-build" / "Release+Asserts" / "bin"
    tool_link = llvm_bin_dir / "install_name_tool"
    if not tool_link.exists() and not tool_link.is_symlink():
        tool_link.symlink_to(llvm_bin_dir / "llvm-install-name-tool")

    # Dawn's GN rules need a Go binary in its toolchain directory.
    go_binary = shutil.which("go")
    if go_binary is None:
        print("Warning: Go not found in PATH; install Go (brew install go) before GN gen.")
        return
    go_dir = src_dir / "third_party" / "dawn" / "tools" / "golang" / dawn_go_platform / "bin"
    go_dir.mkdir(parents=True, exist_ok=True)
    replace_symlink(Path(go_binary), go_dir / "go")


def link_macos_esbuild(src_dir, workdir):
    """Link the Homebrew esbuild npm module into devtools-frontend."""
    esbuild = shutil.which("esbuild")
    if not esbuild and Path("/opt/homebrew/bin/esbuild").exists():
        esbuild = "/opt/homebrew/bin/esbuild"
    npm = shutil.which("npm")
    if not esbuild or not npm:
        print("Warning: esbuild or npm not found; GN gen needs the esbuild module.")
        return
    try:
        version = subprocess.check_output(
            [esbuild, "--version"], universal_newlines=True
        ).strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Warning: could not run esbuild: {exc}")
        return
    module_root = workdir / "esbuild-node"
    module_dir = module_root / "node_modules" / "esbuild"
    installed = None
    package_json = module_dir / "package.json"
    if package_json.exists():
        match = re.search(
            r'"version"\s*:\s*"([^"]+)"',
            package_json.read_text(encoding="utf-8", errors="ignore"),
        )
        if match:
            installed = match.group(1)
    if installed != version:
        print(f"Installing esbuild@{version} for devtools-frontend ...")
        run([
            npm,
            "install",
            "--prefix",
            str(module_root),
            "--no-save",
            "--package-lock=false",
            "--no-bin-links",
            "--ignore-scripts",
            "--omit=optional",
            "--no-audit",
            "--no-fund",
            f"esbuild@{version}",
        ])
    link = src_dir / "third_party" / "devtools-frontend" / "src" / "node_modules" / "esbuild"
    replace_symlink(module_dir, link)


def _read_flag_file(path):
    if path.exists():
        return path.read_text(encoding="utf-8").rstrip() + "\n"
    print(f"Warning: {path} not found; skipping its flags.")
    return ""


def write_args_gn(target, ug_core, upstream_dir, src_dir):
    """Write out/Release/args.gn from upstream flags and build/args.gn."""
    sections = []
    core_flags = _read_flag_file(ug_core / "flags.gn")
    if core_flags:
        sections.append("# ungoogled-chromium flags\n" + core_flags)
    if target == "windows":
        sections.append("# Windows flags\n" + _read_flag_file(upstream_dir / "flags.windows.gn"))
        # Tarball build: no PGO profile and no V8 d8 drumbrake.
        sections.append("chrome_pgo_phase=0\nv8_enable_drumbrake=false\n")
    elif target == "macos":
        sections.append("# macOS flags\n" + _read_flag_file(upstream_dir / "flags.macos.gn"))
        arch = "arm64" if macos_host_arch() == "arm64" else "x64"
        sections.append(f'target_cpu = "{arch}"\n')
    phosphite_flags = _read_flag_file(REPO_ROOT / "build" / "args.gn")
    if phosphite_flags:
        sections.append("# Phosphite overlay flags\n" + phosphite_flags)
    out_dir = src_dir / "out" / OUT_DIR_NAME
    out_dir.mkdir(parents=True, exist_ok=True)
    args_file = out_dir / "args.gn"
    args_file.write_text("\n".join(sections), encoding="utf-8")
    print(f"Wrote {args_file}")


def prepare_source(target, ug_core, upstream_dir, src_dir, workdir):
    """Retrieve, unpack, prune, patch, and substitute the source tree."""
    download_cache = workdir / "download-cache"
    download_cache.mkdir(parents=True, exist_ok=True)
    downloads_py = ug_core / "utils" / "downloads.py"
    core_inis = [ug_core / "downloads.ini"]
    platform_inis = platform_download_inis(target, upstream_dir)

    downloads_retrieve(downloads_py, core_inis + platform_inis, download_cache)
    downloads_unpack(downloads_py, core_inis, download_cache, src_dir)
    prune_binaries(ug_core, src_dir)

    # Platform downloads are unpacked after pruning, so the prune step cannot
    # delete them. Windows patches need the downloaded tools (typescript),
    # so the Windows downloads go in before patching. macOS unpacks its tools
    # after substitution, like the upstream macOS build script.
    if target == "windows":
        prepare_windows_source(src_dir, upstream_dir, downloads_py, download_cache)

    apply_upstream_patches(ug_core, upstream_dir, src_dir)
    apply_domain_substitution(ug_core, src_dir, workdir)

    if target == "windows":
        populate_windows_rust_toolchain(src_dir)
    elif target == "macos":
        prepare_macos_source(src_dir, upstream_dir, downloads_py, download_cache)
        link_macos_esbuild(src_dir, workdir)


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
    else:
        print("Warning: chrome/browser/chrome_browser_main.cc not found.")

    ver_template = src_dir / "components/version_info/version_info_values.h.version"
    if ver_template.exists():
        vtext = ver_template.read_text(encoding="utf-8", errors="ignore")
        new_text = vtext.replace(
            'PRODUCT_NAME "@PRODUCT_FULLNAME@"', 'PRODUCT_NAME "Phosphite"'
        ).replace(
            'PRODUCT_SHORT_NAME "@PRODUCT_SHORTNAME@"', 'PRODUCT_SHORT_NAME "Phosphite"'
        )
        if new_text != vtext:
            ver_template.write_text(new_text, encoding="utf-8")
            print("Patched version_info_values.h.version with Phosphite branding.")
        else:
            print("Warning: version_info_values.h.version placeholders not found.")
    else:
        print("Warning: components/version_info/version_info_values.h.version not found.")


def main():
    parser = argparse.ArgumentParser(description="Apply Phosphite patch overlay")
    parser.add_argument("--target", choices=["windows", "macos", "linux"], default=None)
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
        remove_tree(src_dir)
        src_dir.mkdir(parents=True, exist_ok=True)
        prepare_source(target, ug_core, upstream_dir, src_dir, workdir)
        marker.write_text("ok", encoding="utf-8")

    apply_phosphite_tweaks(src_dir)
    write_args_gn(target, ug_core, upstream_dir, src_dir)

    print("\nDone. Source tree ready at:", src_dir)
    print(f"GN args written to: {src_dir / 'out' / OUT_DIR_NAME / 'args.gn'}")


if __name__ == "__main__":
    main()
