# Third-party materials

These are inside the release files. Of all this the repository itself contains only the Gradle Wrapper (`android/gradlew`, `android/gradlew.bat` and `android/gradle/wrapper`, Apache License 2.0, https://github.com/gradle/gradle) and the license texts in `pc/licenses`.

## PhoneCam-Windows.zip

The full license texts are in the `licenses` folder of the zip.

| What | License | Source |
|---|---|---|
| Qt 6.12.1 | LGPL 3.0 | https://download.qt.io/official_releases/qt/6.12/6.12.1/ |
| PySide6 and shiboken6 6.12.1 | LGPL 3.0 | https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/ |
| OpenCV 5.1.0 without its FFmpeg library | Apache License 2.0 | https://github.com/opencv/opencv |
| opencv-python 5.1.0.95, the Python package of OpenCV | MIT | https://github.com/opencv/opencv-python |
| Intel IPP (inside OpenCV) | Intel Simplified Software License | https://github.com/opencv/opencv_3rdparty |
| NumPy 2.5.5 with OpenBLAS and LAPACK | BSD 3-Clause, smaller parts under other free licenses | https://github.com/numpy/numpy |
| Python 3.14 | PSF License Version 2 | https://www.python.org |
| Microsoft Visual C++ Runtime, `VCRUNTIME140*.dll` and `MSVCP140*.dll` | Microsoft Distributable Code | https://learn.microsoft.com/cpp/windows/redistributing-visual-cpp-files |
| PyInstaller 6.22.3, the part that starts the .exe | GPL 2.0 or later with an exception that allows any program to be distributed with it | https://github.com/pyinstaller/pyinstaller |

Qt, PySide6 and shiboken6 are used unchanged under the LGPL 3.0. They are separate files in `_internal\PySide6` and `_internal\shiboken6`, so you can replace them with your own builds of the same version.

These projects include other software:

- Qt: https://doc.qt.io/qt-6/licenses-used-in-qt.html
- OpenCV (libjpeg-turbo, libpng, libtiff, libwebp, OpenJPEG, zlib, Protobuf, FlatBuffers, HarfBuzz, CLAPACK and more): `licenses\OpenCV.txt`
- NumPy: `licenses\NumPy.txt`
- Python: `licenses\Python.txt` and https://docs.python.org/3.14/license.html

## PhoneCam.apk

| What | License | Source |
|---|---|---|
| AndroidX: activity 1.9.3, core 1.13.1, lifecycle 2.6.2, savedstate 1.2.1 and the small libraries they need | Apache License 2.0 | https://github.com/androidx/androidx |
| Kotlin standard library 2.0.21 | Apache License 2.0 | https://github.com/JetBrains/kotlin |
| kotlinx.coroutines 1.6.4 | Apache License 2.0 | https://github.com/Kotlin/kotlinx.coroutines |
| Guava ListenableFuture 1.0 | Apache License 2.0 | https://github.com/google/guava |

The text of the Apache License 2.0: https://www.apache.org/licenses/LICENSE-2.0

## OBS Studio

OBS Studio is not included, you install it yourself. PhoneCam hands the picture to the camera driver that comes with it. The code for this, `pc/virtualcam.py`, was written for PhoneCam and contains no code of OBS. PhoneCam is not affiliated with or endorsed by the OBS Project.
