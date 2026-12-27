/* Where a model goes: the usual folder, or the place where another program looks for it. */
const spot = { wanted: "", asked: 0, ready: Promise.resolve() };
const chosenPlace = () => $("#place-line").hidden ? "" : $("#place").value;
function wantPlace(id) { spot.wanted = id || ""; hidePlaces(); }
function hidePlaces() { spot.asked++; $("#place-line").hidden = true; drawPlace(); }
/* The program knows which places fit the chosen files. */
function offerPlaces() {
  const mine = check, n = ++spot.asked, picks = mine.files.length > 1 ? boxes().filter((b) => b.checked).map((b) => +b.value) : null;
  spot.ready = api.places(mine.link, picks).then((all) => {
    if (n !== spot.asked || check !== mine || relink) return;
    const id = all.some((p) => p.id === spot.wanted) ? spot.wanted : "", names = [["", "folder"], ...all.map((p) => [p.id, p.id])];
    $("#place").replaceChildren(...names.map(([value, key]) => new Option(t("place_" + key), value, false, value === id)));
    $("#place-line").hidden = !all.length;
    spot.all = all;
    drawPlace();
  });
}
function drawPlace() {
  const p = chosenPlace() && spot.all.find((o) => o.id === chosenPlace());
  $("#new-change").hidden = !!p;
  if (check.state !== "ok" || check.all) return;
  $("#name-line").hidden = !!p || check.files.length > 1;             // these programs know a file by its name
  if (p) put($("#new-folder"), p.folder); else if ($("#new-folder").dataset.place) showFolder();
  $("#new-folder").dataset.place = p ? p.id : "";
}
async function showFolder() {
  const mine = check, usual = folder || await api.folder_for($("#category").value, check.link);
  if (check === mine && !chosenPlace()) put($("#new-folder"), usual);
}
/* The choice is remembered when it is used, not while somebody looks around. */
async function takePlace() {
  await spot.ready;
  const id = chosenPlace();
  if (!$("#place-line").hidden && id !== settings.model_place) { settings.model_place = id; api.set("model_place", id); }
  return id;
}
$("#place").onchange = () => { spot.wanted = $("#place").value; drawPlace(); };
const atPlace = (x) => x.place ? t("place_" + x.place.kind) : "";
const fixedPlace = (x) => x.place && (x.place.kind === "hf" || x.status !== "finished");
