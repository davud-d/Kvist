import { METHOD_ICONS, icon } from "./paymentmarks.js";

export const LABELS = {
  en: {
    country: "Payment country",
    KG: "Kyrgyzstan",
    RU: "Russia",
    OTHER: "Other",
    method: "Payment method",
    unavailable: "Unavailable",
    finik: ["Finik QR", "Kyrgyz banks"],
    2: ["SBP", "Platega · QR"],
    3: ["ERIP", "Belarus"],
    11: ["Cards", "MIR · Visa · MC"],
    12: ["International", "Foreign cards"],
    13: ["Crypto", "USDT · BTC · ETH"],
    14: ["SberPay", "Sberbank"],
  },
  ru: {
    country: "Страна оплаты",
    KG: "Кыргызстан",
    RU: "Россия",
    OTHER: "Другая",
    method: "Способ оплаты",
    unavailable: "Недоступно",
    finik: ["Finik QR", "Банки Кыргызстана"],
    2: ["СБП", "Platega · QR"],
    3: ["ЕРИП", "Беларусь"],
    11: ["Карты", "МИР · Visa · MC"],
    12: ["Международная", "Зарубежные карты"],
    13: ["Крипта", "USDT · BTC · ETH"],
    14: ["SberPay", "Сбербанк"],
  },
};

// Crypto is a Platega checkout in both regions, with the same server quote.
export function offers(config, plan, country) {
  const { charge, finik } = config;
  const methods = charge?.prices?.[plan] ? charge.methods : [];
  // Another country pays by a foreign card (method 12); the cards of Freedom Pay have their own button under the picker.
  const ids = country === "KG" ? ["finik", ...methods.filter(id => id === 13)]
    : country === "OTHER" ? methods.filter(id => id === 12) : methods;
  return ids.map(id => {
    const provider = id === "finik" ? finik : charge;
    return { id, price: provider?.prices?.[plan], currency: provider?.currency };
  });
}

function flag(country) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 60 40");
  svg.setAttribute("aria-hidden", "true");
  function path(d, fill, transform = "") {
    const shape = document.createElementNS(svg.namespaceURI, "path");
    shape.setAttribute("d", d);
    shape.setAttribute("fill", fill);
    if (transform) shape.setAttribute("transform", transform);
    svg.append(shape);
  }
  if (country === "RU") {
    path("M0 0H60V14H0Z", "#e2e6ed");
    path("M0 14H60V27H0Z", "#4169ac");
    path("M0 27H60V40H0Z", "#bc4651");
  } else {
    path("M0 0H60V40H0Z", "#ae303b");
    for (let i = 0; i < 40; i++) path("M29.3 10L30 1L30.7 10Z", "#ffcf62", `rotate(${9 * i} 30 20)`);
    path("M19 20a11 11 0 1 0 22 0a11 11 0 1 0 -22 0", "#ffcf62");
    for (const angle of [0, 90]) {
      path("M21 15Q30 18 39 15Q30 22 21 15M20 18Q30 22 40 18Q30 26 20 18M21 22Q30 26 39 22Q30 30 21 22",
        "#91202b", `rotate(${angle - 45} 30 20)`);
    }
  }
  return svg;
}

function plate(h, id) {
  const logos = METHOD_ICONS[id];
  const mark = { 3: "ЕРИП", 14: "СБ", finik: "Finik" };
  return h("span", { class: "pay-plate", "aria-hidden": "true" },
    ...(logos ? logos.map(icon) : [h("b", {}, mark[id] || "QR")]));
}

const CRYPTO = 13;
const priced = (config, plan, country) => offers(config, plan, country).filter(option => option.price);

/** The way to open on: the country's first ordinary way to pay; crypto only when it is the one there is. */
export const mainOffer = (options) => options.find(option => option.id !== CRYPTO) ?? options[0];

/**
 * The country to open on: the one the server guessed from the account's region when it has an ordinary way to pay, else the
 * first that has; a country with only crypto comes last.
 */
export function startCountry(config, plan) {
  const ordinary = (code) => priced(config, plan, code).some(option => option.id !== CRYPTO);
  const any = (code) => priced(config, plan, code).length > 0;
  const order = [config.suggested_country, "KG", "RU", "OTHER"].filter(Boolean);
  return order.find(ordinary) ?? order.find(any) ?? "KG";
}

/** The way and the price the picker opens on, for a price told before it is on screen; undefined when nothing is offered. */
export const openingOffer = (config, plan) => mainOffer(priced(config, plan, startCountry(config, plan)));

export function paymentPicker(h, config, plan, language, change) {
  const labels = LABELS[language] ?? LABELS.en;
  const countries = h("div", { class: "pay-countries", role: "group", "aria-label": labels.country });
  const tiles = h("div", { class: "pay-methods", role: "group", "aria-label": labels.method });
  function choose(offer) {
    for (const tile of tiles.children) tile.setAttribute("aria-pressed", String(tile.dataset.method === String(offer?.id)));
    change(offer);
  }
  function show(country) {
    for (const button of countries.children) button.setAttribute("aria-pressed", String(button.dataset.country === country));
    // A way the server does not offer here is not shown at all.
    const options = priced(config, plan, country);
    tiles.replaceChildren(...options.map(option => {
      const { id } = option;
      return h("button", { class: "pay-tile", type: "button", "data-method": id, onclick: () => choose(option) },
        plate(h, id), h("span", {}, labels[id][0]), h("small", {}, labels[id][1]));
    }));
    choose(mainOffer(options));
  }
  const codes = ["KG", "RU", "OTHER"];
  for (const code of codes) {
    countries.append(h("button", { type: "button", "data-country": code, title: labels[code], "aria-label": labels[code],
      disabled: !priced(config, plan, code).length, onclick: () => show(code) }, code === "OTHER" ? labels.OTHER : [flag(code), labels[code]]));
  }
  show(startCountry(config, plan));
  return h("div", { class: "pay-picker" }, h("div", { class: "pay-toolbar" }, labels.method, countries), tiles);
}
