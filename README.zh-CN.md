<div align="center">
  <img src="app/ui/icon.png" width="104" alt="PinDown 图标">

  # PinDown

  **让多台电脑、手机和平板协同下载同一个文件的下载工具**

  [![Release](https://img.shields.io/github/v/release/ELjagi623/PinDown?style=flat-square&color=0071e3&label=%E7%89%88%E6%9C%AC)](https://github.com/ELjagi623/PinDown/releases/latest)
  ![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011-0071e3?style=flat-square)
  ![macOS](https://img.shields.io/badge/macOS-12%2B%20(Apple%20silicon)-1d1d1f?style=flat-square)
  ![Android](https://img.shields.io/badge/Android-8%2B-34c759?style=flat-square)
  [![License](https://img.shields.io/badge/License-GPL--3.0-lightgrey?style=flat-square)](LICENSE)

  [English](README.md) | 简体中文

  [功能](#功能) • [安装](#安装) • [添加设备](#添加设备) • [Steam](#steam) • [浏览器扩展](#浏览器扩展) • [命令行](#命令行) • [隐私](#隐私)

  <img src="docs/window-zh.png" width="780" alt="PinDown 主窗口：电脑、两台安卓手机和一台 iPhone 正在协同下载">
</div>

校园、宿舍和办公网络通常会限制每台设备的速度。PinDown 将文件分段，由每台设备通过各自的 Wi-Fi 连接下载其中一部分；其他设备将数据直接传给发起下载的电脑，由其合并并校验文件。

在每台设备限速约 4 MB/s 的网络中，下载 228 MB 仅用电脑需 64 秒，加入一台安卓手机后为 38 秒。

> [!NOTE]
> 协同下载适用于按设备限速的网络。如果所有设备共用同一带宽上限（多数家庭宽带如此），则不会有速度提升。PinDown 也可以单独作为日常下载工具使用。

## 功能

- **多设备协同下载**：多台电脑、安卓手机、iPhone 和 iPad 可参与同一个下载任务。预计耗时较长时自动加入，并持续至下载完成。
- **一次配对，自动协助**：已配对的电脑会自动互相发现并参与下载。不设固定的主设备，由发起下载的电脑负责调度。
- **从已配对的电脑复制**：如果已配对的电脑上已有相同文件，PinDown 会经局域网直接复制，并校验文件是否一致，不受网络对每台设备的限速影响。需在拥有文件的电脑上开启“设置 > 设备 > 向已配对的电脑提供已下载的文件”（默认关闭）。两台电脑均需 1.7 或更高版本。
- **后台运行**：PinDown 随电脑启动，在系统托盘或菜单栏中待命。
- **有线与无线同时使用**：电脑同时连接网线和 Wi-Fi，或装有两块无线网卡时，可共同用于同一个下载任务。
- **仅使用 Wi-Fi**：手机下载从不使用移动数据，也不提供相关选项。
- **稳定下载**：动态分段、自动重试，暂停、重启或意外退出后均可断点续传。网络中断或需要登录认证时自动等待，恢复后继续下载。
- **浏览器扩展**：接管 Chrome 和 Edge 的下载，在视频上显示下载按钮，并列出网页中的全部文件。
- **流媒体视频**：将 HLS 和 DASH 视频保存为单个 MP4 文件，可选择清晰度或仅保存音频，并可录制 HLS 直播。可按语言将字幕保存为 SRT 文件，与视频存放在一起。
- **边下边播**：视频或音频文件下载期间，即可在电脑的播放器中打开。所有设备会优先下载播放器接下来需要的部分，拖动进度后同样如此。适用于普通文件、种子中的文件和流媒体视频。
- **Steam 下载**（仅 Windows，默认关闭）：Steam 下载游戏时也可使用所有设备，详见 [Steam](#steam)。
- **其他程序**（默认关闭）：pip、uv、npm 和 Hugging Face 库可通过“设置 > 设备”中提供的命令使用所有设备下载。不更改这些程序或系统的任何设置。访问令牌仅由本机发送至 huggingface.co。
- **BT 下载**：支持磁力链接和 `.torrent` 种子文件，可选择需要下载的文件。已配对的电脑和通过 USB 连接的安卓手机可参与下载。安装浏览器扩展后，点击网页中的磁力链接即可添加。公共 Tracker 可帮助较旧的链接找到参与者，列表可编辑，且不用于已知的私有种子。下载期间限制上传速度，完成后停止上传。
- **设备间传输文件**：可将已完成的下载或拖入窗口的文件发送到已配对的安卓手机或电脑，也可从安卓手机分享文件到电脑。文件经加密后通过局域网或 USB 数据线直接传输，支持断点续传，不会覆盖已有文件。暂不支持 iPhone 和 iPad。
- **在手机上查看和控制**：在已配对的安卓手机上查看电脑的下载进度，可暂停、继续，并在完成时收到通知。手机不会收到链接。
- **进度与统计**：任务栏图标（Mac 为程序坞角标）显示下载进度；设置中可查看本月与累计的下载量和节省时间，数据仅保存在本机。
- **节省时间**：下载完成后，显示协同下载节省的时间，以电脑单独下载时的实测速度为基准。
- **下载列表**：拖动调整下载顺序；可选择多个下载，统一继续、暂停或移除。误移除的下载可以撤销。已下载的文件被删除或移动后，可直接重新下载或移除记录。
- **限速与定时**：限制所有任务或单个任务的下载速度，或设定开始时间，例如在夜间下载。
- **下载队列**：可建立多个队列，分别设置顺序、启动时间、同时下载数和重试次数。队列可定期更新文件，并在完成后执行指定操作，例如关机。
- **网站抓取**：在网站中搜索文件，可按类型、地址和大小筛选，也可保存网页供离线浏览。搜索条件可保存为项目。
- **批量下载**：一次粘贴多个链接，或使用 `file[001-100].zip` 形式的编号地址，逐一检查后统一添加。下载列表可导入和导出为文本或 `.ef2` 文件。
- **专用链接**：支持迅雷 `thunder://`、快车 `flashget://` 和旋风 `qqdl://` 链接，其中可包含网页、FTP 或磁力链接。安装浏览器扩展后，点击网页中的此类链接即可添加。
- **交给其他工具**：开始下载时在弹窗中，或在未完成任务的右键菜单中，改用迅雷、IDM、qBittorrent 或自行指定的程序下载，也可复制链接。仅传递下载地址，需要登录才能下载的文件在其他工具中可能失败。迅雷接收网页链接、磁力链接和种子，IDM 接收网页链接，qBittorrent 接收磁力链接和种子。
- **网站设置**：为单个网站设置用户名和密码、连接数、浏览器标识和来源网页。
- **文件管理**：自定义文件类型及其文件夹，下载前查看 ZIP 压缩包的内容，下载后扫描病毒，并可重命名、移动文件和添加备注。
- **流量限额**：在设定时间内达到限额后暂停下载。
- **Hugging Face 和魔搭社区**：下载完整的模型、数据集或指定文件，也支持 hf-mirror.com。模型可直接保存到 LM Studio 或 Hugging Face 库读取的位置，下载后即可使用。这些文件和 GitHub Release 文件会按官方校验值进行校验。
- **校验文件**：新建下载时可粘贴校验值（SHA-256、SHA-512、SHA-1 或 MD5），已下载的文件可用“校验文件…”核对。不一致的文件予以保留，但不会自动解压。
- **FTP 和 FTPS**：下载 `ftp://` 和 `ftps://` 链接，服务器支持时分段下载并可断点续传。仅使用电脑下载。
- **网盘链接**：解析百度网盘、夸克网盘、阿里云盘、迅雷云盘、UC 网盘、115 网盘、天翼云盘、移动云盘、123 云盘、PikPak 和光鸭网盘的链接。复制分享链接时弹窗询问是否解析；在 PinDown 中登录对应网盘后选择文件下载。部分网盘限制单条连接的速度，PinDown 会同时建立多条连接。部分分享文件需先转存到网盘的 PinDown 文件夹才能下载。网盘功能尚未逐一使用真实账号验证。
- **文件页面**：粘贴 GitHub Release 页面后可选择需要下载的文件，也可直接粘贴 Google Drive 和 Dropbox 的文件分享链接。
- **常用功能**：剪贴板链接识别、按类型分类保存、ZIP、RAR、7z 自动解压（含分卷）、悬浮球显示速度，以及全部完成后睡眠或关机。
- **自动更新**：Windows 程序、安卓 App 和浏览器扩展均可自动更新。在 Mac 上，PinDown 会打开下载页面。
- **中英文界面**。

## 安装

从 [Releases 页面](https://github.com/ELjagi623/PinDown/releases/latest)下载最新版本：

| 文件 | 说明 |
| --- | --- |
| `PinDown-x.y.z-setup.exe` | Windows 安装包，无需管理员权限 |
| `PinDown-x.y.z-portable.zip` | 便携版，解压后运行 `PinDown.exe` |
| `PinDown-x.y.z-mac-apple-silicon.dmg` | 适用于搭载 Apple 芯片的 Mac，需 macOS 12 或更高版本。将 PinDown 拖入“应用程序”即可 |
| `PinDown-x.y.z-android.apk` | 安卓 App，可选；也可由 PinDown 通过 USB 安装 |

复制下载链接后，PinDown 会提示下载。

> [!IMPORTANT]
> 程序没有商业代码签名。如果 Windows 提示“已保护你的电脑”，请选择**更多信息** > **仍要运行**。如果 macOS 阻止打开 PinDown，请前往**系统设置 > 隐私与安全性**，选择**仍要打开**。Windows 10 可能还需要安装 [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)。

## 添加设备

在主窗口中选择**添加设备**，或打开**设置 > 设备 > 添加**。使用数据线的连接方式均提供图示步骤。

### 电脑

1. 在两台电脑上均打开**设置 > 设备 > 添加**。
2. 在其中一台上，选择另一台电脑旁的**配对**。
3. 在两台电脑上确认显示的六位数字一致。

此后，只要两台电脑都在运行 PinDown，即可相互协助下载。首次使用时 Windows 防火墙可能请求授权，请选择**允许**；两台电脑中有一台可被访问即可。如需停止，可关闭**允许已配对的设备通过此电脑下载**，或移除该设备。

电脑处于按流量计费的网络或电量不足时，不会协助下载。

### 一台电脑的多个网络连接

电脑同时连接网线和 Wi-Fi，或装有第二块无线网卡时，另一个连接会作为单独的设备显示。在按连接限速的网络中，下载速度会相应提升。请先在系统设置中建立两个连接；如果网络需要登录认证，每个连接均需分别登录。

仅当系统确认该连接来自实体有线或无线网卡，且不按流量计费时，才会参与下载。以下连接一律不参与：通过 USB 或蓝牙连接的手机、移动宽带上网卡、VPN、虚拟机，以及无法识别的网卡。iPhone 和安卓手机的热点会根据其网络参数识别并排除。

软件无法判断路由器自身是否使用移动网络，因此，仅当另一个连接与主连接使用同一路由器且处于同一局域网时，才会自动参与下载。在其他网络中，设备列表会显示**需确认网络**；在确认该网络不是移动网络之前，PinDown 不会通过该连接访问互联网。确认仅对该网络有效，可在**设置 > 设备**中撤回。校园网中，不同楼宇可能需要分别确认一次。

VPN 接管全部流量，或下载需经过代理时，仅使用主连接。需要登录才能下载的文件也仅通过主连接下载。

### 安卓

**通过同一 Wi-Fi**，无需数据线和 USB 调试：

1. 扫描**添加设备 > Android** 中的二维码，或从发布页面下载安卓 App 并安装。
2. 将手机连接至与电脑相同的 Wi-Fi，然后打开 App。
3. 在电脑上选择**配对**，并在两台设备上确认显示的六位数字相同。

如果手机未显示，请选择**手机未显示**，并在 App 中输入配对码。

**通过 USB 数据线**，适用于所有网络：

1. 选择**使用 USB 连接**和手机品牌。PinDown 会图示开发者选项和 [USB 调试](https://developer.android.com/studio/debug/dev-options#enable)的位置。
2. 连接手机，并在手机上选择**允许**。
3. 选择**安装 App**。App 会在需要时唤醒手机，并在开始下载时显示通知。

手机上已安装 App 时，连接数据线并允许 USB 调试后即自动配对。在电脑上移除过的手机不会自动加回。

使用数据线时，PinDown 将从 Google 下载 Android 平台工具。不支持 HarmonyOS 5 及更高版本。

> [!TIP]
> 学校和酒店的网络通常会隔离设备。如果在此类网络中未找到手机，请使用 USB 数据线。

### iPhone 和 iPad

无需安装 App 即可使用，有两种连接方式：

| | Wi-Fi | USB 数据线 |
| --- | --- | --- |
| **设置** | 扫描二维码，并保持页面打开 | 在“Apple 设备”中信任电脑，在 Safari 高级设置中启用“网页检查器”，然后扫描二维码 |
| **支持的网站** | 允许跨域下载的网站，例如 Hugging Face 和 PyPI | 无需登录的 HTTPS 网站 |
| **网络要求** | 网络须允许设备互访 | 可用于隔离设备的网络 |

> [!TIP]
> 学校和酒店的网络通常会隔离设备。如果 iPhone 无法打开页面，请使用 USB 数据线。

`ios` 目录包含 iPhone App 的源代码。由于分发需要 Apple 开发者账号，该 App 不提供安装包，目前也不再继续开发。

## Steam

开启“设置 > 设备 > Steam 下载使用所有设备”后，PinDown 会在 Steam 运行时通知它通过 PinDown 获取游戏文件，并将请求分配给本机、通过 USB 连接的安卓手机、本机的其他网络连接和已配对的电脑。主窗口显示每台设备的速度，下载限速对 Steam 同样有效。

- 文件仍由 Steam 写入和校验。PinDown 不修改 Steam 的文件和系统代理设置，也不会关闭或重新启动 Steam。
- 该功能仅供本机程序使用，且只连接 Steam 及其合作方的已知下载服务器，不涉及账号、登录、购买和商店。
- 该设置在 Steam 退出后失效，因此 PinDown 会在 Steam 每次启动后重新发送。在下载过程中关闭此功能时，PinDown 会先完成当前下载，再撤销设置，Steam 随后直接下载。
- Steam 正在通过 PinDown 下载时，请勿退出 PinDown，否则 Steam 后续的下载可能失败，需重新启动 Steam 才能恢复。退出前 PinDown 会给出提示。
- 开启前已在进行的下载可能仍仅使用本机，此时 PinDown 会给出提示，重新启动 Steam 后生效。
- Steam 未向用户公开说明此设置。如果后续版本不再支持，PinDown 会提示一次，Steam 下载照常进行。

未连接数据线的手机、iPhone 和 iPad 不参与。由于尚未在 macOS 版 Steam 上测试，Mac 上不提供此功能。

## 浏览器扩展

首次打开 PinDown 时，程序会询问是否连接 Microsoft Edge 或 Google Chrome，并以图文方式引导完成每一步。之后也可以随时通过**设置 > 浏览器 > 连接浏览器**打开该教程：

1. PinDown 打开浏览器并复制扩展页面的地址，将其粘贴到地址栏。
2. 开启**开发者模式**（Edge 中为**开发人员模式**），选择**加载未打包的扩展程序**（Edge 中为**加载解压缩的扩展**）。
3. 粘贴 PinDown 已复制的扩展文件夹路径，并选择该文件夹。PinDown 会提示已连接。

请保持开发者模式开启，否则浏览器可能停用此扩展。扩展保存在用户目录下的 `.pindown/extension` 文件夹中，并随 PinDown 更新。

扩展会将下载交由 PinDown 处理，包括需要登录的文件。PinDown 未运行时，浏览器照常下载，也可从扩展弹出窗口启动 PinDown。可通过规则设置接管哪些网站和多大的文件。按住 Alt 键（Mac 为 Option 键）点击链接时，由浏览器下载。按住 Insert 键点击时，无论规则如何，均由 PinDown 下载。扩展默认使用 PinDown 的界面语言，也可在扩展的设置中选择中文或 English。

通过网页的右键菜单，可下载选中的链接或此页的全部文件，也可抓取整个网站。在**设置 > 浏览器**中，可设置每次下载前确认文件名和文件夹，并指定由浏览器下载的文件类型。

Brave、Vivaldi、Opera 等基于 Chromium 的浏览器可加载同一文件夹，但尚未经过测试。不支持 Firefox。

无法下载受 DRM 保护的视频。YouTube 上不提供视频下载按钮。

## 命令行

命令行仅需 Python 3.10 或更高版本以及 curl，适合在脚本中使用。

```bash
python pindown.py 链接 -o 文件夹                      # 下载
python pindown.py 链接 --list                         # 列出文件和大小
python pindown.py 链接 --include "*Q4_K_M*.gguf"      # 仅下载指定文件
python pindown.py "magnet:?xt=..." -o 文件夹          # 同样支持磁力链接和 .torrent 文件
python pindown.py 链接 --to lmstudio                  # 将模型保存到 LM Studio；hf 为 Hugging Face 缓存
python pindown.py 链接 --checksum 校验值              # 下载后核对，不一致时退出码为 1
```

已在 PinDown 窗口中配对的电脑也会参与命令行下载。重新运行同一条命令即可续传。仅当全部文件下载完成时，退出码才为 `0`。

Windows 程序支持 Internet Download Manager 的命令行参数，并将其转交给已打开的窗口：

```
PinDown.exe /d 链接 /p 文件夹 /f 文件名 /n
```

`/n` 表示直接开始而不询问，`/a` 表示仅添加到列表，`/s` 表示启动队列，`/q` 表示全部完成后退出 PinDown（窗口打开时除外）。

## 兼容性

| 平台 | 状态 |
| --- | --- |
| Windows 11 | 已测试 |
| Windows 10 | 预计可用，尚未测试 |
| 安卓（USB） | 已在 Android 12 上测试 |
| 安卓（同一 Wi-Fi） | 已在 Android 12 上通过转发连接测试配对和下载，尚未在同一 Wi-Fi 的两台设备之间测试 |
| 安卓（蓝牙和热点） | 实验性功能，默认关闭 |
| iPhone 和 iPad（USB） | 已在 iPhone 上测试，仅支持 Windows |
| iPhone 和 iPad（Wi-Fi） | 需要 iOS 15 或更高版本，尚未在真机上测试 |
| 多台电脑 | 已在同一网络的多个 PinDown 之间测试 |
| 一台电脑的多个网络连接 | 已在 Windows 11 上使用一块实体网卡和一块模拟网卡测试识别与绑定；在 Mac 上仅测试了识别；尚未使用两块实体网卡测试 |
| Steam 下载，仅 Windows | 已使用 2026 年 12 月版 Steam 和通过 USB 连接的安卓手机测试，下载由 Steam 控制台启动。尚未测试从 Steam 游戏库安装游戏、已配对的电脑和 Steam 在中国的合作方服务器 |
| 多设备 BT 下载 | 已通过 USB 连接的安卓手机及多个 PinDown 之间测试 |
| 设备间传输文件 | 已通过 USB 与 Android 12 手机双向测试，并在同一电脑的多个 PinDown 实例之间测试；尚未在同一 Wi-Fi 的两台设备之间及 Mac 上测试 |
| macOS（仅限 Apple 芯片） | 已在 macOS 15 和 27 上通过自动测试，尚未经过日常使用 |
| iPhone App | 仅提供源代码，已在 iOS 模拟器中测试 |
| Linux | 可从源码运行，尚未测试 |

不支持其他网盘页面和 ed2k 链接；网盘文件可在浏览器中下载，由扩展转交 PinDown。BT 下载在 Mac 上需要 macOS 15 或更高版本；iPhone、iPad 和未连接数据线的手机不参与 BT 下载。如果服务器不支持分段下载，则仅使用电脑下载，FTP 下载也是如此。用户名和密码写在链接中（`ftp://用户名:密码@主机/文件`）；`ftp://` 不加密。RAR 和 7z 由 Windows 和 macOS 自带的组件读取，能否解压取决于系统版本，部分 Windows 10 版本无法解压 7z。需要密码的压缩包、使用部分过滤器（如针对 ARM 程序的过滤器）制作的 7z，以及少数固实 RAR 无法解压，将提示解压失败并保留原压缩包。压缩包内的链接不会解出。

## 隐私

- PinDown 没有账号、统计分析，也没有自己的服务器。
- 浏览器扩展提供的 Cookie 仅保留在本机，只发送给所属网站，不会发送到手机。Cookie 不写入磁盘；重启后，PinDown 会为未完成的下载向扩展重新获取。
- 连接失败时，PinDown 会访问 Windows、iOS 和安卓手机用于检测网络的公共地址，以判断网络是否可用，其中不包含任何下载信息。
- 剪贴板仅用于识别下载链接，会忽略密码管理器标记为私密的内容，也可以关闭此功能。
- 网站密码由 Windows 针对当前用户账户加密保存。在其他系统上，密码仅保留在内存中，退出 PinDown 后即清除。密码只发送给所属网站，不会发送到其他设备。
- Hugging Face 令牌从本机读取，仅发送给 huggingface.co。
- 配对密钥仅保存在两台设备上。链接经过加密，所有数据均校验是否被篡改；仅在打开“添加设备”时，其他电脑才能发现此电脑。
- 查找已配对的电脑上是否已有相同文件时，PinDown 只发送加密摘要，没有该文件的电脑无法得知正在下载的内容；拥有同一文件的已配对电脑可以得知此电脑正在下载该文件，反之亦然。来自无痕窗口、使用 Cookie 或需要登录的下载既不查询，也不提供。
- 电脑的其他网络连接仅用于访问互联网地址。为检查该连接是否可用，PinDown 会通过它访问上述公共地址之一。已确认的网络名称仅保存在此电脑上。
- 协助下载的电脑仅连接互联网地址，不会连接其所在局域网中的设备。
- 为确认 iPhone 与电脑处于同一网络且未使用移动数据，PinDown 会通过 Cloudflare 或 ipify 比较公网 IP 地址。
- 开启 Steam 功能后，PinDown 会读取 Steam 保存在本机的日志，以确认设置是否生效以及正在下载的游戏。除游戏名称会显示在协助设备上外，日志内容不会被保存或发送。
- 进行 BT 下载时，其他参与者可以看到此电脑及协助设备的公网 IP 地址，所有 BT 软件均如此。
- 对于非私有种子，PinDown 还会向公共 Tracker 查询参与者。与任何 Tracker 一样，它们会获知此电脑的公网 IP 地址和种子的标识。在获取种子信息之前，可能无法判断磁力链接是否属于私有种子；此时按公开种子处理，但其 Tracker 地址包含个人密钥的除外。一旦确认为私有种子，PinDown 会立即从公共 Tracker 注销。列表每月从公开项目 [ngosang/trackerslist](https://github.com/ngosang/trackerslist) 更新一次。两项功能均可在**设置 > 高级**中关闭。
- 边下边播时，PinDown 通过本机上一个包含随机密钥的地址向播放器提供文件，其他电脑和网页无法打开该地址。
- 检查更新时仅向 GitHub 请求一个公开文件，可在设置中关闭。
- 网盘登录在各网盘的网页中完成，PinDown 只保存登录后得到的凭据，不保存密码。凭据保存在本机（Windows 针对当前用户账户加密，Mac 为仅当前用户可读的文件），只发送给对应网盘，不发送到手机或其他电脑。百度网盘的授权使用 OpenList 项目的应用 ID。

## 从源码构建

```powershell
pip install -r requirements.txt
python pindown.py        # 运行
.\build.ps1              # 生成 dist\PinDown\PinDown.exe
```

在搭载 Apple 芯片的 Mac 上，`./build_mac.sh` 生成 `dist/PinDown.app` 和磁盘映像。iPhone App 使用 [XcodeGen](https://github.com/yonaskolb/XcodeGen) 和 Xcode 从 `ios` 目录构建。

`android\build.ps1` 使用 Android SDK 和 JDK 构建安卓 App，以及手机参与 BT 下载所需的小程序，无需 Gradle。`package.ps1` 生成全部发布文件，另需 Inno Setup。测试位于 `tests`，运行 `python tests/all.py` 可执行全部测试。

## 许可证

Copyright (C) 2026 PinDown contributors。PinDown 是自由软件，以 [GNU 通用公共许可证第 3 版](LICENSE)（GPL 3.0）发布，不提供任何担保。允许使用、修改和分发，包括收费分发；分发 PinDown 或其修改版本时，须以相同许可证提供源代码。

网盘功能（`app/netdisk`）依据 [GeZi-downloader](https://github.com/huaotem-bot/GeZi-downloader) 和 [LinkSwift](https://github.com/hmjz100/LinkSwift) 编写，以 [GNU Affero 通用公共许可证第 3 版](app/netdisk/LICENSE)（AGPL 3.0）发布；两种许可证的第 13 条允许二者合并。其他第三方组件见[第三方声明](THIRD_PARTY_NOTICES.md)。

1.2.0 及更早版本以 MIT 许可证发布。随附字体仍适用 SIL 开放字体许可证。

## 致谢

网盘功能参考了 [GeZi-downloader](https://github.com/huaotem-bot/GeZi-downloader)、[LinkSwift](https://github.com/hmjz100/LinkSwift) 和 [OpenList](https://github.com/OpenListTeam/OpenList)。PinDown 使用了 [pywebview](https://pywebview.flowrl.com)、[libtorrent](https://libtorrent.org)、[Inter](https://github.com/rsms/inter) 和[思源黑体](https://github.com/adobe-fonts/source-han-sans)。
