# PyInstaller-Bauanleitung – wird von build.sh aufgerufen.
import os

root = os.path.abspath(os.path.join(SPECPATH, ".."))
image_types = ["public.png", "public.jpeg", "public.tiff", "com.microsoft.bmp",
               "org.webmproject.webp", "com.compuserve.gif"]

a = Analysis(
    [os.path.join(root, "app", "main.py")],
    pathex=[os.path.join(root, "app")],
    hiddenimports=["gui", "gui_base", "gui_canvas", "gui_widgets", "gui_dialogs", "gui_build", "gui_files", "gui_edit", "gui_export", "gui_extra", "gui_more", "gui_obj", "gui_tabs", "worker", "engine", "vector", "laser", "svgimport", "verify"],
    excludes=["tkinter", "numpy"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="SVG Tracer",
          console=False, target_arch=None)
coll = COLLECT(exe, a.binaries, a.datas, name="SVG Tracer")
app = BUNDLE(
    coll,
    name="SVG Tracer.app",
    icon=os.path.join(root, "build", "icon.icns"),
    bundle_identifier="local.svgtracer",
    version="1.5.0",
    info_plist={
        "CFBundleDisplayName": "SVG Tracer",
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "12.0",
        "CFBundleDocumentTypes": [{
            "CFBundleTypeName": "SVG-Tracer-Projekt",
            "CFBundleTypeRole": "Editor",
            "LSHandlerRank": "Owner",
            "CFBundleTypeExtensions": ["svgtrace"],
        }, {
            "CFBundleTypeName": "Bild",
            "CFBundleTypeRole": "Viewer",
            "LSHandlerRank": "Alternate",
            "LSItemContentTypes": image_types,
        }],
    },
)
