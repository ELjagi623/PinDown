"""Lists of links as files: written and read in the form of Internet Download Manager (.ef2) and as plain text, one link in each line.
Passwords and cookies are never written, and not taken over either."""
import re

from . import core, links

LARGEST = 20_000_000


def write(tasks, path):
    """Returns how many links were written. Links that end in .ef2 keep the page they came from."""
    tasks = [t for t in tasks if t["link"]]
    ef2 = path.lower().endswith(".ef2")
    lines = []
    for t in tasks:
        link = links.hidden(t["link"])
        lines += ["<", link, *([f"referer: {t['page']}"] if t["page"] else []), ">"] if ef2 else [link]
    with open(path, "w", encoding="utf-8", newline="\r\n") as f:
        f.write("".join(line + "\n" for line in lines))
    return len(tasks)


def read(path):
    """[(link, page it came from), ...], each link once."""
    with open(path, "rb") as f:
        raw = f.read(LARGEST)
    text = raw.decode("utf-16", "replace") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else links.decode(raw.removeprefix(b"\xef\xbb\xbf"))
    found = {}
    if re.search(r"^<\s*$", text, re.M):
        for block in re.findall(r"^<[ \t]*\r?\n(.*?)^>", text, re.M | re.S):
            lines = [x.strip() for x in block.splitlines() if x.strip()]
            page = next((x.partition(":")[2].strip() for x in lines[1:] if x.lower().startswith(("referer:", "referrer:"))), "")
            if lines and core._LINE.fullmatch(lines[0]):
                found.setdefault(lines[0], page if re.match(r"https?://", page, re.I) else "")
    else:
        for line in text.splitlines():
            for link in core.links_in(line.strip()) if line.strip() and not line.lstrip().startswith("#") else ():
                found.setdefault(link, "")
    return list(found.items())
