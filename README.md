<div align="center">
  <img src="app/ui/icon.png" width="104" alt="PinDown icon">

  # PinDown

  **A download manager that combines your computers, phones and tablets**

  [![Release](https://img.shields.io/github/v/release/ELjagi623/PinDown?style=flat-square&color=0071e3)](https://github.com/ELjagi623/PinDown/releases/latest)
  ![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011-0071e3?style=flat-square)
  ![macOS](https://img.shields.io/badge/macOS-12%2B%20(Apple%20silicon)-1d1d1f?style=flat-square)
  ![Android](https://img.shields.io/badge/Android-8%2B-34c759?style=flat-square)
  [![License](https://img.shields.io/badge/License-GPL--3.0-lightgrey?style=flat-square)](LICENSE)

  English | [简体中文](README.zh-CN.md)

  [Features](#features) • [Installation](#installation) • [Devices](#adding-devices) • [Steam](#steam) • [Browser extension](#browser-extension) • [Command line](#command-line) • [Privacy](#privacy)

  <img src="docs/window.png" width="780" alt="PinDown main window with two active downloads shared by a computer, two Android phones and an iPhone">
</div>

Campus, dormitory and office networks often limit the speed of each device. PinDown splits a file into segments and lets every connected device download its share over its own Wi-Fi connection. The other devices pass the data straight to the computer where the download was started, which assembles and verifies the file.

On a network limited to about 4 MB/s per device, 228 MB took 38 seconds with one Android phone, compared with 64 seconds on the computer alone.

> [!NOTE]
> Multi-device download helps when the limit applies to each device. It brings no gain where all devices share one limit, as on most home connections. PinDown also works on its own as an everyday download manager.

## Features

- **Multi-device download**: several computers, Android phones, iPhones and iPads can take part in the same download. They join when a download is expected to take long and stay until it is finished.
- **Pair once**: paired computers find each other again and help automatically. There is no fixed main device: the computer on which a download is started coordinates it.
- **Copies from paired computers**: if a paired computer already has the file, PinDown copies it over the local network and verifies that it is the same file, so the limit of the network for each device does not apply. Turn on **Settings > Devices > Offer downloaded files to paired computers** on the computer that has the files (off by default). Both computers need version 1.7 or later.
- **Runs in the background**: PinDown starts with the computer and waits in the system tray or menu bar.
- **Cable and Wi-Fi together**: a computer connected in two ways, by network cable and Wi-Fi or with two Wi-Fi adapters, uses both for the same download.
- **Wi-Fi only**: phones never use mobile data for downloads, and there is no option to allow it.
- **Reliable downloads**: dynamic segmentation, automatic retries, and resume after a pause, a restart or a crash. If the network is lost or requires sign-in, downloads wait and continue on their own.
- **Browser extension**: takes over downloads in Chrome and Edge, adds a download button to videos, and lists all files on a page.
- **Streaming video**: saves HLS and DASH streams as a single MP4 file in the selected quality, or the sound only. HLS broadcasts can be recorded. Subtitles can be saved as SRT files next to the video, by language.
- **Other programs** (off by default): pip, uv, npm and the Hugging Face libraries can download through all devices, using a command from **Settings > Devices**. No settings of these programs or of the system are changed. Access tokens go only from this computer to huggingface.co.
- **BitTorrent**: opens magnet links and `.torrent` files and downloads the files you select. Paired computers and Android phones connected by USB can take part. Public trackers help to find participants for old links; the list can be edited. They are not used for torrents known to be private. Uploading is limited during the download and stops when it is complete.
- **Playback during the download**: opens a video or audio file in the player of the computer while it is still downloading. All devices then fetch what the player needs next, also after jumping ahead. Works with ordinary files, files in torrents and streaming videos.
- **Steam downloads** (Windows, off by default): games that Steam downloads can use all devices as well. See [Steam](#steam).
- **Send files between devices**: send a finished download, or any file dropped on the window, to a paired Android phone or computer, and share files from Android with the computer. Transfers are encrypted, go directly over the local network or the USB cable, continue after an interruption and never replace an existing file. iPhone and iPad are not supported.
- **On your phone**: a paired Android phone shows the downloads of the computer. Pause or resume them there, and get notified when they finish. Links are never sent to the phone.
- **Progress and statistics**: the taskbar icon, or the Dock badge on a Mac, shows the progress. The settings show how much was downloaded and how much time was saved, this month and in total, stored only on this computer.
- **Time saved**: finished downloads show how much time the other devices have saved, compared with the measured speed of this computer alone.
- **Download list**: change the order by dragging, and select several downloads to resume, pause or remove them together. Removed downloads can be restored. If a downloaded file has been deleted or moved, PinDown offers to download it again or remove the record.
- **Speed limit and schedule**: limit the speed of all downloads or of a single one, or set a start time, such as during the night.
- **Queues**: several queues, each with its own order, schedule, number of simultaneous downloads and retries. A queue can keep files up to date and end with an action, such as shutting down the computer.
- **Site grabber**: searches a website for files, with filters for types, addresses and sizes, or saves its pages for offline reading. Searches can be kept as projects.
- **Several links at once**: paste a list of links, or an address with a counter such as `file[001-100].zip`; PinDown checks each one and adds them together. Lists can be imported and exported as text or `.ef2` files.
- **Links of other download managers**: opens `thunder://`, `flashget://` and `qqdl://` links, whether they contain a web, FTP or magnet link. The browser extension takes over clicks on them, as on magnet links.
- **Other download tools**: hand a download to Thunder, IDM, qBittorrent or a program of your choice, from the pop-up when it starts or from the menu of an unfinished task, or copy its link. Only the address is passed on, so files that require sign-in may fail there. Thunder takes web links, magnet links and torrents, IDM web links, qBittorrent magnet links and torrents.
- **Settings for individual sites**: user name and password, number of connections, browser identification and referring page.
- **More control over files**: own file types with their folders, the contents of a ZIP archive before the download, a virus check afterwards, renaming, moving and notes.
- **Data allowance**: downloads pause once a set amount has been reached within a set period.
- **Hugging Face and ModelScope**: downloads whole models and datasets or selected files, also from hf-mirror.com. Models can be saved directly where LM Studio or the Hugging Face library looks for them, ready to use. Files are checked against their published checksums, as are GitHub release files.
- **File verification**: paste a checksum (SHA-256, SHA-512, SHA-1 or MD5) for a new download, or check a finished file with **Verify file…**. A file that does not match is kept but not unpacked.
- **FTP and FTPS**: downloads `ftp://` and `ftps://` links in segments where the server allows it, with resume. Only the computer takes part.
- **Netdisk links**: opens links of Baidu Netdisk, Quark, Aliyun Drive, Xunlei, UC, 115, Tianyi Cloud, China Mobile Cloud, 123, PikPak and Guangya. When a sharing link is copied, PinDown asks whether to open it; sign in to the netdisk in PinDown and select the files. Some netdisks limit the speed of each connection, so PinDown opens many. Some shared files are first saved to a PinDown folder in your netdisk. Not every netdisk has been tried with a real account yet.
- **Pages of files**: paste a GitHub release page and select its files, or paste the sharing link of a file on Google Drive or Dropbox.
- **Everyday tools**: clipboard detection, sorting by file type, extraction of ZIP, RAR and 7z archives (split ones too), a floating speed indicator, and sleep or shutdown when all downloads are complete.
- **Automatic updates** for the Windows program, the Android app and the browser extension. On a Mac, PinDown opens the download page.
- **English and Chinese** interface.

## Installation

Download the latest version from the [Releases page](https://github.com/ELjagi623/PinDown/releases/latest):

| File | Description |
| --- | --- |
| `PinDown-x.y.z-setup.exe` | Installer for Windows. No administrator rights required |
| `PinDown-x.y.z-portable.zip` | Portable version. Extract it and run `PinDown.exe` |
| `PinDown-x.y.z-mac-apple-silicon.dmg` | macOS 12 or later on a Mac with Apple silicon. Drag PinDown to Applications |
| `PinDown-x.y.z-android.apk` | Android app, optional. PinDown can also install it over USB |

Copy a download link, and PinDown offers to download it.

> [!IMPORTANT]
> The programs are not code-signed. If Windows SmartScreen appears, select **More info** > **Run anyway**. If macOS blocks PinDown, open **System Settings > Privacy & Security** and select **Open Anyway**. Windows 10 may also need the [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/).

## Adding devices

Select **Add a device** in the main window, or open **Settings > Devices > Add**. Illustrated steps are shown for every connection that uses a cable.

### Computers

1. Open **Settings > Devices > Add** on both computers.
2. On one of them, select **Pair** next to the other computer.
3. Confirm on both that the same six digits are shown.

From then on, each computer can download through the other whenever both are running PinDown. Windows Firewall may ask for permission the first time; select **Allow**. It is enough if one of the two computers can be reached. To stop sharing, turn off **Allow paired devices to download through this computer**, or remove the device.

A computer never assists over a metered network, or when its battery is low.

### Several network connections on one computer

If a computer is connected by network cable and Wi-Fi at the same time, or has a second Wi-Fi adapter, the additional connection appears as a device of its own. This increases the speed on networks that limit each connection separately. Establish both connections in the system settings, and sign in on each of them if the network requires it.

A connection takes part only if the system confirms that it is a physical network cable or Wi-Fi adapter on an unmetered network. The following never take part: phones connected by USB or Bluetooth, mobile broadband modems, VPNs, virtual machines, and adapters that cannot be identified. Hotspots of iPhones and Android phones are recognized by their network settings and excluded as well.

Whether a router itself uses a mobile network cannot be determined by software. A connection therefore joins automatically only if it uses the same router and the same local network as the main connection. In any other network, the device list shows the adapter as **Unconfirmed**, and PinDown does not access the internet through that connection until you select it and confirm that the network is not a mobile network. The confirmation applies to that network only and can be withdrawn in **Settings > Devices**. Campus networks may require it once for each building.

While a VPN carries all traffic, or a proxy applies to the download, only the main connection is used. Files that require sign-in are also downloaded through the main connection only.

### Android

**On the same Wi-Fi**, without a cable or USB debugging:

1. Scan the QR code under **Add a device > Android**, or download the Android app from the release page, and install it.
2. Connect the phone to the same Wi-Fi as the computer and open the app.
3. Select **Pair** on the computer and confirm on both devices that the same six digits are shown.

If the phone is not listed, select **Phone not listed** and enter the pairing code in the app.

**With a USB cable**, on every network:

1. Select **Use a USB connection** and the brand of the phone. PinDown shows where to find the developer options and [USB debugging](https://developer.android.com/studio/debug/dev-options#enable).
2. Connect the phone and select **Allow** on it.
3. Select **Install app**. The app wakes the phone when it is needed and shows a notification when a download starts.

A phone that already has the app is paired by itself when it is connected by cable and USB debugging is allowed. A phone that was removed on the computer is not added again by itself.

For the cable, PinDown downloads Android Platform Tools from Google. HarmonyOS 5 and later are not supported.

> [!TIP]
> School and hotel networks often isolate devices. If the phone is not found there, use the USB cable.

### iPhone and iPad

No app is required. There are two ways to connect without one:

| | Wi-Fi | USB cable |
| --- | --- | --- |
| **Setup** | Scan the QR code and keep the page open | Trust the computer in Apple Devices, enable Web Inspector in Safari's advanced settings, then scan the QR code |
| **Supported sites** | Sites that permit cross-origin downloads, such as Hugging Face and PyPI | HTTPS sites that do not require sign-in |
| **Network** | Must allow devices to reach each other | Works on networks that isolate devices |

> [!TIP]
> School and hotel networks often isolate devices. If the page does not open on the iPhone, use the USB cable.

The folder `ios` contains the source code of an iPhone app. It is not distributed, because this requires an Apple developer account, and it is not developed further at present.

## Steam

Turn on **Settings > Devices > Use all devices for Steam downloads**. PinDown then tells Steam, while it is running, to request its game files through PinDown, which distributes the requests among this computer, Android phones connected by USB, additional network connections and paired computers. The main window shows the speed of each device. The download speed limit applies to Steam as well.

- Steam writes and verifies the files itself, as always. PinDown does not change Steam's files or the proxy settings of the system, and never closes or restarts Steam.
- PinDown can only be used for this by programs on this computer, and connects only to the known download servers of Steam and its partners. Accounts, sign-ins, purchases and the store are not involved.
- The setting ends with Steam, so PinDown sends it again each time Steam starts. If the option is turned off during a download, PinDown first completes that download and then withdraws the setting; Steam then downloads directly.
- Do not quit PinDown while Steam is downloading through it. Otherwise later Steam downloads may fail until Steam is restarted. PinDown warns you before it quits.
- A download that was already running may continue on this computer only. PinDown shows a message in this case; restarting Steam applies the setting.
- Steam does not document this setting for users. If a future version no longer supports it, PinDown says so once, and Steam downloads as usual.

Phones without a cable, iPhones and iPads do not take part. The option is not available on a Mac, because it has not been tested with Steam for macOS.

## Browser extension

When PinDown is opened for the first time, it offers to connect Microsoft Edge or Google Chrome and shows each step with pictures. The same guide is available at any time in **Settings > Browser > Connect browser**:

1. PinDown opens the browser and copies the address of its extensions page. Paste it into the address bar.
2. Turn on **Developer mode** and select **Load unpacked**.
3. Paste the path of the extension folder, which PinDown has copied, and select the folder. PinDown confirms the connection.

Keep Developer mode turned on, otherwise the browser may disable the extension. PinDown keeps the extension in the folder `.pindown/extension` of your user account and updates it there.

The extension hands downloads to PinDown, including files that require you to be signed in. If PinDown is not running, the browser downloads as usual, and the pop-up of the extension can start PinDown. Rules determine which sites and file sizes are taken over. To download a file with the browser instead, hold Alt (Option on a Mac) while clicking the link. Hold Insert to download it with PinDown regardless of the rules. The extension uses the language of PinDown; its settings also offer Chinese and English.

The context menu of a page downloads the selected links or all files of the page, or searches the whole site. In **Settings > Browser**, you can have PinDown ask for the name and folder of every download, and list file types that stay with the browser.

Other browsers based on Chromium, such as Brave, Vivaldi and Opera, can load the same folder. This has not been tested. Firefox is not supported.

DRM-protected videos cannot be downloaded. The video button is not available on YouTube.

## Command line

The command line needs only Python 3.10 or later and curl, which makes it suitable for scripts.

```bash
python pindown.py LINK -o FOLDER                      # download
python pindown.py LINK --list                         # list files and sizes
python pindown.py LINK --include "*Q4_K_M*.gguf"      # download selected files only
python pindown.py "magnet:?xt=..." -o FOLDER          # magnet links and .torrent files work as well
python pindown.py LINK --to lmstudio                  # save a model for LM Studio; hf: Hugging Face cache
python pindown.py LINK --checksum VALUE               # verify afterwards; exit code 1 if it does not match
```

Computers that were paired in the PinDown window assist here as well. Run the same command again to resume. The exit code is `0` only when every file is complete.

The Windows program accepts the options known from Internet Download Manager and passes them to the open window:

```
PinDown.exe /d LINK /p FOLDER /f NAME /n
```

`/n` starts without a question, `/a` only adds the download to the list, `/s` starts the queues, and `/q` ends PinDown when everything is complete, unless its window is open.

## Compatibility

| Platform | Status |
| --- | --- |
| Windows 11 | Tested |
| Windows 10 | Expected to work, not tested |
| Android over USB | Tested on Android 12 |
| Android on the same Wi-Fi | Pairing and downloading tested on Android 12 over a forwarded connection, not yet between two devices on one Wi-Fi |
| Android over Bluetooth and hotspot | Experimental, off by default |
| iPhone and iPad over USB | Tested on an iPhone, Windows only |
| iPhone and iPad over Wi-Fi | iOS 15 or later, not yet tested on a physical device |
| Several computers | Tested between PinDown instances on one network |
| Several connections on one computer | Selection and binding tested on Windows 11 with one physical adapter, and with a simulated second one; on a Mac, only the selection was checked; not yet with two physical adapters |
| BitTorrent with several devices | Tested with an Android phone over USB, and between PinDown instances |
| Steam downloads, Windows only | Tested with Steam of December 2026 and an Android phone over USB, with downloads started from the Steam console. Not tested with games installed from the Steam library, with paired computers, or with Steam's partner servers in China |
| Sending files | Tested in both directions with an Android 12 phone over USB, and between PinDown instances on one computer; not yet between two devices on one Wi-Fi, nor on a Mac |
| macOS, Apple silicon only | Tested automatically on macOS 15 and 27, not yet used daily |
| iPhone app | Source code only, tested in the iOS Simulator |
| Linux | From source, not tested |

Pages of other cloud drives and ed2k links are not supported; downloads from cloud drives can be passed on by the browser extension. BitTorrent downloads need macOS 15 or later on a Mac; iPhones, iPads and phones without a cable do not take part in them. If a server does not support partial downloads, only the computer is used, as it is for FTP. A user name and password go into the link (`ftp://name:password@host/file`); `ftp://` is not encrypted. RAR and 7z are read by the library that comes with Windows and macOS, so what can be extracted depends on the version of the system: some versions of Windows 10 cannot extract 7z. Archives that require a password are not extracted, nor are 7z archives made with certain filters (such as those for ARM programs) or a few solid RAR archives; these are reported as failed, and the archive stays as it is. Links stored inside an archive are left out.

## Privacy

- PinDown has no account, no analytics and no server of its own.
- Cookies from the browser extension stay on the computer. They are sent only to the site they belong to and never to a phone. They are not saved to disk: after a restart, PinDown requests them from the extension again for unfinished downloads.
- When a connection fails, PinDown checks for internet access at the addresses that Windows, iOS and Android phones use for this purpose. Nothing about the download is included.
- The clipboard is checked for download links only. Content marked as private by password managers is ignored, and detection can be turned off.
- Passwords for sites are encrypted by Windows for your user account. On other systems they are kept in memory only, until PinDown is closed. They are sent only to the site they belong to and never to another device.
- The Hugging Face token is read from this computer and sent only to huggingface.co.
- Paired computers exchange keys that never leave the two devices. Links are encrypted, all data is checked for changes, and a computer is visible to others only while **Add a device** is open.
- To find out whether a paired computer already has a file, PinDown sends only a keyed hash. A computer without the file cannot tell what is being downloaded; a paired computer that has the same file can, and the other way round. Downloads from private windows, with cookies or with a sign-in are neither asked for nor offered.
- An additional network connection of the computer is used only for addresses on the internet. To check that it works, PinDown requests one of the addresses mentioned above through it. The names of networks you have confirmed are stored on this computer only.
- A computer that assists connects only to addresses on the internet, never to devices in its own network.
- To confirm that an iPhone is on the same network and not on mobile data, PinDown compares public IP addresses through Cloudflare or ipify.
- During a BitTorrent download, the other participants can see the public IP address of this computer and of the devices that assist, as with any BitTorrent program.
- For torrents that are not private, PinDown also asks public trackers who shares them. As with any tracker, they learn the public IP address of this computer and the identifier of the torrent. Whether a magnet link belongs to a private torrent can be unknown until its description has arrived; until then it is treated as public, unless the address of its tracker contains a personal key. If it proves to be private, PinDown signs off from the public trackers at once. The list is updated once a month from the public project [ngosang/trackerslist](https://github.com/ngosang/trackerslist). Both can be turned off under **Settings > Advanced**.
- To play a file during its download, PinDown makes it available to the player at an address on this computer that contains a random key. Other computers and web pages cannot open it.
- For the Steam option, PinDown reads the log files that Steam keeps on this computer, to see whether the setting was accepted and which game is being downloaded. Nothing from them is stored or sent, apart from the name of the game, which is shown on the devices that assist.
- Update checks request a public file from GitHub and can be turned off in Settings.
- You sign in to a netdisk on its own web page. PinDown keeps what the sign-in yields, never the password. It is stored on this computer (encrypted by Windows for your user account; on a Mac in a file only your user can read), sent only to that netdisk and never to a phone or another computer. The sign-in to Baidu Netdisk uses the application ID of the OpenList project.

## Building from source

```powershell
pip install -r requirements.txt
python pindown.py        # run
.\build.ps1              # build dist\PinDown\PinDown.exe
```

On a Mac with Apple silicon, `./build_mac.sh` creates `dist/PinDown.app` and a disk image. The iPhone app is built with [XcodeGen](https://github.com/yonaskolb/XcodeGen) and Xcode from the folder `ios`.

`android\build.ps1` builds the Android app, and the small program that lets a phone take part in BitTorrent downloads, with the Android SDK and a JDK, without Gradle. `package.ps1` creates all release files and also needs Inno Setup. Tests are in `tests`; `python tests/all.py` runs all of them.

## License

Copyright (C) 2026 PinDown contributors. PinDown is free software under the [GNU General Public License, version 3](LICENSE), without any warranty. It may be used, changed and distributed, also for a fee; anyone who distributes it or a changed version must provide the source code under the same license.

The netdisk support (`app/netdisk`) follows [GeZi-downloader](https://github.com/huaotem-bot/GeZi-downloader) and [LinkSwift](https://github.com/hmjz100/LinkSwift) and is licensed under the [GNU Affero General Public License, version 3](app/netdisk/LICENSE); section 13 of both licenses allows the two to be combined. Other third-party components are listed in the [third-party notices](THIRD_PARTY_NOTICES.md).

Versions up to 1.2.0 were released under the MIT License. The bundled fonts remain under the SIL Open Font License.

## Acknowledgements

The netdisk support follows [GeZi-downloader](https://github.com/huaotem-bot/GeZi-downloader), [LinkSwift](https://github.com/hmjz100/LinkSwift) and [OpenList](https://github.com/OpenListTeam/OpenList). PinDown uses [pywebview](https://pywebview.flowrl.com), [libtorrent](https://libtorrent.org), [Inter](https://github.com/rsms/inter) and [Source Han Sans](https://github.com/adobe-fonts/source-han-sans).
