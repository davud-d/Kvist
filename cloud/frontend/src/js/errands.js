// The settings' cards about Kvist working by itself: errands on a schedule, the person's chat with her in Telegram, and
// whether she may remember how they like to work.
import { api } from "./api.js";
import { h, modal, replace } from "./dom.js";
import { shortDate, workTime } from "./format.js";
import { locale, t } from "./i18n.js";
import { errorBox } from "./ui.js";
import { monthWords, repeatWords, stateWords } from "../../../mobile/js/errand-words.js";

const tr = (en, ru) => locale() === "ru" ? ru : en;

/** A button that says what went wrong in `problem` and works again. */
function action(text, problem, run, kind = "ghost") {
  return h(`button.btn.${kind}`, { type: "button", text, onclick: async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    replace(problem);
    try {
      await run();
    } catch (error) {
      replace(problem, errorBox(error));
      button.disabled = false;
    }
  } });
}

function errandRow(errand, reload) {
  const problem = h("div", { role: "alert" });
  const path = `/api/errands/${errand.id}`;
  const remove = () => modal((close) => h("div.stack", {},
    h("h2.h3", {}, tr("Delete the errand?", "Удалить поручение?")),
    h("p.dim", {}, tr("Kvist will no longer do it. The chat with its reports stays.", "Kvist больше не будет это делать. Чат с отчётами останется.")),
    h("div.row", {},
      action(tr("Delete", "Удалить"), problem, async () => {
        close();
        await api(path, { method: "DELETE" });
        await reload();
      }, "danger"),
      h("button.btn.ghost", { type: "button", autofocus: true, onclick: close }, tr("Keep", "Оставить")))));
  return h("div.errand", {},
    h("strong", {}, errand.title),
    h("p.dim", {}, [`${repeatWords(errand.repeat, locale())}.`, stateWords(errand, locale()),
      monthWords(errand, (seconds) => workTime(seconds, t, locale()), locale())].filter(Boolean).join(" ")),
    h("div.row", {},
      errand.session ? h("a.btn.ghost", { href: `/workspace/s/${errand.session}` }, tr("Reports", "Отчёты")) : null,
      errand.active ? null : action(tr("Do it now", "Сделать сейчас"), problem, async () => {
        await api(`${path}/run`, { method: "POST" });
        await reload();
      }),
      errand.paused || errand.next_run ? action(errand.paused ? tr("Resume", "Возобновить") : tr("Pause", "Пауза"), problem, async () => {
        await api(path, { method: "PATCH", body: { paused: !errand.paused } });
        await reload();
      }) : null,
      h("button.btn.ghost", { type: "button", onclick: remove }, tr("Delete", "Удалить"))),
    problem);
}

export function errandsCard(list) {
  const rows = h("div");
  const reload = async () => draw(await api("/api/errands"));
  const draw = (errands) => replace(rows, errands.map((errand) => errandRow(errand, reload)));
  draw(list);
  return h("section.card", { id: "errands" }, h("h2.h3", {}, tr("Errands", "Поручения")),
    h("p.dim", {}, tr("Write in any chat “every Monday at 9 put the bills to pay into a table”. Kvist does it by herself, even with your computer off.",
      "Напишите в любом чате «каждый понедельник в 9 собирай счета к оплате в таблицу». Kvist сделает это сама, даже если ваш компьютер выключен.")), rows);
}

export function telegramCard(state) {
  const box = h("div");
  const problem = h("div", { role: "alert" });
  const draw = ({ connected }) => replace(box, connected
    ? h("div.stack", {}, h("p", {}, tr("Connected.", "Подключено.")), h("p", {}, action(tr("Disconnect", "Отключить"), problem, async () => {
      await api("/api/telegram", { method: "DELETE" });
      draw({ connected: false });
    })))
    : h("p", {}, action(tr("Connect", "Подключить"), problem, async () => {
      const { url } = await api("/api/telegram/link", { method: "POST" });
      replace(box, h("p", {}, h("a.btn", { href: url, target: "_blank", rel: "noopener" }, tr("Open Telegram", "Открыть Telegram"))),
        h("p.dim", {}, tr("Press “Start” there.", "Там нажмите «Начать».")));
    }, "primary")));
  draw(state);
  return h("section.card", { id: "telegram" }, h("h2.h3", {}, "Telegram"),
    h("p.dim", {}, tr("Your own chat with Kvist: give her tasks there, and get the answers and the reports of errands.",
      "Личный чат с Kvist: пишите ей задачи, а она пришлёт ответы и отчёты по поручениям.")), box, problem);
}

/** Leaving for good: asked here once more, and undone by signing in again before the date. */
export function deleteAccount() {
  modal((close) => {
    const box = h("div.stack");
    const problem = h("div", { role: "alert" });
    replace(box, h("h2.h3", {}, tr("Delete the account?", "Удалить аккаунт?")),
      h("p", {}, tr("Chats, files, errands and your server will be erased, and the remaining hours are lost. Sign in again before the date we name, and the account stays.",
        "Чаты, файлы, поручения и ваш сервер будут стёрты, оставшиеся часы пропадут. Если войти снова до названной даты, аккаунт останется.")), problem,
      h("div.row", {},
        action(tr("Delete", "Удалить"), problem, async () => {
          const { erase_after: after } = await api("/api/me/delete", { method: "POST", body: { confirm: true } });
          const date = shortDate(after, locale());
          replace(box, h("p", {}, tr(`The account will be erased on ${date}.`, `Аккаунт будет стёрт ${date}.`)),
            h("div.row", {}, h("a.btn", { href: "/" }, tr("Close", "Закрыть"))));
        }, "danger"),
        h("button.btn.ghost", { type: "button", autofocus: true, onclick: close }, tr("Keep", "Оставить"))));
    return box;
  });
}

export function memoryCard(me) {
  const problem = h("div", { role: "alert" });
  const box = h("div.row", { role: "group", "aria-label": tr("Memory", "Память") });
  const draw = (memory) => replace(box, [["on", tr("Remember", "Запоминать")], ["off", tr("Do not remember", "Не запоминать")]].map(([value, text]) =>
    h("button.chip", { type: "button", "aria-pressed": String(memory === value), text, onclick: async () => {
      replace(problem);
      try {
        draw((await api("/api/me", { method: "PATCH", body: { memory: value } })).memory);
      } catch (error) {
        replace(problem, errorBox(error));
      }
    } })));
  draw(me.memory);
  return h("section.card", { id: "memory" }, h("h2.h3", {}, tr("Memory", "Память")),
    h("p.dim", {}, tr("Kvist notes how you like the work done and does not ask twice. For this your messages are read once more by the model you use; the notes stay on your server.",
      "Kvist записывает, как вам удобно, и не переспрашивает. Для этого ваши сообщения ещё раз читает модель, которой вы пользуетесь; записи хранятся на вашем сервере.")), box, problem);
}
