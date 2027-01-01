# Third-party notices / 第三方声明

PinDown is distributed under the GNU General Public License, version 3 (see `LICENSE`). It contains or uses the work of others, listed here with their licences.

PinDown 以 GNU 通用公共许可证第 3 版发布（见 `LICENSE`）。下列为其中包含或使用的第三方成果及其许可证。

## Netdisk support / 网盘功能

The folder `app/netdisk` is licensed under the GNU Affero General Public License, version 3 or later (`app/netdisk/LICENSE`, installed as `LICENSE-AGPL.txt`). Section 13 of both licences allows it to be combined with the rest of PinDown. It is a rewrite in Python that follows the work of:

- [GeZi-downloader](https://github.com/huaotem-bot/GeZi-downloader), Copyright (C) its authors, AGPL-3.0, commit fc37d4b: netdisk access and the way connections are used.
- [LinkSwift](https://github.com/hmjz100/LinkSwift), Copyright (C) hmjz100 and contributors, AGPL-3.0, commit b93d749: netdisk access.

The sign-in to Baidu Netdisk uses the Baidu application ID of [OpenList](https://github.com/OpenListTeam/OpenList), as LinkSwift does. PinDown is not affiliated with OpenList or with any netdisk. The names of the netdisks are trademarks of their owners.

百度网盘的授权使用 OpenList 项目的百度应用 ID（与 LinkSwift 相同）。PinDown 与 OpenList 及各网盘服务商无隶属关系，各网盘名称为其所有者的商标。

## Components included in the programs / 随程序分发的组件

| Component | Licence |
| --- | --- |
| [Python](https://www.python.org) and its standard library, including OpenSSL | PSF License; Apache-2.0 (OpenSSL) |
| [pywebview](https://pywebview.flowrl.com) | BSD-3-Clause |
| [bottle](https://bottlepy.org), [proxy_tools](https://github.com/jtushman/proxy_tools) | MIT |
| [pythonnet](https://github.com/pythonnet/pythonnet), [clr_loader](https://github.com/pythonnet/clr-loader) (Windows) | MIT |
| [typing_extensions](https://github.com/python/typing_extensions) | PSF-2.0 |
| Microsoft Edge WebView2 libraries (Windows) | Microsoft Software License |
| [PyObjC](https://github.com/ronaldoussoren/pyobjc) (Mac) | MIT |
| [libtorrent](https://libtorrent.org) | BSD-3-Clause, see `app/libtorrent-license.txt` |
| [Boost](https://www.boost.org), part of libtorrent | BSL-1.0 |
| [PyInstaller](https://pyinstaller.org) start program | GPL-2.0 or later, with an exception for the programs it packs |
| [Inter](https://github.com/rsms/inter) | SIL Open Font License 1.1 |
| [Source Han Sans](https://github.com/adobe-fonts/source-han-sans) | SIL Open Font License 1.1 |
