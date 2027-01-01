# Netdisk support

The files in this folder are licensed under the GNU Affero General Public License, version 3 or later (see `LICENSE` here).
The rest of PinDown is under the GNU General Public License, version 3; section 13 of both licences allows the two to be
combined.

They are a rewrite in Python that follows the work of:

- [GeZi-downloader](https://github.com/huaotem-bot/GeZi-downloader), Copyright (C) its authors, AGPL-3.0, commit fc37d4b
- [LinkSwift](https://github.com/hmjz100/LinkSwift), Copyright (C) hmjz100 and contributors, AGPL-3.0, commit b93d749

How a netdisk download uses its connections (`strategy.py` and the parts of `app/core.py` it speaks of) follows GeZi-downloader,
same commit: the number of connections of each netdisk and the steps in which they begin (`DownloadPolicy`, `SlowStartGate`),
halving them when the site refuses and trying twice as many again later (the HTTP/1.1 route of `H2ChunkTransport`), replacing
connections far slower than the others (`PreemptRound`, `SpeedReconnectGovernor`), the smallest piece (`ChunkSplitter`) and
checking the content against the netdisk's hash (`DownloadSizing`).
