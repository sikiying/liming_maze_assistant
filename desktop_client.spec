# -*- mode: python ; coding: utf-8 -*-
"""The launcher carries the interpreter bootstrap and shared third-party code.
Each imported project module is compiled into its own updatable file.
"""
from pathlib import Path
import os

from PyInstaller.utils.hooks import collect_all

root = Path(SPECPATH)
vc = Path(os.environ['LIMING_BUILD_VC'])
name = '多开账户管理'
datas = [(str(root / 'apply_incremental_update.ps1'), '.')]
binaries = [(str(vc / '*.dll'), '.')]
hidden = ['liming_maze_assistant', 'rapidocr_onnxruntime', 'onnxruntime.capi._pybind_state',
          'mitmproxy.tools.main', 'Crypto.Cipher.AES', 'Crypto.Util.Padding', 'msgpack']
for package in ('rapidocr_onnxruntime', 'mitmproxy'):
    extra_data, extra_bin, extra_imports = collect_all(package)
    datas.extend(extra_data)
    binaries.extend(extra_bin)
    hidden.extend(extra_imports)

# Collection modes do not import otherwise unreachable scripts (build tools,
# tests, server-only modules). Keep the application out of the embedded PYZ.
external = {p.stem: 'pyc' for p in root.glob('*.py') if p.stem != 'desktop_entry'}
a = Analysis([str(root / 'desktop_entry.py')], pathex=[str(root)],
             binaries=binaries, datas=datas, hiddenimports=hidden,
             module_collection_mode=external, excludes=['frida'], optimize=0)
embedded = {entry[0] for entry in a.pure}
if embedded.intersection(external):
    raise RuntimeError(f'Unexpected embedded project code: {embedded.intersection(external)}')
compiled = {dest for dest, _, _ in a.datas}
for module in ('multi_account_manager_app', 'liming_maze_assistant', 'app_update', 'multi_instance'):
    if module + '.pyc' not in compiled:
        raise RuntimeError(f'Missing compiled application module: {module}')
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], name=name, exclude_binaries=True, console=False,
          strip=False, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name=name, strip=False, upx=False)
