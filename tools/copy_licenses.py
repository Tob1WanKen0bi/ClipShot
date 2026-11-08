"""Gathers the licences of a build: ClipShot's GPL, the third-party notices with the LGPL and
Apache licence, and the Python and NumPy licences of this very build. Called by build.bat and
build-mac.sh.

    copy_licenses.py DEST            DEST/LICENSE.txt and DEST/licenses/..., to share next to
                                     the .exe or the app
    copy_licenses.py --bundle DEST   all of them in DEST itself, which the build puts inside the
                                     program, where the About box shows them

Fails if one is missing, so a build never goes out without them."""
import importlib.metadata
import shutil
import sys
import sysconfig
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def python_license() -> Path:
    # Windows: next to python.exe. macOS and Linux: in the standard library's folder.
    for folder in (Path(sys.base_prefix), Path(sysconfig.get_paths()["stdlib"])):
        if (folder / "LICENSE.txt").is_file():
            return folder / "LICENSE.txt"
    sys.exit("Python's LICENSE.txt was not found; the build needs it.")


def numpy_license() -> Path:
    for f in importlib.metadata.files("numpy") or []:
        if str(f).replace("\\", "/").endswith("dist-info/licenses/LICENSE.txt") or \
                str(f).replace("\\", "/").endswith("dist-info/LICENSE.txt"):
            return Path(f.locate())
    sys.exit("NumPy's LICENSE.txt was not found; the build needs it.")


def main(args: list[str]) -> None:
    bundle = args[:1] == ["--bundle"]
    if bundle:
        args = args[1:]
    if len(args) != 1:
        sys.exit(__doc__)
    dest = Path(args[0])
    lic = dest if bundle else dest / "licenses"
    if bundle and lic.exists():
        shutil.rmtree(lic)                # nothing left over from an earlier build
    lic.mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / "LICENSE", dest / "LICENSE.txt")
    for f in (ROOT / "licenses").iterdir():
        shutil.copy(f, lic / f.name)
    shutil.copy(python_license(), lic / "Python-LICENSE.txt")
    shutil.copy(numpy_license(), lic / "NumPy-LICENSE.txt")
    print(lic)


if __name__ == "__main__":
    main(sys.argv[1:])
