// Only the account owner can pick a destination. A model answer is always plain message text.
import { api } from "../api.js";
import { h, replace } from "../dom.js";
import { locale } from "../i18n.js";
import { gmailCard } from "../gmail.js";
import { telegramGuide } from "../telegram-guide.js";

export async function connectionsScreen(root) {
  const tr = (en, ru) => locale() === "ru" ? ru : en;
  const data = await api("/api/connections");
  const query = new URLSearchParams(location.search);
  const notice = h("p.hint", { role: "alert" });
  const button = (text, onclick) => h("button.btn.ghost", { type: "button", text, onclick });
  async function save(path, method, body) {
    try {
      await api("/api/connections/" + path, { method, body });
      location.reload();
    } catch (error) {
      notice.textContent = error.code === "mail_read" ? tr("This chat has read mail, so it cannot send automatically. Pick another chat.",
        "Этот чат читал почту, поэтому автоотправку в нём включить нельзя. Выберите другой чат.")
        : error.code === "telegram_code" ? tr("Invalid or expired code.", "Код неверный или устарел.")
        : tr("Check the connection and recipient.", "Проверьте подключение и получателя.");
      notice.scrollIntoView();
    }
  }
  const disconnect = (service) => button(tr("Disconnect", "Отключить"), () => save(service, "DELETE"));
  const code = h("input.input", { type: "password", autocomplete: "off", placeholder: tr("Private code", "Личный код") });
  const telegram = h("section.card.stack", {}, h("h2.h3", {}, "Telegram Business"),
    data.telegram ? [h("p.dim", {}, tr("Refresh after a new private message. Replies are available for 24 hours.",
      "Обновите страницу после нового личного сообщения. На ответ есть 24 часа.")), disconnect("telegram")] : [
      h("p.dim", {}, tr("In Telegram Business, connect the chatbot below and allow replies. Paste the code it sends you.",
        "В Telegram Business подключите чат-бота и разрешите ему отвечать. Вставьте сюда код из сообщения бота.")),
      h("a", { href: "https://t.me/" + encodeURIComponent(data.bot), target: "_blank", rel: "noopener noreferrer" },
        tr("Start @", "Запустите @") + data.bot), code,
      button(tr("Connect Telegram", "Подключить Telegram"), () => save("telegram", "POST", { code: code.value }))]);
  const routes = h("section.card.stack", { id: "delivery" }, h("h2.h3", {}, tr("Automatic sending", "Автоотправка")),
    h("p.banner", {}, tr("Every new final answer in this chat will go to the recipient without further confirmation. Use a dedicated chat.",
      "Каждый новый итоговый ответ в этом чате уйдёт получателю без подтверждения. Заведите отдельный чат для переписки.")));
  const chat = h("select.input", { "aria-label": tr("Kvist chat", "Чат Kvist") },
    data.tasks.map(task => h("option", { value: String(task.id), selected: task.public_id === query.get("chat") },
      (task.target ? "● " : "") + task.title + " · #" + task.id)));
  const editor = h("div.stack");
  function show() {
    const task = data.tasks.find(item => String(item.id) === chat.value);
    if (!task) return;
    const toggle = target => {
      const to = data.chats[target] ? (data.chats[target].name || "Telegram") + " · " + target : target;
      if (target && !confirm(tr("Send every new answer from ", "Отправлять каждый новый ответ из чата ") + "«" + task.title + "» → " + to + "?")) return;
      query.set("chat", task.public_id);
      history.replaceState(null, "", "/connections?" + query);
      save(task.id, "PUT", { target });
    };
    const address = h("input.input", { type: "email", placeholder: "name@example.com", required: true });
    const contacts = h("select.input", { "aria-label": "Telegram" },
      Object.entries(data.chats).map(([id, item]) => h("option", { value: id }, (item.name || "Telegram") + " · " + id)));
    const status = { sent: tr("Sent", "Отправлено"), failed: tr("Delivery failed", "Ошибка отправки"),
      sending: tr("Sending…", "Отправляем…") };
    replace(editor, task.target ? [
      h("strong", {}, "→ " + (data.chats[task.target]?.name || task.target)),
      h("p.dim", {}, status[task.status] || tr("Enabled", "Включено")),
      button(tr("Stop sending", "Остановить отправку"), () => toggle(""))] : [
      data.gmail ? [address, button(tr("Enable Gmail", "Включить Gmail"), () => address.reportValidity() && toggle(address.value))] : null,
      contacts.options.length ? [contacts, button(tr("Enable Telegram", "Включить Telegram"), () => toggle(contacts.value))] : null],
    h("a", { href: "/workspace/s/" + task.public_id }, tr("Open chat", "Открыть чат")));
  }
  chat.onchange = show;
  if (data.tasks.length) {
    routes.append(chat, editor);
    show();
  } else routes.append(h("a", { href: "/workspace/" }, tr("Create a chat", "Создайте чат")));
  replace(root, h("div.stack-lg", {},
    h("h1.h2", {}, "Telegram · Gmail"), notice,
    data.google || data.gmail ? gmailCard(data.gmail, data.gmail_read) : null, telegramGuide(), data.bot ? telegram : null,
    data.gmail || data.telegram ? routes : null,
    h("a", { class: query.has("mobile") ? null : "compact-only", href: query.has("mobile") ? "/m/" : "/settings" }, tr("Back", "Назад"))));
  if (["#gmail", "#delivery"].includes(location.hash)) root.querySelector(location.hash)?.scrollIntoView();
}
