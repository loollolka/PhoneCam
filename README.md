# PhoneCam

English | [Русский](README.ru.md)

The camera of an Android phone becomes a webcam for a Windows PC. The picture goes over your home network: no cable, no account, no cloud. Discord, Zoom and browsers see it as an ordinary camera.

There are two parts, an app for the phone and a program for the computer. The computer also needs [OBS Studio](https://obsproject.com/): PhoneCam uses the camera driver that comes with it.

## Download

- **[Download PhoneCam-Windows.zip](https://github.com/loollolka/PhoneCam/releases/latest/download/PhoneCam-Windows.zip)** for the computer (64 MB, Windows 10 or 11, 64-bit)
- **[Download PhoneCam.apk](https://github.com/loollolka/PhoneCam/releases/latest/download/PhoneCam.apk)** for the phone (1.6 MB, Android 8.0 or newer)

**On the computer**

1. Install [OBS Studio](https://obsproject.com/) if you do not have it. Only its camera driver is used, OBS itself does not have to run.
2. Unpack the zip into a folder where it will stay and run `PhoneCam.exe` from the `PhoneCam` folder.
3. The program has no paid signature, so Windows may show "Windows protected your PC": click "More info", then "Run anyway". The SHA-256 of every file is in the release notes, and you can build the program yourself, see below.
4. If the Windows firewall asks about access to the network, allow it for private networks. Without this the phone cannot find the computer.

**On the phone**

1. Open this page on the phone, download `PhoneCam.apk` and open the file.
2. Android asks to allow installing apps from the browser: allow it, go back and press Install. If Google Play Protect warns about an unknown app, choose "More details", then "Install anyway".
3. Open PhoneCam and allow access to the camera. The phone finds the computer by itself, and the picture appears in the window.

Then choose the camera **OBS Virtual Camera** in Discord, Zoom or the browser. A program that was open while you installed OBS may need a restart to see it.

Both parts start in English. To switch to Russian, use "Language" in the window and on the phone.

**To update**, exit PhoneCam on the computer (right-click its icon near the clock, then Exit), delete the old folder and put the new one in its place. On the phone open the new .apk. The settings stay.

**To remove it**, turn off "Start with Windows", exit the program, then delete its folder and `%APPDATA%\PhoneCam`. The app on the phone is removed like any other.

## Screenshots

| | |
|---|---|
| **The window on the computer**<br>[![The window on the computer](docs/computer-en.jpg)](docs/computer-en.jpg) | **The app on the phone**<br>[![The app on the phone](docs/phone-en.jpg)](docs/phone-en.jpg) |
| **Waiting for the phone**<br>[![Waiting for the phone](docs/waiting-en.jpg)](docs/waiting-en.jpg) | **OBS Studio is not installed**<br>[![OBS Studio is not installed](docs/no-obs-en.jpg)](docs/no-obs-en.jpg) |

The person and the room are drawn, the names and the address are made up.

## What is inside

- **The phone finds the computer by itself**, without codes and without typing an address. If your network does not let it search, the address can be entered by hand.
- **All cameras of the phone**: wide, main, tele and front, also those that are missing from the usual list, if the phone lets apps open them.
- **Zoom, focus and light.** Tap the picture on the phone or click it in the window to focus on that spot.
- **720p or 1080p**, up to 30 frames per second, three levels of quality.
- **Control from both sides.** The buttons on the phone and in the window do the same and stay in step.
- **The screen of the phone can be off**: it turns black at the lowest brightness, after 15 seconds by itself if you like. The picture also goes on while the phone is locked.
- **In the window**: bars or a filled frame when the phone stands upright, mirroring, start with Windows, an icon near the clock.

## Requirements

- **A phone with Android 8.0 or newer.** Zoom needs Android 11 or newer. Which cameras and resolutions there are and whether there is a light depends on the phone.
- **Windows 10 version 1809 or newer, or Windows 11, 64-bit.** So far it was run only on Windows 11.
- **OBS Studio** with its virtual camera: the usual installer from [obsproject.com](https://obsproject.com/) or the Steam version. With the .zip version of OBS, find `virtualcam-install.bat` in its folder and run it once as administrator. Without the driver PhoneCam shows the picture only in its own window and says what is missing.
- **The phone and the computer in the same network.** The computer may be connected by cable. Guest Wi-Fi usually keeps devices apart, PhoneCam does not work there.
- **Good Wi-Fi.** With normal quality 1080p takes about 20 to 70 Mbit/s and 720p about 10 to 30 (estimated from ordinary photos). If the picture stutters, try 5 GHz Wi-Fi, 720p or low quality.

## If the phone does not find the computer

1. Check that PhoneCam is running on the computer and that its window does not report a port taken by another program.
2. Allow `PhoneCam.exe` in the Windows firewall, and make sure that Windows treats your network as private, not public.
3. Turn off VPN on the phone and on the computer, and leave the guest Wi-Fi.
4. Enter the address by hand: press "Computer" on the phone and type the address that the window on the computer shows.

## Good to know

- **No sound.** PhoneCam sends only the picture, for your voice choose another microphone.
- **Use it in a network that you trust.** The connection has no password and is not encrypted, and the phone sends the picture to the first computer with PhoneCam that answers. Nothing goes to the internet.
- **The Camera app of Windows does not show this camera**, and neither do some other apps from the Microsoft Store: they do not support cameras of the kind that OBS makes (DirectShow).
- **Only one program at a time can feed the OBS camera.** If the virtual camera is started in OBS, PhoneCam says that it is taken and waits until it is free.
- **For long calls** keep the phone on a charger. If the picture stops when the screen is off, allow PhoneCam to work without battery restrictions in the settings of the phone.
- **The close button** hides the window, and the camera keeps working. To exit, right-click the icon near the clock. Windows 11 may keep it behind the ^ arrow.
- **Without Wi-Fi** the hotspot of the phone or USB tethering also joins the two into one network. This should work, but it was not checked.

## How it works

- **UDP 47800**: the phone asks the network `PCAM?`, the computer answers `PCAM!` with its port and its name.
- **TCP 47801**: the phone sends JPEG pictures (length, rotation, data) and its state as JSON. The computer sends commands, one line of JSON for each: camera, zoom, focus, light, resolution, quality.
- The computer unpacks the pictures, turns them upright and writes them into the memory that the camera driver of OBS reads, see `pc/virtualcam.py`.

## Building

1. For the program install [Python](https://www.python.org/downloads/) 3.12 or newer, 64-bit. For the app install [Android Studio](https://developer.android.com/studio).
2. Double-click `build.cmd`. The result appears in the `dist` folder. If only one of the two is installed, only that part is built.

An .apk that you built has a different signature, so remove the installed app before installing yours.

To run the program without building it:

```
python -m pip install -r pc\requirements.txt
python pc\phonecam.py
```

The texts of the program are written in place as pairs, `T("русский", "English")`, the texts of the app are in `android/app/src/main/res/values` and `values-ru`. The program can save pictures of its window with made-up data: `python pc\phonecam.py --shots <folder> --lang=en`. The tests of the app need no phone: run `gradlew.bat testReleaseUnitTest` in the `android` folder.

The release files contain Qt, OpenCV, Python and other libraries, see [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md). PhoneCam is not affiliated with or endorsed by the OBS Project.
