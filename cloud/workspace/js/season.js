// The New Year days: a greeting before the start screen's question, a holiday line among the first tasks, and snow behind them
// (css/season.css). It comes and goes by the person's own calendar; nothing has to be switched off by hand.
//
// The same file is cloud/mobile/js/season.js and cloud/workspace/js/season.js (a test keeps them equal).

const DECEMBER = 11;
const JANUARY = 0;

/** From December 20 through January 8. The landing page asks the server the same (web.py, is_new_year). */
export function isNewYear(now = new Date()) {
  const [month, day] = [now.getMonth(), now.getDate()];
  return (month === DECEMBER && day >= 20) || (month === JANUARY && day <= 8);
}

/** The start screen's question with the greeting before it, or as it is on any other day. */
export function greeted(question, language, now = new Date()) {
  if (!isNewYear(now)) return question;
  const before = now.getMonth() === DECEMBER;
  const words = language === "ru" ? (before ? "С наступающим!" : "С Новым годом!") : before ? "Happy holidays!" : "Happy New Year!";
  return `${words} ${question}`;
}

const HOLIDAY_LINES = {
  accounting: { ru: "Сделай в Excel смету новогоднего праздника на [15] человек: еда, подарки, зал, кто отвечает, внизу итог", en: "Make an Excel budget for a New Year party for [15] people: food, presents, venue, who is responsible, total at the bottom" },
  clinic: { ru: "Напиши пациентам поздравление с Новым годом и часы работы клиники в праздники: [дни и часы]", en: "Write our patients a New Year greeting with the clinic's holiday hours: [days and hours]" },
  shop: { ru: "Сделай в Word объявление на дверь: поздравление с Новым годом и часы работы магазина в праздники: [дни и часы]", en: "Make a door notice in Word: a New Year greeting and the shop's holiday hours: [days and hours]" },
  study: { ru: "Сделай презентацию на [8] слайдов: как встречают Новый год в [разных странах]", en: "Make an [8]-slide presentation: how New Year is celebrated in [different countries]" },
  business: { ru: "Напиши 5 коротких поздравлений с Новым годом для клиентов, без пафоса. Мы занимаемся: [чем]", en: "Write 5 short, plain New Year greetings for our clients. We do: [what you do]" },
  home: { ru: "Составь новогодний стол на [6] человек: меню, список продуктов и что приготовить заранее, в Word", en: "Plan a New Year dinner for [6] people: menu, shopping list and what to cook ahead, in Word" },
};

/** The occupation's holiday line, or null on any other day. */
export const holidayLine = (role, now = new Date()) => (isNewYear(now) ? HOLIDAY_LINES[role] ?? null : null);

/** Every holiday line there is: a page must know its own words from the person's on any day. */
export const holidayLines = Object.values(HOLIDAY_LINES);

/** Snow behind what `parent` holds, on these days only, once. */
export function letItSnow(parent, now = new Date()) {
  if (!isNewYear(now) || parent.querySelector(":scope > .snow")) return;
  const snow = document.createElement("div");
  snow.className = "snow";
  snow.setAttribute("aria-hidden", "true");
  snow.append(document.createElement("i"), document.createElement("i"));
  parent.prepend(snow);
}
