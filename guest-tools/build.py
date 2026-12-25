"""Build the portable executable without pip or external build tools."""
import os
from pathlib import Path
from zipfile import ZipFile, ZipInfo

root = Path(__file__).resolve().parent
app = root / 'utm-guest.pyz'
with app.open('wb') as output:
    output.write(b'#!/usr/bin/env python3\n')
    with ZipFile(output, mode='w') as archive:
        for name in sorted((root / 'utmguest').glob('*.py')):
            archive.writestr(ZipInfo('utmguest/' + name.name), name.read_bytes())
        archive.writestr(ZipInfo('__main__.py'), (root / 'utm-guest').read_bytes())
os.chmod(app, 0o755)
print(app.name)
