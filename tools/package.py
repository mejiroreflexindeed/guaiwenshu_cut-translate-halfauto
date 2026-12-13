"""Builds the folder a user can unpack and double-click: dist/烤肉工作台-<version>.zip

    python tools/package.py            # builds the interface (needs Node.js) and writes the zip

The zip holds the program and the built interface, not the Python packages or any model: the launcher installs the
packages into a private folder on first run. Nothing of the user's (settings, projects, models) is ever inside it.
"""

from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from studio import __version__  # noqa: E402

KEEP = ["启动烤肉工作台.bat", "requirements.txt", "README.md", "docs"]
SKIP_PARTS = {"__pycache__", ".pytest_cache", "node_modules"}


def main() -> int:
    if "--no-build" not in sys.argv:
        npm = "npm.cmd" if sys.platform == "win32" else "npm"
        if not (ROOT / "web" / "node_modules").is_dir():
            subprocess.run([npm, "install"], cwd=ROOT / "web", check=True)
        subprocess.run([npm, "run", "build"], cwd=ROOT / "web", check=True)
    if not (ROOT / "studio" / "static" / "index.html").is_file():
        print("studio/static 里没有界面文件，先构建界面。")
        return 1
    name = f"烤肉工作台-{__version__}"
    target = ROOT / "dist" / f"{name}.zip"
    target.parent.mkdir(exist_ok=True)
    files = [path for path in (ROOT / "studio").rglob("*") if path.is_file() and not SKIP_PARTS & set(path.parts)]
    for item in KEEP:
        path = ROOT / item
        files += [path] if path.is_file() else [inner for inner in path.rglob("*") if inner.is_file()]
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(files):
            archive.write(path, f"{name}/{path.relative_to(ROOT).as_posix()}")
    print(f"{target}  {target.stat().st_size / 1048576:.1f} MB  {len(files)} 个文件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
