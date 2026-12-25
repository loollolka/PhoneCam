@echo off
rem Builds PhoneCam into the dist folder next to this file:
rem   dist\PhoneCam\PhoneCam.exe  for the computer, needs Python 3.12 or newer, 64-bit
rem   dist\PhoneCam.apk           for the phone, needs the Android SDK and Java 17 or newer, Android Studio brings both
rem If the tools for one of them are missing, the other one is still built.
rem Temporary files go into a folder that is deleted at the end, your own Python stays as it is.
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if not exist dist mkdir dist

set "READY="
call :computer && set "READY=1"
echo.
call :phone && set "READY=1"
echo.
if not defined READY goto nothing
echo Done, look here / Готово, смотри здесь: %~dp0dist
pause
exit /b 0

:nothing
echo Nothing was built / Ничего не собрано.
pause
exit /b 1


:computer
rem "py" comes with Python from python.org even if it is not in PATH
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY goto nopython
%PY% -c "import struct, sys; sys.exit(sys.version_info < (3, 12) or struct.calcsize('P') != 8)" >nul 2>nul
if errorlevel 1 goto nopython

set "WORK=%TEMP%\phonecam-build"
if exist "%WORK%" rmdir /s /q "%WORK%"
set "PYINSTALLER_CONFIG_DIR=%WORK%\cache"

echo [1/3] Downloading the libraries for the computer... / Скачиваю библиотеки для компьютера...
%PY% -m venv "%WORK%\venv" || goto pcfailed
"%WORK%\venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -r pc\requirements-build.txt || goto pcfailed

echo [2/3] Building the program for the computer... / Собираю программу для компьютера...
"%WORK%\venv\Scripts\python.exe" -m PyInstaller --noconfirm --log-level WARN --distpath "%WORK%\dist" --workpath "%WORK%\work" pc\PhoneCam.spec || goto pcfailed
if exist dist\PhoneCam.old rmdir /s /q dist\PhoneCam.old
if exist dist\PhoneCam ren dist\PhoneCam PhoneCam.old || goto busy
xcopy "%WORK%\dist\PhoneCam" dist\PhoneCam /e /i /q /y >nul || goto pcfailed
if exist dist\PhoneCam.old rmdir /s /q dist\PhoneCam.old
rmdir /s /q "%WORK%"
exit /b 0

:nopython
echo The program for the computer was not built: Python 3.12 or newer, 64-bit, was not found. Install it from https://www.python.org/downloads/
echo Программа для компьютера не собрана: не найден Python 3.12 или новее, 64-бит. Установи его с https://www.python.org/downloads/
exit /b 1

:busy
echo dist\PhoneCam cannot be replaced. If PhoneCam is running from there, close it: right-click its icon near the clock, Exit.
echo Не удалось заменить dist\PhoneCam. Если PhoneCam запущен оттуда, закрой его: правый щелчок по значку у часов, «Выйти».
exit /b 1

:pcfailed
echo The program for the computer was not built, see above / Программа для компьютера не собрана, причина выше.
exit /b 1


:phone
rem Android Studio puts the SDK and Java here
if not defined ANDROID_HOME if exist "%LOCALAPPDATA%\Android\Sdk" set "ANDROID_HOME=%LOCALAPPDATA%\Android\Sdk"
if not defined JAVA_HOME if exist "%ProgramFiles%\Android\Android Studio\jbr\bin\java.exe" set "JAVA_HOME=%ProgramFiles%\Android\Android Studio\jbr"
if not defined ANDROID_HOME if not exist android\local.properties goto noandroid
if not defined JAVA_HOME where java >nul 2>nul || goto noandroid

echo [3/3] Building the app for the phone... / Собираю приложение для телефона...
call android\gradlew.bat -p android assembleRelease --no-daemon --console=plain --quiet || goto phonefailed
copy /y android\app\build\outputs\apk\release\app-release.apk dist\PhoneCam.apk >nul || goto phonefailed
exit /b 0

:noandroid
echo The app for the phone was not built: the Android SDK or Java was not found. Install Android Studio, it brings both: https://developer.android.com/studio
echo Приложение для телефона не собрано: не найден Android SDK или Java. Установи Android Studio, в ней есть и то и другое: https://developer.android.com/studio
exit /b 1

:phonefailed
echo The app for the phone was not built, see above / Приложение для телефона не собрано, причина выше.
exit /b 1
