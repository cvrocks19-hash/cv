# -*- mode: python ; coding: utf-8 -*-
#
# PyInstaller spec file for storage_optimizer.
#
# Build with:
#   pyinstaller storage_optimizer.spec
#
# Output: dist\storage_optimizer.exe

import sys
from pathlib import Path

block_cipher = None

a = Analysis(
    ['storage_optimizer.py'],
    pathex=[str(Path('.').resolve())],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # Trim unused heavy stdlib modules to keep the exe smaller
        'tkinter', 'unittest', 'email', 'html', 'http',
        'xml', 'pydoc', 'doctest', 'difflib',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='storage_optimizer',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,           # compress with UPX if available (reduces exe size)
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,       # keep terminal window — this is a CLI tool
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    # icon='icon.ico',  # uncomment and set path to embed a custom icon
)
