"""Freeze the preview's offline rules executable on the target platform."""
from importlib.metadata import distribution
from pathlib import Path
from platform import python_version
import shutil
import subprocess
import sys
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "macbert-rules"


def main(output):
    path = Path(output).resolve()
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--name", "macbert-rules",
        "--paths", str(SOURCE), "--collect-data", "pypinyin",
        "--add-data", f"{SOURCE / 'legal_redactor/lexicon'}:legal_redactor/lexicon",
        "--distpath", str(path), "--workpath", str(path / "build"), "--specpath", str(path / "build"),
        str(SOURCE / "macbert_rules.py"),
    ], check=True)
    notices = path / "macbert-rules" / "licenses"
    notices.mkdir(exist_ok=True)
    for package, filename in (("pypinyin", "LICENSE.txt"), ("PyInstaller", "COPYING.txt")):
        installed = distribution(package)
        item = next(file for file in installed.files if file.name == filename and "licenses" in file.parts)
        shutil.copyfile(installed.locate_file(item), notices / f"{package}.txt")
    prefix = Path(sys.base_prefix)
    candidates = (prefix / "LICENSE.txt", prefix / "LICENSE", Path(sys._stdlib_dir) / "LICENSE.txt")
    local = next((file for file in candidates if file.is_file()), None)
    license_file = notices / "CPython.txt"
    if local:
        shutil.copyfile(local, license_file)
    else:
        with urlopen(f"https://raw.githubusercontent.com/python/cpython/v{python_version()}/LICENSE", timeout=30) as reply:
            license_file.write_bytes(reply.read())


if __name__ == "__main__":
    main(*sys.argv[1:])
