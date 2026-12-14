# -*- mode: python ; coding: utf-8 -*-
# subhunter-engine: the GUI-less engine (JSON-RPC on stdio) as a one-folder
# build for other programs (OpenCinema). Build from the repo root:
#   pyinstaller packaging/subhunter-engine.spec
# No ffmpeg/alass here: sync uses them only if they are installed (PATH) or
# dropped into the output's bin/ folder.
import os
import sys

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, '..'))
# Bazarr's subliminal fork, subliminal_patch and subzero live in subhunter/vendor
VENDOR = os.path.join(ROOT, 'subhunter', 'vendor')
sys.path.insert(0, VENDOR)

datas = [(os.path.join(ROOT, 'subhunter'), 'subhunter')]
binaries = []
hiddenimports = []
datas += collect_data_files('certifi')
datas += collect_data_files('charset_normalizer')
for pkg in ('subliminal', 'subliminal_patch', 'subzero', 'pysrt', 'py7zr', 'libfilebot', 'pretty'):
    hiddenimports += collect_submodules(pkg)
hiddenimports += ['deathbycaptcha', 'pyads', 'imghdr']
for pkg in ('babelfish', 'cloudscraper', 'fese', 'pysubs2', 'ftfy', 'emoji', 'tld', 'pycountry',
            'guess_language', 'python_anticaptcha', 'lxml', 'bs4', 'html5lib', 'rarfile', 'chardet',
            'guessit', 'rebulk', 'enzyme', 'knowit', 'trakit', 'dogpile.cache'):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(
    [os.path.join(SPECPATH, 'engine_entry.py')],
    pathex=[ROOT, VENDOR],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=['subhunter.vendor', 'customtkinter', 'tkinter', 'PIL.ImageTk'],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='subhunter-engine',
    debug=False,
    strip=False,
    upx=False,
    # A console program: the protocol runs on stdin/stdout. The parent hides
    # the window (OpenCinema starts it with CREATE_NO_WINDOW on Windows).
    console=True,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='subhunter-engine')
