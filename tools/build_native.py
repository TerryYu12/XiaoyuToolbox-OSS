# -*- coding: utf-8 -*-
"""Build script for the optional Rust native acceleration module (_xy_native.pyd).

Locates Cargo from PATH, CARGO_HOME, or a workspace-local .toolchains directory,
compiles rust_native in release mode, installs _xy_native.pyd into the repo root,
verifies PE import hygiene (no external MinGW runtime DLLs), and smoke-tests import.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CRATE_DIR = ROOT / "rust_native"
TARGET_DLL = CRATE_DIR / "target" / "release" / "_xy_native.dll"
OUT_PYD = ROOT / "_xy_native.pyd"

FORBIDDEN_DLL_PREFIXES = ("libgcc", "libstdc++", "libwinpthread")


def _find_toolchain_paths() -> tuple[Path, dict[str, str]]:
    env = os.environ.copy()
    env["PYO3_PYTHON"] = sys.executable

    which_cargo = shutil.which("cargo")
    if which_cargo:
        return Path(which_cargo), env

    cargo_home_env = env.get("CARGO_HOME")
    if cargo_home_env:
        cand = Path(cargo_home_env) / "bin" / "cargo.exe"
        if cand.is_file():
            return cand, env

    # Check workspace-local isolated toolchain (<workroom>/.toolchains/cargo/bin)
    for parent in ROOT.parents:
        toolchains = parent / ".toolchains"
        cand = toolchains / "cargo" / "bin" / "cargo.exe"
        if cand.is_file():
            env["CARGO_HOME"] = str(toolchains / "cargo")
            env["RUSTUP_HOME"] = str(toolchains / "rustup")
            tmp_dir = toolchains / "tmp"
            if tmp_dir.is_dir():
                env["TEMP"] = str(tmp_dir)
                env["TMP"] = str(tmp_dir)
            cargo_bin = str(toolchains / "cargo" / "bin")
            w64_bin = toolchains / "w64devkit" / "bin"
            path_parts = [cargo_bin]
            if w64_bin.is_dir():
                path_parts.insert(0, str(w64_bin))
                # Keep rustc's self-contained MinGW CRT/libgcc_eh while routing raw-dylib dlltool to w64devkit
                if "CARGO_ENCODED_RUSTFLAGS" not in env and "RUSTFLAGS" not in env:
                    flags = [
                        "-C",
                        "link-arg=-static-libgcc",
                        "-C",
                        "link-self-contained=yes",
                        "-C",
                        f"dlltool={w64_bin / 'dlltool.exe'}",
                    ]
                    env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(flags)
            env["PATH"] = os.pathsep.join(path_parts) + os.pathsep + env.get("PATH", "")
            return cand, env

    raise RuntimeError(
        "cargo.exe not found on PATH, CARGO_HOME, or workspace .toolchains/cargo/bin"
    )


def _atomic_copy(src: Path, dst: Path) -> None:
    fd, tmp_name = tempfile.mkstemp(
        prefix=".tmp_xy_native_", suffix=".pyd", dir=str(dst.parent)
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copy2(src, tmp_path)
        os.replace(tmp_path, dst)
    except PermissionError as exc:
        tmp_path.unlink(missing_ok=True)
        raise PermissionError(
            f"Cannot replace {dst} (possibly locked by a running process): {exc}"
        ) from exc
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _check_pe_imports(pyd_path: Path) -> list[str]:
    import pefile

    pe = pefile.PE(str(pyd_path))
    try:
        imports: list[str] = []
        if hasattr(pe, "DIRECTORY_ENTRY_IMPORT"):
            for entry in pe.DIRECTORY_ENTRY_IMPORT:
                dll_name = entry.dll.decode("ascii", errors="replace")
                imports.append(dll_name)
        bad = [
            dll
            for dll in imports
            if dll.lower().startswith(FORBIDDEN_DLL_PREFIXES)
        ]
        if bad:
            raise RuntimeError(
                f"Forbidden MinGW runtime DLL dependencies found in {pyd_path.name}: {bad}"
            )
        return imports
    finally:
        pe.close()


def main() -> int:
    cargo_exe, env = _find_toolchain_paths()
    print(f"[build_native] cargo: {cargo_exe}")
    print(f"[build_native] python: {sys.executable}")

    res = subprocess.run(
        [str(cargo_exe), "build", "--release"],
        cwd=str(CRATE_DIR),
        env=env,
    )
    if res.returncode != 0:
        print(f"[build_native] cargo build failed (exit={res.returncode})", file=sys.stderr)
        return res.returncode

    if not TARGET_DLL.is_file():
        print(f"[build_native] expected output missing: {TARGET_DLL}", file=sys.stderr)
        return 1

    _atomic_copy(TARGET_DLL, OUT_PYD)
    print(f"[build_native] installed: {OUT_PYD} ({OUT_PYD.stat().st_size:,} bytes)")

    imports = _check_pe_imports(OUT_PYD)
    print(f"[build_native] PE imports ({len(imports)}): {', '.join(imports)}")

    smoke = subprocess.run(
        [
            sys.executable,
            "-c",
            "import _xy_native; print('[build_native] import ok, version=' + _xy_native.version())",
        ],
        cwd=str(ROOT),
        env=env,
    )
    return smoke.returncode


if __name__ == "__main__":
    raise SystemExit(main())
