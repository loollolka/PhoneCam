# The recipe of PhoneCam.exe for PyInstaller: one folder, no console. build.cmd prepares everything and runs it.
import re
import shutil
import sys
from importlib.metadata import distribution
from pathlib import Path

from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo)

NAME = "PhoneCam"
VERSION = re.search(r'^VERSION = "(.+)"', Path(SPECPATH, "phonecam.py").read_text(encoding="utf-8"), re.M)[1]

numbers = (*map(int, VERSION.split(".")), 0)
details = {
    "FileDescription": NAME,  # Task Manager shows this one
    "FileVersion": VERSION,
    "InternalName": NAME,
    "OriginalFilename": f"{NAME}.exe",
    "ProductName": NAME,
    "ProductVersion": VERSION,
    "Comments": "The camera of an Android phone as a webcam",
}
version = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[StringFileInfo([StringTable("040904B0", [StringStruct(*item) for item in details.items()])]),
          VarFileInfo([VarStruct("Translation", [0x0409, 1200])])])

# Parts of the libraries that PhoneCam never loads: video files, software OpenGL, picture formats, encryption
unused_files = re.compile(
    r"opencv_videoio_ffmpeg|opengl32sw|qt6svg|qt6pdf|translations|"
    r"plugins/(generic|iconengines|imageformats|networkinformation|tls)/|"
    r"platforms/q(direct2d|minimal|offscreen)|lib(crypto|ssl)-3", re.I)
unused_modules = ["tkinter", "ssl", "_ssl", "_hashlib"]


def used(files):
    return [f for f in files if not unused_files.search(f[0].replace("\\", "/"))]


analysis = Analysis(["phonecam.py"], pathex=[SPECPATH], excludes=unused_modules)
exe = EXE(PYZ(analysis.pure), analysis.scripts, [], exclude_binaries=True,
          name=NAME, icon="icon.ico", version=version, console=False, upx=False)
COLLECT(exe, used(analysis.binaries), used(analysis.datas), name=NAME, upx=False)

# The licenses of everything inside go into a folder next to the program
opencv = distribution("opencv-python-headless")
numpy_files = [file for file in distribution("numpy").files if "licenses" in file.parts]
texts = {
    "THIRD-PARTY-NOTICES.txt": Path(SPECPATH).parent.joinpath("THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8"),
    "Python.txt": Path(sys.base_prefix, "LICENSE.txt").read_text(encoding="utf-8"),
    "NumPy.txt": "\n\n".join(file.read_text(encoding="utf-8") for file in numpy_files),
    "OpenCV.txt": opencv.read_text("LICENSE-3RD-PARTY.txt"),
    "opencv-python.txt": opencv.read_text("LICENSE.txt"),
}
folder = Path(DISTPATH, NAME, "licenses")
shutil.copytree(Path(SPECPATH, "licenses"), folder)
for name, text in texts.items():
    (folder / name).write_text(text, encoding="utf-8")
