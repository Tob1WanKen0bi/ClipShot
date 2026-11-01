"""Puts the licences next to a built .exe: ClipShot's GPL, the third-party notices and LGPL,
and the Python and NumPy licences from this very build. Called by build.bat."""
import importlib.metadata
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
dest = Path(sys.argv[1])
lic = dest / "licenses"
lic.mkdir(parents=True, exist_ok=True)
shutil.copy(ROOT / "LICENSE", dest / "LICENSE.txt")
for f in (ROOT / "licenses").iterdir():
    shutil.copy(f, lic / f.name)
python = Path(sys.base_prefix) / "LICENSE.txt"
if python.is_file():
    shutil.copy(python, lic / "Python-LICENSE.txt")
numpy = next(f for f in importlib.metadata.files("numpy") if str(f).endswith("licenses/LICENSE.txt"))
shutil.copy(numpy.locate(), lic / "NumPy-LICENSE.txt")
print(lic)
