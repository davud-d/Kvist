// The order page: draws the state Kvist gives it and sends back what the person does. Every change answers with the round
// it was made in, so a click on an old total never counts.
import { CURRENCY, TEXTS } from "./texts.js";

const POLL_MS = 1000;
const SECONDS_TO_CLOSE = 5;
// "Confirm" stands where "Pay" was: the second click of a double one must not pay.
const GUARD_MS = 700;
const LOST_AFTER = 3;
const WORKING = ["signin", "paying", "ordered"];

// In Kvist Cloud the page stands beside the chat, comes from the cloud itself and gets its data from this address there.
const asked = new URLSearchParams(location.search).get("at") ?? "";
const AT = /^\/api\/tasks\/\d+\/pages\/[a-z0-9_-]+\/$/.test(asked) ? asked : "";
const HEADERS = { "Content-Type": "application/json", "X-Kvist-Client": "1" };

const at = (id) => document.getElementById(id);
let state = null, chosen = "", drawn = "", failures = 0;
let asking = false, askedAt = 0, moving = false, refused = "", refusedAt = "", closing = 0, left = SECONDS_TO_CLOSE, typed = 0;

const language = () => (TEXTS[chosen] ? chosen : TEXTS[state?.language] ? state.language : "ru");
const words = () => TEXTS[language()];

function element(tag, className, text) {
  const made = document.createElement(tag);
  if (className) made.className = className;
  if (text) made.textContent = text;
  if (tag === "button") made.type = "button";
  return made;
}
function money(value) {
  const number = new Intl.NumberFormat(words().locale, { maximumFractionDigits: 2 }).format(Number(value));
  return `${number} ${CURRENCY[state.currency]?.[language()] ?? state.currency}`;
}
function row(name, value, className = "sum") {
  const made = element("div", "row");
  made.append(element("span", "quiet", name), element("span", className, value));
  return made;
}

async function send(name, body = {}) {
  const reply = await fetch(AT + name, { method: "POST", headers: HEADERS, body: JSON.stringify({ round: state.round, ...body }) });
  if (!reply.ok) throw new Error(String(reply.status));
  return reply.json();
}
// A change of the order: the whole page waits for Yandex's new total.
async function change(where, name, body) {
  if (moving) return;
  moving = true;
  asking = false;
  refused = "";
  draw();
  try {
    refused = (await send(name, body)).refused;
  } catch {
    refused = "failed";
  }
  refusedAt = where;
  moving = false;
  if (where === "place" && !refused) openPlaces(false);
  await refresh();
}

function drawPlace() {
  const text = words();
  at("restaurant").textContent = state.restaurant;
  at("wrong").textContent = text.wrong;
  at("arrival").textContent = text.minutes(state.minutes);
  at("arrival").hidden = !state.minutes;
  at("move").textContent = state.address;
  at("map").textContent = text.map;
  at("map").href = state.map;
  at("search").placeholder = text.search;
  at("search").setAttribute("aria-label", text.search);
  at("saved").replaceChildren(...state.saved.map((name, index) => placeButton(name, "saved", index)).filter((_, index) => state.saved[index] !== state.address));
  const problem = refusedAt === "place" ? text.refused[refused] : "";
  at("refused").textContent = problem ?? "";
  at("refused").hidden = !problem;
}
function placeButton(name, source, index) {
  const button = element("button", "place", name);
  button.addEventListener("click", () => change("place", "address", { source, index }));
  return button;
}
function openPlaces(open) {
  at("places").hidden = !open;
  at("move").setAttribute("aria-expanded", String(open));
  if (open) return;
  at("search").value = "";
  at("found").replaceChildren();
}
async function findPlaces() {
  const written = at("search").value.trim(), mine = ++typed;
  const found = written.length < 3 ? [] : (await send("suggest", { words: written })).found;
  // A slower answer to an earlier text must not replace this one.
  if (mine !== typed) return;
  refused = written.length >= 3 && !found.length ? "nothing" : "";
  refusedAt = "place";
  at("found").replaceChildren(...found.map((name, index) => placeButton(name, "found", index)));
  draw();
}

function dishRow(line) {
  const item = element("li", "dish"), photo = element(line.picture ? "img" : "span", line.picture ? "" : "blank"), about = element("div", "about"), price = element("div");
  if (line.picture) { photo.src = line.picture; photo.alt = ""; }
  about.append(element("div", "", line.name));
  const under = line.options.length ? line.options.join(", ") : line.contents;
  if (under) about.append(element("div", "contents quiet", under));
  price.append(element("b", "sum", money(line.price)));
  if (line.weight) price.append(element("span", "quiet", ` · ${line.weight}`));
  about.append(price);
  const count = element("div", "count"), stepper = element("div", "stepper");
  stepper.append(step(line, -1, "−"), element("span", "", String(line.quantity)), step(line, 1, "+"));
  count.append(stepper);
  item.append(photo, about, count);
  return item;
}
function step(line, difference, sign) {
  const button = element("button", "", sign);
  button.setAttribute("aria-label", `${difference > 0 ? words().add : words().take}: ${line.name}`);
  button.disabled = moving || (difference < 0 && state.lines.length === 1 && line.quantity === 1);
  button.addEventListener("click", () => change("order", "quantity", { line: line.id, quantity: line.quantity + difference }));
  return button;
}
function offerRow(offer) {
  const label = element("label", "extra"), box = element("input"), name = element("span", "", `${offer.name} `);
  box.type = "checkbox";
  box.checked = offer.on;
  box.disabled = moving;
  box.addEventListener("change", () => change("order", "offer", { offer: offer.id }));
  name.append(element("span", "quiet", `${offer.to ? `${words().to(offer.to)} ` : ""}+ ${money(offer.price)}`));
  label.append(name, box);
  return label;
}
function drawBill() {
  const text = words(), over = Number(state.total) - Number(state.budget);
  at("bill-title").textContent = text.bill;
  at("fees").replaceChildren(row(text.dishes, money(state.dishes)),
    // What takes off the sum is a discount, whatever else Yandex had no name for.
    ...state.fees.map(([name, amount]) => (Number(amount) < 0 ? row(text.fee.discount, money(amount), "sum free")
      : Number(amount) ? row(text.fee[name], money(amount)) : row(text.fee[name], text.free, "sum free"))),
    ...(state.budget && over > 0 ? [row(text.over, money(over))] : []));
  at("where").textContent = text.where;
  at("where").hidden = state.phase !== "confirm";
}

function drawTill() {
  const text = words(), working = WORKING.includes(state.phase);
  at("till").dataset.state = working ? (state.phase === "ordered" ? "paid" : "paying") : asking ? "asking" : "ready";
  at("ask").hidden = working;
  at("outcome").hidden = !working;
  at("page").classList.toggle("locked", working);
  at("page").classList.toggle("moving", moving);
  if (working) {
    const [title, note] = (AT && text.beside[state.phase]) || text[state.phase];
    at("said").textContent = title;
    at("after").textContent = state.phase !== "ordered" ? note : AT ? note(state.minutes) : `${note(state.minutes)}\n${text.closes(left)}`;
    return;
  }
  at("go").replaceChildren(...(asking ? [element("span", "", text.confirm)] : [element("span", "", text.pay), element("b", "sum", money(state.total))]));
  at("go").disabled = moving;
  at("no").textContent = text.cancel;
  at("no").tabIndex = asking ? 0 : -1;
  at("no").setAttribute("aria-hidden", String(!asking));
  const problem = refusedAt === "place" ? "" : text.refused[refused] ?? "";
  at("hint").textContent = problem || (asking ? text.sure(money(state.total)) : "");
  at("hint").className = problem ? "hint alarm" : "hint quiet";
  at("hint").hidden = !at("hint").textContent;
}

function draw() {
  if (!state) return;
  const now = JSON.stringify([state, language(), asking, moving, refused, refusedAt, left]);
  if (now === drawn) return;
  drawn = now;
  const text = words(), last = (AT && state.phase !== "ordered" && text.beside[state.phase]) || text.over_[state.phase];
  const shows = Boolean(state.lines?.length) && (state.phase === "confirm" || WORKING.includes(state.phase)) && !(state.phase === "ordered" && left <= 0 && !AT);
  document.documentElement.lang = language();
  at("language").value = language();
  at("page").hidden = !shows;
  at("over").hidden = shows || !last;
  document.title = shows ? (WORKING.includes(state.phase) ? text[state.phase][0] : state.restaurant) : last?.[0] ?? "Kvist";
  if (last) [at("over-title").textContent, at("over-text").textContent] = last;
  if (!shows) return;
  drawPlace();
  at("dishes").replaceChildren(...state.lines.map(dishRow));
  at("more").hidden = !state.offers.length;
  at("more-title").textContent = text.more;
  at("offers").replaceChildren(...state.offers.map(offerRow));
  drawBill();
  drawTill();
  at("signed").textContent = text.signed;
}

// Kvist closes the tab in a browser it can talk to. Another browser lets a page close only what a program opened.
function closeSoon(seconds) {
  if (closing) return;
  left = seconds;
  closing = setInterval(() => {
    left -= 1;
    draw();
    if (left > 0) return;
    clearInterval(closing);
    send("close").catch(() => {});
    if (AT) parent.postMessage({ kvistOrder: "over" }, location.origin);
    else window.close();
  }, 1000);
}
async function refresh() {
  try {
    const reply = await fetch(`${AT}state`, { headers: HEADERS });
    if (!reply.ok) throw new Error(String(reply.status));
    const next = await reply.json();
    failures = 0;
    if (next.phase === "confirm" && state && next.round !== state.round && !moving) asking = false;
    if (next.phase === "confirm" && closing) { clearInterval(closing); closing = 0; left = SECONDS_TO_CLOSE; }
    state = next;
    // Beside the chat there is nothing to read after "Something is wrong": Kvist asks right there.
    if (state.phase === "ordered" || state.phase === "wrong") closeSoon(AT && state.phase === "wrong" ? 1 : SECONDS_TO_CLOSE);
  } catch {
    failures += 1;
    if (state && failures >= LOST_AFTER && !["ordered", "wrong"].includes(state.phase)) state = { ...state, phase: "lost" };
  }
  draw();
}

for (const [code, text] of Object.entries(TEXTS)) at("language").append(new Option(text.name, code));
at("language").addEventListener("change", (event) => { chosen = event.target.value; draw(); });
at("move").addEventListener("click", () => openPlaces(at("places").hidden));
let pause;
at("search").addEventListener("input", () => { clearTimeout(pause); pause = setTimeout(() => findPlaces().catch(() => {}), 350); });
at("no").addEventListener("click", () => { asking = false; draw(); at("go").focus(); });
at("wrong").addEventListener("click", () => change("order", "wrong"));
at("go").addEventListener("click", () => {
  if (asking) {
    if (performance.now() - askedAt > GUARD_MS) change("order", "pay");
    return;
  }
  asking = true;
  askedAt = performance.now();
  refused = "";
  draw();
});
// Kvist opens a new tab next time only when this one is gone.
addEventListener("pagehide", () => {
  if (AT) fetch(`${AT}gone`, { method: "POST", headers: HEADERS, body: "{}", keepalive: true }).catch(() => {});
  else navigator.sendBeacon("gone");
});
document.documentElement.classList.toggle("beside", Boolean(AT));
refresh();
setInterval(() => { if (!moving) refresh(); }, POLL_MS);
