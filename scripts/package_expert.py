"""Build the WorkBuddy expert ZIP from this repository."""
from pathlib import Path
import zipfile

root = Path(__file__).resolve().parents[1]
out = root / 'dist'
out.mkdir(exist_ok=True)
dest = out / 'mool-fe-edta.zip'
with zipfile.ZipFile(dest, 'w', zipfile.ZIP_DEFLATED) as z:
    for p in sorted((root / 'agent').rglob('*')):
        if p.is_file() and '__pycache__' not in p.parts:
            z.write(p, 'mool-fe-edta/' + p.relative_to(root / 'agent').as_posix())
with zipfile.ZipFile(dest) as z:
    assert z.testzip() is None
print(dest)
