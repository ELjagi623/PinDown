// Lists the files a page links to. Put into the page only when the pop-up asks for it. Loads nothing.
(async () => {
  const KINDS = {
    pdf: "pdf", ppt: "slides", pptx: "slides", pps: "slides", ppsx: "slides", odp: "slides", key: "slides",
    doc: "text", docx: "text", odt: "text", rtf: "text", pages: "text", epub: "text", mobi: "text", azw3: "text", txt: "text", tex: "text", md: "text",
    xls: "tables", xlsx: "tables", xlsm: "tables", ods: "tables", csv: "tables", numbers: "tables",
    zip: "archives", rar: "archives", "7z": "archives", tar: "archives", gz: "archives", tgz: "archives", bz2: "archives", xz: "archives", zst: "archives", iso: "archives",
    exe: "apps", msi: "apps", msix: "apps", msixbundle: "apps", appx: "apps", dmg: "apps", pkg: "apps", apk: "apps", xapk: "apps", deb: "apps", rpm: "apps", appimage: "apps",
    jpg: "images", jpeg: "images", png: "images", gif: "images", webp: "images", avif: "images", tif: "images", tiff: "images", svg: "images", psd: "images", heic: "images",
    mp4: "video", m4v: "video", mkv: "video", webm: "video", mov: "video", avi: "video", wmv: "video", flv: "video", ogv: "video",
    mp3: "audio", m4a: "audio", flac: "audio", wav: "audio", ogg: "audio", opus: "audio", aac: "audio",
    ipynb: "other", gguf: "other", safetensors: "other", bin: "other", img: "other", jar: "other", whl: "other", parquet: "other", jsonl: "other", torrent: "other",
    ttf: "other", otf: "other", srt: "other", vtt: "other", ics: "other", bib: "other", sql: "other", stl: "other", step: "other", dwg: "other", blend: "other", mat: "other",
  };
  const ending = (s) => { const m = /\.([a-z0-9]{1,10})$/i.exec(s.trim()); return m && KINDS[m[1].toLowerCase()] ? m[1].toLowerCase() : ""; };
  const decode = (s) => { try { return decodeURIComponent(s); } catch { return s; } };
  const tidy = (s) => (s || "").replace(/[\u200b-\u200f\u202a-\u202e\ufeff]/g, "").replace(/\s+/g, " ").trim();
  const legal = (s) => tidy(s.replace(/[\\/:*?"<>|\u0000-\u001f\u007f]+/g, " ")).slice(0, 150);

  const visible = (e) => {
    if (e.checkVisibility && !e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false;
    // A link around a picture or a floated box can have no size of its own.
    return [e, ...e.querySelectorAll("*")].slice(0, 12).some((x) => { const r = x.getBoundingClientRect(); return r.width > 2 && r.height > 2; });
  };

  const sizeIn = (text) => {
    const m = /(\d+(?:[.,]\d+)?)\s?(kb|mb|gb|kib|mib|gib|k|m|g)\b/i.exec(text || "");
    return m ? Math.round(+m[1].replace(",", ".") * { k: 1e3, m: 1e6, g: 1e9 }[m[2][0].toLowerCase()]) : 0;
  };

  const DULL = /^((click )?here|download( (now|file|pdf|link|all))?|get|open|view|link|file|pdf|pptx?|docx?|slides?|zip|save|more|下载|点击下载|立即下载|查看|附件|打开|课件|链接)?$/i;
  const NUMBERS = /^([0-9a-f-]{12,}|\d+|download|file|get|index|document|attachment|untitled|view|export|pdf|content)$/i;

  /** What stands next to a link that only says "Download": the row of a table, the title of a box. */
  const beside = (a) => {
    for (let box = a.parentElement, i = 0; box && box !== document.body && i < 5; box = box.parentElement, i++) {
      if (box.querySelectorAll("a[href]").length > 6) break;
      const title = box.querySelector("h1, h2, h3, h4, h5, h6, [class*=title i], [class*=name i]");
      if (title && !DULL.test(tidy(title.textContent))) return tidy(title.textContent);
      if (/^(TR|LI|P|DD)$/.test(box.tagName)) {
        const copy = box.cloneNode(true);
        copy.querySelectorAll("a, button, script, style").forEach((x) => x.remove());
        copy.querySelectorAll("td, th, br").forEach((x) => x.append(" "));
        const s = tidy(copy.textContent).replace(/^[\s\-–—:|·•,()[\]]+|[\s\-–—:|·•,()[\]]+$/g, "");
        if (s.length > 2) return s.slice(0, 90);
      }
    }
    return "";
  };

  /** Links whose address does not end like a file. Returns {url, ext, follow} or null. */
  function special(u, a) {
    const host = u.hostname, path = u.pathname;
    let m;
    // Canvas: /courses/1/files/2, .../download, ?preview=2
    if ((m = /^(.*\/files\/\d+)(\/(download|preview))?$/.exec(path)) && (a.matches(".instructure_file_link, .instructure_scribd_file, [data-api-returntype=File], [download], .file_download_btn") || m[3] === "download" || /\/courses\/\d+\/files\//.test(path))) {
      const verifier = u.searchParams.get("verifier");
      return { url: `${u.origin}${m[1]}/download?download_frd=1${verifier ? "&verifier=" + encodeURIComponent(verifier) : ""}`, key: u.origin + m[1].replace(/^.*(?=\/files\/)/, "") };
    }
    if (/\/courses\/\d+\/modules\/items\/\d+$/.test(path)) return a.closest("li.attachment, .context_module_item.attachment") ? { url: u.href, follow: true } : null;
    // Moodle: a file of a course; its picture says which kind
    if (/\/mod\/resource\/view\.php$/.test(path)) {
      u.searchParams.set("redirect", "1");
      const icon = (a.closest("li, .activity-item") || a).querySelector("img[src*='/f/'], img[src*='f%2F']")?.src || "";
      const kind = /f(?:\/|%2F)(pdf|powerpoint|document|spreadsheet|archive)/.exec(icon)?.[1];
      return { url: u.href, ext: { pdf: "pdf", powerpoint: "pptx", document: "docx", spreadsheet: "xlsx", archive: "zip" }[kind] || "", guess: kind !== "pdf" };
    }
    if (host === "drive.google.com" && ((m = /^\/file\/(?:u\/\d+\/)?d\/([\w-]{20,})/.exec(path)) || (path === "/open" || path === "/uc") && (m = [0, u.searchParams.get("id")])[1])) {
      return { url: `https://drive.google.com/uc?export=download&id=${m[1]}` };
    }
    if (host === "docs.google.com" && (m = /^\/(document|presentation|spreadsheets)\/(?:u\/\d+\/)?d\/([\w-]{20,})/.exec(path))) {
      const ext = { document: "docx", presentation: "pptx", spreadsheets: "xlsx" }[m[1]], base = `https://docs.google.com/${m[1]}/d/${m[2]}/export`;
      return { url: m[1] === "presentation" ? base + "/pptx" : `${base}?format=${ext}`, ext };
    }
    if (/(^|\.)arxiv\.org$/.test(host) && /^\/pdf\/./.test(path) || host === "openreview.net" && path === "/pdf") return { url: u.href, ext: "pdf" };
    return null;
  }

  const items = new Map();
  function add(item) {
    const old = items.get(item.key);
    if (!old) return items.set(item.key, item);
    if (old.weak && !item.weak) items.set(item.key, { ...item, size: item.size || old.size });
    else old.size ||= item.size;
  }

  function link(a) {
    let u;
    try { u = new URL(a.href, location.href); } catch { return; }
    if (!/^https?:$/.test(u.protocol) || !visible(a)) return;
    u.hash = "";
    // These sites show a page about the file; the file itself is one step further.
    if (/(^|\.)dropbox\.com$/.test(u.hostname) && u.searchParams.has("dl")) u.searchParams.set("dl", "1");
    if (u.hostname === "github.com") u.pathname = u.pathname.replace(/^(\/[^/]+\/[^/]+)\/blob\//, "$1/raw/");
    u.pathname = u.pathname.replace(/\/-\/blob\//, "/-/raw/");
    if (/\/wiki\/[^/]*:/i.test(u.pathname) || /^(www\.)?(github|gitlab)\.com$/.test(u.hostname) && /\/(tree|commits?|blame)\//.test(u.pathname)) return;

    const text = tidy(a.innerText || a.textContent || a.title || a.getAttribute("aria-label")), last = tidy(decode(u.pathname.split("/").pop()));
    const given = tidy(a.getAttribute("download"));
    let ext = ending(last), name = last, url = u.href, key = url, follow = false, guess = false;
    if (!ext) {
      const s = special(new URL(u), a);
      const value = [...u.searchParams.values()].map((v) => tidy(decode(v).split(/[\\/]/).pop())).find(ending);
      const type = { "application/pdf": "pdf", "application/zip": "zip" }[a.type] || "";
      name = "";
      if (s) { ({ url, key = url, follow = false, guess = false } = s); ext = s.ext || ending(text) || ending(given); }
      else if (value && /download|attach|getfile|\/files?\b/i.test(u.pathname) && !/view/i.test(u.pathname)) { ext = ending(value); name = value; }
      else if (a.hasAttribute("download")) ext = ending(given) || ending(text) || type;
      else if (type || ending(text) && /download|attach|\/files?\//i.test(u.pathname + u.search)) ext = type || ending(text);
      else return;
    }
    // The name people see on the page is better than a number, but a real file name is better still.
    const bare = (s) => ending(s) ? s.slice(0, s.lastIndexOf(".")) : s;
    const words = tidy(text.split("\n")[0].replace(/[([][^()[\]]*\b(\d+([.,]\d+)?\s?[kmg]i?b|pdf|pptx?|docx?|xlsx?|zip)\b[^()[\]]*[)\]]\s*$/i, "").replace(/[\s,–-]+\d+([.,]\d+)?\s?[kmg]i?b\s*$/i, ""));
    let weak = false;
    if (ending(given)) name = given;
    else if (!name || NUMBERS.test(bare(name))) {
      const best = ending(text) && text.length < 150 ? text : !DULL.test(words) ? words : beside(a) || (name && bare(name)) || words || u.hostname;
      weak = DULL.test(words);
      name = ext && ending(best) !== ext ? `${best.replace(/[.\s]+$/, "")}.${ext}` : best;
    }
    const kind = KINDS[ext] || "other";
    if (kind === "images" && !name) return;
    name = legal(name) || u.hostname;
    add({ key, url, follow, weak, title: name, name: ending(name) && !guess ? name : "", ext, kind, size: sizeIn(text) || sizeIn(a.nextSibling?.nodeType === 3 ? a.nextSibling.textContent : "") });
  }

  for (const a of [...document.links].slice(0, 5000)) link(a);

  for (const e of document.querySelectorAll("embed[src], object[data], iframe[src]")) {
    let u;
    try { u = new URL(e.src || e.data, location.href); } catch { continue; }
    const last = tidy(decode(u.pathname.split("/").pop())), ext = ending(last);
    if (/^https?:$/.test(u.protocol) && ["pdf", "slides", "text", "tables"].includes(KINDS[ext]) && ext !== "txt" && visible(e)) {
      u.hash = "";
      add({ key: u.href, url: u.href, title: legal(last), name: legal(last), ext, kind: KINDS[ext], size: 0 });
    }
  }
  // The page is itself a file, for example a PDF in the browser's viewer.
  if (self === top && document.contentType !== "text/html" && ending(location.pathname) && !/^(video|audio)\//.test(document.contentType)) {
    const last = legal(decode(location.pathname.split("/").pop())), url = location.href.split("#")[0];
    add({ key: url, url, title: last, name: last, ext: ending(last), kind: KINDS[ending(last)], size: 0 });
  }

  // Pictures the page shows large. What the browser already measured costs nothing.
  const weight = (url) => { const e = performance.getEntriesByName(url)[0]; return e?.encodedBodySize || 0; };
  for (const i of document.images) {
    const url = (i.currentSrc || i.src).split("#")[0];
    if (!/^https?:/i.test(url) || i.naturalWidth * i.naturalHeight < 250000 || !visible(i)) continue;
    const outer = i.closest("a[href]");
    if (outer && KINDS[ending(outer.pathname || "")] === "images") continue;      // the link leads to the larger one
    const last = legal(decode(new URL(url).pathname.split("/").pop())), ext = ending(last);
    const base = NUMBERS.test(last.replace(/\.\w+$/, "")) ? tidy(i.alt) || last : last;
    const name = legal(ext && ending(base) !== ext ? `${base}.${ext}` : base) || "image";
    add({ key: url, url, title: name, name: ext ? name : "", ext, kind: "images", size: weight(url) });
  }

  for (const m of await globalThis.pindown?.found().catch(() => []) || []) {
    const audio = m.audio || [".mp3", ".m4a", ".flac", ".wav", ".ogg", ".opus"].includes(m.ext);
    const last = legal(decode(new URL(m.main).pathname.split("/").pop()));
    const title = m.title || (m.stream || !ending(last) ? "" : last.replace(/\.\w+$/, ""));
    add({ key: m.main, url: m.main, title: title && title + m.ext, name: title && title + m.ext, ext: m.ext.slice(1), kind: audio ? "audio" : "video", size: m.size, media: true, page: location.href });
  }
  return [...items.values()].map(({ weak, ...i }) => i);
})();
