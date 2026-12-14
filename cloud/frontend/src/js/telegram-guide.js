// Illustrations only. Telegram owns the login tab, and the local MCP owns the credential prompts.
import { h, replace } from "./dom.js";
import { locale } from "./i18n.js";

const site = "https://my.telegram.org/apps";

export function telegramGuide() {
  const tr = (en, ru) => locale() === "ru" ? ru : en;
  return h("section.card.stack", {},
    h("h2.h3", {}, tr("Personal Telegram", "Личный Telegram")),
    h("p.dim", {}, tr("Set up the Telegram MCP in Kvist on your computer. Telegram opens in a new tab. Return here for the walkthrough.",
      "Настройте Telegram MCP в Kvist на компьютере. Сайт Telegram откроется в новой вкладке. Вернитесь сюда за подсказками.")),
    h("div.row", {},
      h("button.btn", { type: "button", onclick: () => {
        window.open(site, "_blank", "noopener,noreferrer");
        walkthrough(tr);
      } }, tr("Open Telegram ↗", "Открыть Telegram ↗")),
      h("button.btn.ghost", { type: "button", onclick: () => walkthrough(tr) }, tr("Guide only", "Только инструкция"))));
}

function walkthrough(tr) {
  const code = String(Math.floor(10000 + Math.random() * 90000));
  const steps = [
    [tr("Enter your phone number", "Введите номер телефона"),
      tr("On my.telegram.org, enter your number with its country code and click Next.",
        "На my.telegram.org введите свой номер с кодом страны и нажмите Next."),
      [["Your Phone Number", "+1 202 555 0147"]], "Next"],
    [tr("Confirm sign-in", "Подтвердите вход"),
      tr("Enter the code from Telegram only on my.telegram.org. Never paste it into a chat.",
        "Код из Telegram введите только на my.telegram.org. Не отправляйте его в чат."),
      [["Confirmation code", code]], "Sign In"],
    [tr("Open developer tools", "Откройте раздел для разработчиков"),
      tr("Choose API development tools. If the application form or your API ID is already visible, skip ahead.",
        "Нажмите API development tools. Если уже видите форму или свой API ID, переходите дальше."),
      [], "API development tools"],
    [tr("Create an application", "Создайте приложение"),
      tr("Choose your own title, short name and platform. Complete the required fields and click Create application. Skip if already created.",
        "Придумайте название и короткое имя, выберите платформу. Заполните обязательные поля и нажмите Create application. Если приложение уже есть, пропустите шаг."),
      [["App title", "My Desktop"], ["Short name", "mydesktop42"], ["Platform", "Desktop"]], "Create application"],
    [tr("Find both values", "Найдите оба значения"),
      tr("Keep this tab open. Copy App api_id first, then App api_hash when Kvist asks for it. Keep the hash private.",
        "Оставьте вкладку открытой. Сначала скопируйте App api_id, затем по запросу Kvist — App api_hash. Храните хеш в секрете."),
      [["App api_id", "12345678"], ["App api_hash", "••••••••••••••••"]], ""],
    [tr("Connect in local Kvist", "Подключите в локальном Kvist"),
      tr("Run /telegram on your computer. Paste api_id into API ID and api_hash into API hash. Choose 2 to confirm by QR in Telegram → Settings → Devices.",
        "В Kvist на компьютере введите /telegram. Вставьте api_id в API ID, а api_hash в API hash. Выберите 2 для входа по QR в Telegram → Настройки → Устройства."),
      [["›", "/telegram"], ["API ID", "12345678"], ["API hash", "••••••••••••••••"]], ""],
  ];
  const dialog = h("dialog.modal.tg-guide", { "aria-labelledby": "tg-title" });
  const page = h("div.tg-page", { "aria-live": "polite" });
  const meter = h("div.tg-meter", { "aria-hidden": "true" }, steps.map(() => h("span")));
  const counter = h("span.dim");
  let index = 0;
  let timer;
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  let playing = !motion.matches;
  const control = (onclick, text) => h("button.btn.ghost", { type: "button", onclick }, text);
  const pause = control(() => { playing = !playing; schedule(); });
  const previous = control(() => move(index - 1), tr("Back", "Назад"));
  const next = h("button.btn", { type: "button", onclick: () => {
    if (index === steps.length - 1) playing = !motion.matches;
    move((index + 1) % steps.length);
  } });
  const close = control(() => dialog.close(), "×");
  close.setAttribute("aria-label", tr("Close", "Закрыть"));
  dialog.append(h("div.spread", {}, h("strong", {}, "Telegram MCP"), counter, close), meter, page,
    h("div.tg-actions", {}, previous, pause, next),
    h("a.small", { href: site, target: "_blank", rel: "noopener noreferrer" }, "my.telegram.org/apps ↗"));
  function schedule() {
    clearTimeout(timer);
    dialog.classList.toggle("paused", document.hidden);
    dialog.classList.toggle("manual", !playing);
    pause.textContent = playing ? tr("Pause", "Пауза") : tr("Play", "Пуск");
    if (playing && index < steps.length - 1 && !document.hidden) timer = setTimeout(() => move(index + 1), 8000);
  }
  function move(i) {
    index = i;
    const [title, hint, fields, button] = steps[i];
    const last = i === steps.length - 1;
    counter.textContent = (i + 1) + " / " + steps.length;
    previous.disabled = i === 0;
    pause.hidden = last;
    next.textContent = last ? tr("Replay", "Сначала") : tr("Next", "Далее");
    for (const [n, mark] of [...meter.children].entries()) mark.classList.toggle("filled", n <= i);
    replace(page, h("h2.h3", { id: "tg-title", text: title }),
      h("div.tg-scene", { "aria-hidden": "true" },
        h("div.tg-caption", {}, last ? "Kvist" : "my.telegram.org", h("span", {}, tr("Example", "Пример"))),
        fields.map(([label, sample], n) => h("div.tg-pair", {},
          h("span", {}, label), h("b", { style: "--order:" + n + ";--chars:" + sample.length }, sample))),
        button ? h("div.tg-press", { style: "--order:" + fields.length }, button) : null),
      h("p.small", { text: hint }));
    schedule();
  }
  document.addEventListener("visibilitychange", schedule);
  dialog.onclose = () => {
    clearTimeout(timer);
    document.removeEventListener("visibilitychange", schedule);
    dialog.remove();
  };
  document.body.append(dialog);
  move(0);
  dialog.showModal();
}
