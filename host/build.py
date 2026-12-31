"""PyInstaller 打包 Host：生成 desktop/resources/host/tinycoder-host/ 单目录产物。

用法：python host/build.py
"""

import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _ssl_binaries() -> list[str]:
    """conda 环境的 OpenSSL / libffi 等 DLL 位于 Library/bin，PyInstaller 不会自动收集。"""
    base = pathlib.Path(sys.base_prefix)
    patterns = (
        "libssl*.dll",
        "libcrypto*.dll",
        "ffi*.dll",
        "libffi*.dll",
        "expat.dll",
        "libexpat.dll",
        "sqlite3.dll",
        "libbz2.dll",
        "liblzma.dll",
        "zlib.dll",
    )
    candidates: list[pathlib.Path] = []
    for folder in (base / "Library" / "bin", base / "DLLs", base):
        for pattern in patterns:
            candidates.extend(folder.glob(pattern))
    seen: dict[str, pathlib.Path] = {}
    for path in candidates:
        seen.setdefault(path.name.lower(), path)
    return [f"{path};." for path in seen.values()]


def main() -> int:
    out_dir = ROOT / "desktop" / "resources" / "host"
    work_dir = ROOT / "build" / "pyinstaller"
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--console",
        "--name",
        "tinycoder-host",
        "--distpath",
        str(out_dir),
        "--workpath",
        str(work_dir),
        "--specpath",
        str(work_dir),
        "--paths",
        str(ROOT),
        "--hidden-import",
        "langchain.chat_models",
        "--collect-submodules",
        "langchain",
        "--collect-submodules",
        "langchain_core",
        "--collect-submodules",
        "langgraph",
        "--collect-submodules",
        "uvicorn",
        "--collect-submodules",
        "fastapi",
    ]
    for binary in _ssl_binaries():
        cmd.extend(["--add-binary", binary])
    cmd.append(str(ROOT / "host" / "__main__.py"))
    return subprocess.call(cmd)


if __name__ == "__main__":
    sys.exit(main())
