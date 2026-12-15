# -*- mode: python ; coding: utf-8 -*-
# Compilazione per macOS (Apple Silicon): pyinstaller mac/Taglio.spec  (dalla cartella principale)
import os
from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = os.path.abspath(os.getcwd())
datas = [(os.path.join(ROOT, 'web'), 'web'), (os.path.join(ROOT, 'ai'), 'ai')]
binaries = [(os.path.join(ROOT, 'bin', 'ffmpeg'), 'bin'), (os.path.join(ROOT, 'bin', 'ffprobe'), 'bin')]
hidden = ['cv2', 'numpy', 'PIL.Image', 'openvino', 'app'] + collect_submodules('webview')
for pkg in ('openvino', 'cv2'):
    d, b, h = collect_all(pkg)
    datas += d; binaries += b; hidden += h

VIDEO_TYPES = ['public.movie', 'public.video', 'public.mpeg-4', 'com.apple.quicktime-movie', 'public.avi',
               'org.matroska.mkv', 'org.webmproject.webm', 'public.mpeg-2-transport-stream', 'public.mpeg', 'public.3gpp',
               'com.microsoft.windows-media-wmv', 'public.mpeg-2-video']

a = Analysis([os.path.join(ROOT, 'mac', 'macmain.py')], pathex=[ROOT], binaries=binaries, datas=datas,
             hiddenimports=hidden, excludes=['tkinter', 'matplotlib', 'IPython'], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='Taglio', debug=False, strip=False, upx=False,
          console=False, argv_emulation=True, target_arch='arm64')
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='Taglio')
app = BUNDLE(coll, name='Taglio.app', icon=os.path.join(ROOT, 'mac', 'taglio.icns'), bundle_identifier='it.taglio.app',
             info_plist={
                 'CFBundleDisplayName': 'Taglio',
                 'CFBundleShortVersionString': '1.0',
                 'CFBundleVersion': '1.0',
                 'LSMinimumSystemVersion': '12.3',
                 'NSHighResolutionCapable': True,
                 'LSApplicationCategoryType': 'public.app-category.video',
                 'CFBundleDocumentTypes': [{
                     'CFBundleTypeName': 'Video',
                     'CFBundleTypeRole': 'Viewer',
                     'LSHandlerRank': 'Alternate',
                     'LSItemContentTypes': VIDEO_TYPES,
                 }],
                 'NSAppleEventsUsageDescription': 'Taglio usa le finestre del Finder per scegliere video e cartelle.',
             })
