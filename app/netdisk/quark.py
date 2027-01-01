# SPDX-License-Identifier: AGPL-3.0-or-later
"""Quark netdisk (pan.quark.cn). How it works is in _ali_family.py; follows GeZi-downloader and LinkSwift, see NOTICE.md."""
from ._ali_family import Ucpro


class Quark(Ucpro):
    key = "quark"
    name_zh, name_en = "夸克网盘", "Quark Drive"
    login_url = "https://pan.quark.cn/"
    api = "https://drive-pc.quark.cn"
    web = "https://pan.quark.cn"
    suffix = "quark.cn"
    hosts = ("pan.quark.cn",)
    pr, ve = "ucpro", "3.14.2"
    connections = 512                       # GeZi's default for this site
    ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) quark-cloud-drive/3.14.2 "
          "Chrome/112.0.5615.165 Electron/24.1.3.8 Safari/537.36 Channel/pckk_other_ch")
    web_ua = ua
    # LinkSwift's token way, which it has for Quark only; addresses and User-Agent as in the script
    _AS = "pr=ucpro&fr=pc&sys=win32&ve=6.9.7.761"
    social_url = ("https://drive-social-api.quark.cn/1/clouddrive/chat/conv/file/acquire_dl_token?" + _AS
                  + "&fr=win&la=zh-CN&ch=pckk%40product_guanwan")
    fast_url = "https://drive-pc.quark.cn/1/clouddrive/file/download?" + _AS
    fast_ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 "
               "Safari/537.36 QuarkPC/6.9.7.761 QuarkCloudDrivePC/6.9.7.761 quark-cloud-drive/2.5.40")


provider = Quark()
