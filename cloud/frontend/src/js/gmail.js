import { api } from "./api.js";
import { h, modal } from "./dom.js";
import { locale } from "./i18n.js";
import { errorBox } from "./ui.js";

export function gmailCard(address, canRead) {
  const tr = (en, ru) => locale() === "ru" ? ru : en;
  const declined = new URLSearchParams(location.search).get("gmail") === "declined";
  const title = h("div.row", {},
    h("img", { src: "/assets/gmail.svg", alt: "", width: 32, height: 25 }),
    h("h2.h3", {}, "Gmail"),
    h("span.small", {}, address ? tr("Connected", "Подключено") : tr("Not connected", "Не подключено")));
  const card = h("section.card.stack.gmail", { id: "gmail" }, title);
  if (address == null) {
    card.append(h("p.dim", {}, tr("Google OAuth is not configured on this server.",
      "На этом сервере пока не настроено подключение через Google.")));
    return card;
  }
  if (address) {
    card.append(h("p", {}, address),
      h("p.dim", {}, canRead
        ? tr("Kvist can search, read and send mail until you disconnect or revoke access. It cannot delete or change anything.",
          "Kvist может искать, читать и отправлять письма, пока вы не отключите Gmail или не отзовёте доступ. Удалять и менять письма она не может.")
        : tr("Kvist can send mail but not read it. To allow reading, disconnect and connect again.",
          "Kvist может отправлять письма, но не читать их. Чтобы разрешить чтение, отключите Gmail и подключите снова.")),
      h("div.row", {},
        h("a.btn", { href: location.pathname === "/connections" ? "#delivery" : "/connections#delivery" },
          tr("Set up sending", "Настроить отправку")),
        h("button.btn.ghost", { type: "button", onclick: async (event) => {
          const button = event.currentTarget;
          button.disabled = true;
          try {
            await api("/api/connections/gmail", { method: "DELETE" });
            location.reload();
          } catch (error) {
            button.disabled = false;
            card.append(errorBox(error));
          }
        } }, tr("Disconnect", "Отключить"))));
    return card;
  }
  if (declined) card.append(h("p.banner.warn", { role: "status" },
    tr("Gmail access was not granted. You can try again.", "Доступ к Gmail не предоставлен. Можно попробовать ещё раз.")));
  function connect() {
    modal(close => {
      const allow = h("input", { type: "checkbox", autofocus: true });
      const go = h("button.btn", { type: "button", disabled: true, onclick: () => {
        const back = location.pathname === "/settings" ? "/settings#gmail" : location.pathname + location.search + "#gmail";
        location.assign("/auth/google/login?gmail=1&next=" + encodeURIComponent(back));
      } }, tr("Continue with Google", "Продолжить в Google"));
      allow.onchange = () => { go.disabled = !allow.checked; };
      return h("div.stack", {},
        h("h2.h3", {}, tr("Connect Gmail", "Подключить Gmail")),
        h("label.gmail-consent", {}, allow, tr("Allow Kvist to search, read and send my email.",
          "Разрешаю Kvist искать, читать и отправлять мои письма.")),
        h("p.small.dim", {}, tr("Mail that Kvist reads for a task goes to the language model you use.",
          "Письма, которые Kvist читает для задачи, передаются выбранной вами языковой модели.")),
        h("p.small.dim", {}, tr("Choose an account and confirm in Google. Automatic sending is off until you choose a chat and recipient.",
          "Выберите аккаунт и подтвердите доступ в Google. Автоотправка останется выключенной, пока вы не выберете чат и получателя.")),
        h("div.row", {}, go, h("button.btn.ghost", { type: "button", onclick: close }, tr("Cancel", "Отмена"))));
    });
  }
  card.append(h("p.dim", {}, tr("Let Kvist find and read your mail, and send from your address.",
    "Kvist сможет находить и читать ваши письма и отправлять их с вашего адреса.")),
    h("button.btn", { type: "button", onclick: connect }, tr("Connect", "Подключить")));
  return card;
}
