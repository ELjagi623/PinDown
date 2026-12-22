<div align="center">
  <img src="app/ui/icon.png" width="104" alt="PinDown icon">

  # PinDown

  **A download manager that combines your computer, phones and tablets**

  [![Release](https://img.shields.io/github/v/release/ELjagi623/PinDown?style=flat-square&color=0071e3)](https://github.com/ELjagi623/PinDown/releases/latest)
  ![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011-0071e3?style=flat-square)
  ![Android](https://img.shields.io/badge/Android-8%2B-34c759?style=flat-square)
  [![License](https://img.shields.io/badge/License-MIT-lightgrey?style=flat-square)](LICENSE)

  English | [简体中文](README.zh-CN.md)

  [Features](#features) • [Installation](#installation) • [Devices](#adding-devices) • [Browser extension](#browser-extension) • [Command line](#command-line) • [Privacy](#privacy)

  <img src="docs/window.png" width="780" alt="PinDown main window with two active downloads shared by a computer, two Android phones and an iPhone">
</div>

Campus, dormitory and office networks often limit the speed of each device. PinDown splits a file into segments and lets every connected device download its share over its own Wi-Fi connection. The phone passes the data straight to the computer, which assembles and verifies the file.

On a network limited to about 4 MB/s per device, 228 MB took 38 seconds with one Android phone, compared with 64 seconds on the computer alone.

> [!NOTE]
> Multi-device download helps when the limit applies to each device. It brings no gain where all devices share one limit, as on most home connections. PinDown also works on its own as an everyday download manager.

## Features

- **Multi-device download**: several Android phones, iPhones and iPads can take part in the same download. They join when a download is expected to take long and stay until it is finished.
- **Wi-Fi only**: phones never use mobile data for downloads, and there is no option to allow it.
- **Reliable downloads**: dynamic segmentation, automatic retries, and resume after a pause, a restart or a crash.
- **Browser extension**: takes over downloads in Chrome and Edge, adds a download button to videos, and lists all files on a page.
- **Streaming video**: saves HLS and DASH streams as a single MP4 file in the selected quality.
- **Hugging Face**: downloads whole models and datasets or selected files. Files are checked against their published checksums, as are GitHub release files.
- **Everyday tools**: clipboard detection, sorting by file type, ZIP extraction, a floating speed indicator, and sleep or shutdown when all downloads are complete.
- **Automatic updates** for the Windows program, the Android app and the browser extension.
- **English and Chinese** interface.

## Installation

Download the latest version from the [Releases page](https://github.com/ELjagi623/PinDown/releases/latest):

| File | Description |
| --- | --- |
| `PinDown-x.y.z-setup.exe` | Installer for Windows. No administrator rights required |
| `PinDown-x.y.z-portable.zip` | Portable version. Extract it and run `PinDown.exe` |
| `PinDown-x.y.z-android.apk` | Android app, optional. PinDown can also install it over USB |

Copy a download link, and PinDown offers to download it.

> [!IMPORTANT]
> The installer is not code-signed. If Windows SmartScreen appears, select **More info** > **Run anyway**. Windows 10 may also need the [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/).

## Adding devices

Connect the computer and the phone to Wi-Fi, then open **Settings > Devices > Add** in PinDown.

### Android

1. Enable [USB debugging](https://developer.android.com/studio/debug/dev-options#enable) on the phone.
2. Connect it to the computer with a USB cable and select **Allow** on the phone.
3. Select **Install app**. The app wakes the phone when it is needed and shows a notification when a download starts.

If PinDown asks for phone support, it downloads Android Platform Tools from Google.

### iPhone and iPad

No app is required. There are two ways to connect:

| | Wi-Fi | USB cable |
| --- | --- | --- |
| **Setup** | Scan the QR code and keep the page open | Trust the computer in Apple Devices, enable Web Inspector in Safari's advanced settings, then scan the QR code |
| **Supported sites** | Sites that permit cross-origin downloads, such as Hugging Face and PyPI | HTTPS sites that do not require sign-in |
| **Network** | Must allow devices to reach each other | Works on networks that isolate devices |

> [!TIP]
> School and hotel networks often isolate devices. If the page does not open on the iPhone, use the USB cable.

## Browser extension

1. In PinDown, open **Settings > Browser** and select **Show in folder** next to *Browser extension*.
2. Open `chrome://extensions` or `edge://extensions` and turn on **Developer mode**.
3. Select **Load unpacked** and choose that folder.

The extension hands downloads to PinDown, including files that require you to be signed in. If PinDown is not running, the browser downloads as usual. Rules determine which sites and file sizes are taken over.

DRM-protected videos and live broadcasts cannot be downloaded. The video button is not available on YouTube.

## Command line

The command line needs only Python 3.10 or later and curl, which makes it suitable for scripts.

```bash
python pindown.py LINK -o FOLDER                      # download
python pindown.py LINK --list                         # list files and sizes
python pindown.py LINK --include "*Q4_K_M*.gguf"      # download selected files only
```

Run the same command again to resume. The exit code is `0` only when every file is complete.

## Compatibility

| Platform | Status |
| --- | --- |
| Windows 11 | Tested |
| Windows 10 | Expected to work, not tested |
| Android over USB | Tested on Android 12 |
| Android without a cable | Experimental, off by default |
| iPhone and iPad over USB | Tested on an iPhone, Windows only |
| iPhone and iPad over Wi-Fi | iOS 15 or later, not yet tested on a physical device |
| macOS and Linux | From source, not tested |

Torrents, magnet links and cloud drive pages are not supported. If a server does not support partial downloads, only the computer is used.

## Privacy

- PinDown has no account, no analytics and no server of its own.
- Cookies from the browser extension stay on the computer. They are sent only to the site they belong to and never to a phone.
- The clipboard is checked for download links only. Content marked as private by password managers is ignored, and detection can be turned off.
- The Hugging Face token is read from this computer and sent only to huggingface.co.
- To confirm that an iPhone is on the same network and not on mobile data, PinDown compares public IP addresses through Cloudflare or ipify.
- Update checks request a public file from GitHub and can be turned off in Settings.

## Building from source

```powershell
pip install -r requirements.txt
python pindown.py        # run
.\build.ps1              # build dist\PinDown\PinDown.exe
```

`android\build.ps1` builds the Android app with the Android SDK and a JDK, without Gradle. `package.ps1` creates all release files and also needs Inno Setup. Tests are in `tests` and run individually, for example `python tests/test_core.py`.

## Acknowledgements

PinDown uses [pywebview](https://pywebview.flowrl.com), [Inter](https://github.com/rsms/inter) and [Source Han Sans](https://github.com/adobe-fonts/source-han-sans).
