"use strict";
/* Other programs that download through all devices, see source.py: the line above the list, and the sheet with the commands. */
const PIP = [["pypi.org/simple", "PyPI"], ["pypi.tuna.tsinghua.edu.cn/simple", "source_tsinghua"], ["mirrors.ustc.edu.cn/pypi/simple", "source_ustc"],
  ["mirrors.aliyun.com/pypi/simple", "source_aliyun"], ["download.pytorch.org/whl/cu130", "PyTorch (CUDA 13.0)"], ["download.pytorch.org/whl/cu126", "PyTorch (CUDA 12.6)"]];
const HUB = { HF_HUB_DISABLE_XET: "1" };                // or its library would fetch large files past PinDown, in a way of its own
const SHELLS = {                                        // {variable: value} as one line
  PowerShell: (all) => all.map(([k, v]) => `$env:${k} = "${v}"`).join("; "),
  CMD: (all) => all.map(([k, v]) => `set "${k}=${v}"`).join(" & "),
  Terminal: (all) => "export " + all.map(([k, v]) => `${k}=${v}`).join(" "),
  Python: (all) => `import os; os.environ.update(${all.map(([k, v]) => `${k}="${v}"`).join(", ")})`,
};
const PROGRAMS = {                                      // where it can download from, its command, and what has to be said about it
  pip: { from: PIP, command: (at) => `pip install --index-url ${at}`, notes: ["source_packages"] },
  uv: { from: PIP, command: (at) => `uv pip install --default-index ${at}`, notes: ["source_packages", "source_lock"] },
  npm: { from: [["registry.npmjs.org/", "npm"], ["registry.npmmirror.com/", "npmmirror"]], notes: ["source_project"],
    command: (at, from) => `npm install --registry=${at}` + (from.includes("npmjs") ? "" : ` --replace-registry-host=${from.replace("/", "")}`) },
  "Hugging Face": { from: [["huggingface.co", "huggingface.co"], ["hf-mirror.com", "hf-mirror.com"]], shells: true,
    command: (at, from, shell) => SHELLS[shell](Object.entries({ HF_ENDPOINT: at, ...HUB })), notes: [] },
};
const sourceChoice = { program: "pip", port: 0 };
function drawSource(s) {
  $("#source-line").hidden = !s;
  $("#source-now").hidden = !s?.active;
  if (!s) return;
  if (sourceChoice.port !== s.port) { sourceChoice.port = s.port; drawCommand(); }
  if (!s.active) return;
  const box = $("#source-now > div");
  $(".bar", box).hidden = !s.size;
  $(".bar i", box).style.transform = `translateX(${(s.size ? s.done / s.size - 1 : 0) * 100}%)`;
  put($(".title", box), s.count > 1 ? t("files", { n: s.count }) : s.title);
  put($(".percent", box), s.size ? Math.floor(s.done / s.size * 100) + "%" : "");
  put($(".meta", box), [s.program, s.size ? t("of", { a: size(s.done), b: size(s.size) }) : "", rate(s.speed), s.left ? t("left", { t: time(s.left) }) : ""].filter(Boolean).join("  ·  "));
}
/* The sheet for the chosen program. */
function drawPrograms() {
  const p = PROGRAMS[sourceChoice.program], own = system === "windows" ? ["PowerShell", "CMD", "Python"] : ["Terminal", "Python"];
  $("#source-program").replaceChildren(...Object.keys(PROGRAMS).map((name) => {
    const label = document.createElement("label");
    label.innerHTML = `<input type="radio" name="source-program"><span lang="en"></span>`;
    $("span", label).textContent = name;
    $("input", label).checked = name === sourceChoice.program;
    $("input", label).onchange = () => { sourceChoice.program = name; drawPrograms(); };
    return label;
  }));
  const fill = (list, all) => { const was = list.value; list.replaceChildren(...all.map(([v, words]) => new Option(t(words), v))); if (all.some(([v]) => v === was)) list.value = was; };
  fill($("#source-from"), p.from);
  fill($("#source-shell"), own.map((n) => [n, n]));
  $("#source-shell").closest(".line").hidden = !p.shells;
  drawCommand();
}
function drawCommand() {
  const p = PROGRAMS[sourceChoice.program], from = $("#source-from").value, shell = $("#source-shell").value, ready = settings.source === "on" && sourceChoice.port;
  $("#source-on").checked = settings.source === "on";
  $("#source-rest").hidden = !ready;
  if (!ready || !from) return;
  sourceChoice.command = p.command(`http://127.0.0.1:${sourceChoice.port}/${from}`, from, shell);
  // Broken between its words only, as long as they fit.
  $("#source-command code").replaceChildren(...sourceChoice.command.split(" ").flatMap((word) => [Object.assign(document.createElement("span"), { textContent: word }), " "]));
  const notes = [...(p.shells ? [shell === "Python" ? "source_python" : "source_terminal"] : p.notes), from.includes("pytorch") ? "source_cuda" : "", from === "hf-mirror.com" ? "source_token" : "", "source_while"];
  $("#source-notes").replaceChildren(...notes.filter(Boolean).map((key) => Object.assign(document.createElement("li"), { textContent: t(key) })));
}
$("#edit-source").onclick = () => { drawPrograms(); $("#source").showModal(); };
$("#source-on").onchange = async (e) => { await store("source", e.target.checked ? "on" : "off"); drawCommand(); };
$("#source-from").onchange = $("#source-shell").onchange = drawCommand;
$("#source-copy").onclick = () => {
  const box = document.createElement("textarea");       // inside the sheet: what lies outside cannot be selected now
  box.value = sourceChoice.command;
  $("#source").append(box);
  box.select();
  document.execCommand("copy");
  box.remove();
  toast(t("guide_copied"));
};
