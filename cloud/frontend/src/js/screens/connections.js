// Only the account owner can pick a destination. A model answer is always plain message text.
import { api } from "../api.js";
import { h, replace } from "../dom.js";
import { locale } from "../i18n.js";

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
      notice.textContent = error.code === "telegram_code" ? tr("Invalid or expired code.", "Код неверный или устарел.")
        : tr("Check the connection and recipient.", "Проверь подключение и получателя.");
      notice.scrollIntoView();
    }
  }
  const disconnect = (service) => button(tr("Disconnect", "Отключить"), () => save(service, "DELETE"));
  const code = h("input.input", { type: "password", autocomplete: "off", placeholder: tr("Private code", "Личный код") });
  const back = location.pathname + location.search;
  const gmail = h("section.card.stack", {}, h("h2.h3", {}, "Gmail"),
    data.gmail ? [h("p", {}, data.gmail), disconnect("gmail")] : [
      h("p.dim", {}, tr("Send only. Kvist cannot read your inbox.", "Только отправка. У Kvist нет доступа к входящим.")),
      h("a.btn.ghost", { href: "/auth/google/login?gmail=1&next=" + encodeURIComponent(back) },
        tr("Connect Gmail", "Подключить Gmail"))]);
  const telegram = h("section.card.stack", {}, h("h2.h3", {}, "Telegram Business"),
    data.telegram ? [h("p.dim", {}, tr("Refresh after a new private message. Replies are available for 24 hours.",
      "Обнови страницу после нового личного сообщения. На ответ есть 24 часа.")), disconnect("telegram")] : [
      h("p.dim", {}, tr("In Telegram Business, connect the chatbot below and allow replies. Paste the code it sends you.",
        "В Telegram Business подключи чат-бота и разреши ему отвечать. Вставь сюда код из сообщения бота.")),
      h("a", { href: "https://t.me/" + encodeURIComponent(data.bot), target: "_blank", rel: "noopener noreferrer" },
        tr("Start @", "Запусти @") + data.bot), code,
      button(tr("Connect Telegram", "Подключить Telegram"), () => save("telegram", "POST", { code: code.value }))]);
  const routes = h("section.card.stack", {}, h("h2.h3", {}, tr("Automatic sending", "Автоотправка")),
    h("p.banner", {}, tr("Every new final answer in this chat will go to the recipient without further confirmation. Use a dedicated chat.",
      "Каждый новый итоговый ответ в этом чате уйдёт получателю без подтверждения. Заведи отдельный чат для переписки.")));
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
  } else routes.append(h("a", { href: "/workspace/" }, tr("Create a chat", "Создай чат")));
  replace(root, h("div.stack-lg", {},
    h("h1.h2", {}, "Telegram · Gmail"), notice,
    data.google ? gmail : null, data.bot ? telegram : null,
    !data.google && !data.bot ? h("p.dim", {}, tr("Connections are disabled on this server.", "На сервере подключения отключены.")) : null,
    data.gmail || data.telegram ? routes : null,
    h("a", { href: query.has("mobile") ? "/m/" : "/settings" }, tr("Back", "Назад"))));
}
