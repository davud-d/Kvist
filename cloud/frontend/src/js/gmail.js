import { api } from "./api.js";
import { h, modal } from "./dom.js";
import { locale } from "./i18n.js";
import { errorBox } from "./ui.js";

export function gmailCard(address) {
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
      h("p.dim", {}, tr("Kvist can send mail until you disconnect or revoke access. It cannot read your inbox.",
        "Kvist может отправлять письма, пока вы не отключите Gmail или не отзовёте доступ. Входящие остаются закрытыми.")),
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
        h("label.gmail-consent", {}, allow, tr("Allow Kvist to send email on my behalf.",
          "Разрешаю Kvist отправлять письма от моего имени.")),
        h("p.small.dim", {}, tr("Choose an account and confirm in Google. Automatic sending is off until you choose a chat and recipient.",
          "Выберите аккаунт и подтвердите доступ в Google. Автоотправка останется выключенной, пока вы не выберете чат и получателя.")),
        h("div.row", {}, go, h("button.btn.ghost", { type: "button", onclick: close }, tr("Cancel", "Отмена"))));
    });
  }
  card.append(h("p.dim", {}, tr("Send emails from your address. Kvist won’t have access to your inbox.",
    "Отправляйте письма со своего адреса. Kvist не получит доступ к входящим.")),
    h("button.btn", { type: "button", onclick: connect }, tr("Connect", "Подключить")));
  return card;
}
