# SPDX-License-Identifier: AGPL-3.0-or-later
"""UC netdisk (drive.uc.cn). How it works is in _ali_family.py; follows GeZi-downloader and LinkSwift, see NOTICE.md."""
from ._ali_family import Ucpro


class UC(Ucpro):
    key = "uc"
    name_zh, name_en = "UC网盘", "UC Drive"
    login_url = "https://drive.uc.cn/"
    api = "https://pc-api.uc.cn"            # drive.uc.cn is only the website; it answers these paths with a page
    web = "https://drive.uc.cn"
    suffix = "uc.cn"
    hosts = ("drive.uc.cn", "fast.uc.cn")
    pr, ve = "UCBrowser", "1.8.8"
    connections = 256                       # GeZi's default for this site
    ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) uc-cloud-drive/2.5.20 "
          "Chrome/100.0.4896.160 Electron/18.3.5.4-b478491100 Safari/537.36 Channel/ucpan_other_ch")
    # who is signed in is only told to a browser
    web_ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/120.0.0.0 Safari/537.36")
    extra_headers = {"Sec-Ch-Ua": '"Not=A?Brand";v="99", "Chromium";v="100", "Google Chrome";v="100"'}


provider = UC()
