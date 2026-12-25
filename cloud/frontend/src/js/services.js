// "Food and shopping" on the settings page: where Kvist may order for the person. The sign-in itself happens in the workspace, in a
// window beside the chat; here one sees what is connected, and takes it back.
import { api } from "./api.js";
import { h, modal, replace } from "./dom.js";
import { locale } from "./i18n.js";
import { errorBox } from "./ui.js";

const COUNTRIES = { ru: ["Russia", "Россия"], kz: ["Kazakhstan", "Казахстан"], by: ["Belarus", "Беларусь"], uz: ["Uzbekistan", "Узбекистан"],
  kg: ["Kyrgyzstan", "Кыргызстан"], am: ["Armenia", "Армения"] };
const tr = (en, ru) => locale() === "ru" ? ru : en;

const NAMES = { eda: () => tr("Yandex Eda", "Яндекс Еда"), wb: () => "Wildberries" };
const ABOUT = {
  eda: () => tr("Restaurants, groceries, pharmacies. The account is the one you use in Yandex Go.",
    "Рестораны, продукты, аптеки. Аккаунт тот же, что в Яндекс Go."),
  wb: () => tr("Kvist finds things and puts them into your cart. You open it in the app and pay.",
    "Kvist найдёт товар и положит в вашу корзину. Вы откроете её в приложении и оплатите."),
};

function serviceRow({ service, connected, country }, redraw) {
  const place = COUNTRIES[country]?.[locale() === "ru" ? 1 : 0];
  const problem = h("div", { role: "alert" });
  const forget = async (button, close) => {
    button.disabled = true;
    button.textContent = tr("Disconnecting…", "Отключаю…");
    try {
      redraw(await api(`/api/services/${service}`, { method: "DELETE" }));
      close();
    } catch (error) {
      close();
      replace(problem, errorBox(error));
    }
  };
  const ask = () => modal((close) => h("div.stack", {},
    h("h2.h3", {}, tr(`Disconnect ${NAMES[service]()}?`, `Отключить ${NAMES[service]()}?`)),
    h("p.dim", {}, tr("Kvist deletes the sign-in from your server. Orders already placed are not affected.",
      "Kvist удалит вход со своего сервера. На уже сделанные заказы это не повлияет.")),
    h("div.row", {},
      h("button.btn.danger", { type: "button", onclick: (event) => forget(event.currentTarget, close) }, tr("Disconnect", "Отключить")),
      h("button.btn.ghost", { type: "button", autofocus: true, onclick: close }, tr("Keep", "Оставить")))));
  return h("div.service", {},
    h("div.service-words", {}, h("strong", {}, NAMES[service]()),
      h("p.dim", {}, connected ? [tr("Connected", "Подключено"), place].filter(Boolean).join(", ") : ABOUT[service]())),
    connected ? h("button.btn.ghost", { type: "button", onclick: ask }, tr("Disconnect", "Отключить"))
      : h("a.btn", { href: `/workspace/?connect=${service}` }, tr("Connect", "Подключить")),
    problem);
}

export function servicesCard(list) {
  const rows = h("div.services");
  const draw = (services) => replace(rows, services.map((one) => serviceRow(one, draw)),
    // Ozon turns away any computer in a data centre, so there is nothing to connect; what works instead is said.
    h("div.service", {}, h("div.service-words", {}, h("strong", {}, "Ozon"),
      h("p.dim", {}, tr("Works without signing in: Ozon does not let servers in, so Kvist finds the thing and sends you links.",
        "Работает без входа: Ozon не пускает серверы, поэтому Kvist найдёт товар и пришлёт ссылки.")))));
  draw(list);
  return h("section.card", { id: "services" }, h("h2.h3", {}, tr("Food and shopping", "Еда и покупки")),
    h("p.dim", {}, tr("Write “order pilaf for two” or “find a kettle”. Kvist puts the order together, you check it and pay.",
      "Напишите «закажи плов на двоих» или «найди чайник». Kvist соберёт заказ, а проверите и оплатите вы.")), rows);
}
