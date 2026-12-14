// Dashboard: hours and their feed, the machine, recent tasks, the key (last four characters).
import { chargeLabel, syncPayments } from "../billing.js";
import { resetMachineDialog } from "../machinereset.js";
import { choosePayment } from "../paydialog.js";
import { api } from "../api.js";
import { h, modal, replace, skeleton } from "../dom.js";
import { exportButton } from "../exporter.js";
import { dateTime, hoursMinutes, percentLeft, runoutForecast, shortDate } from "../format.js";
import { locale, t } from "../i18n.js";
import { emptyBox, errorBox, liveRegion, machinePill, manualAccessBox, taskPill } from "../ui.js";
import { workspaceLink } from "../workspace.js";

function disputeDialog(row, onSent) {
  modal((close) => {
    const text = h("textarea.input", { rows: 4, placeholder: t("dashboard.disputePlaceholder"), autofocus: true,
      "aria-label": t("dashboard.disputePlaceholder") });
    const status = h("div", { "aria-live": "polite" });
    const send = h("button.btn", { type: "button", text: t("dashboard.disputeSend") });
    send.addEventListener("click", async () => {
      if (text.value.trim().length < 3) { text.focus(); return; }
      send.disabled = true;
      try {
        await api("/api/disputes", { method: "POST", body: { task_id: row.task_id, message: text.value.trim() } });
        close();
        onSent();
      } catch (error) {
        send.disabled = false;
        replace(status, errorBox(error));
      }
    });
    return h("div.stack", {},
      h("h2.h3", {}, t("dashboard.disputeTitle")),
      h("p.small", {}, `${row.goal} · ${hoursMinutes(Math.abs(row.seconds), t)}`),
      h("p.dim", {}, t("dashboard.disputeBody")),
      text, status,
      h("div.row", {}, send, h("button.btn.ghost", { type: "button", onclick: close, text: t("common.cancel") })));
  });
}

// What the pace means for the next charge, in one line under the balance.
function forecastLine(forecast) {
  if (!forecast) return null;
  if (forecast.tone === "empty") return h("p.small.dim", {}, t("dashboard.runout.empty"));
  const values = {
    // "lower" points at the next charge, a day rather than a moment; the rest are moments.
    date: forecast.tone === "lower"
      ? shortDate(new Date(forecast.at).toISOString(), locale())
      : dateTime(new Date(forecast.at).toISOString(), locale()),
    used: hoursMinutes(forecast.projected, t),
    total: hoursMinutes(forecast.total, t),
  };
  return h("p.small.dim", {},
    h("span.compact-only", {}, t(`dashboard.runout.${forecast.tone}`, values)),
    h("span.wide-only", {}, t(`overview.runout.${forecast.tone}`, values)));
}

function hoursCard(view, config, refresh, announce, forecast) {
  const total = view.plan_seconds;
  const left = percentLeft(view.balance_seconds, total);
  const buy = h("button.btn.ghost", { type: "button",
    text: t("dashboard.buyHoursCharge", { h: config.hour_pack.hours,
      p: chargeLabel(config, "hours", config.hour_pack.price_usd) }) });
  buy.addEventListener("click", async () => {
    buy.disabled = true;
    try {
      if (config.enabled) {
        // Billing on: the one-off hour pack is paid on Platega's page, and this page is where it returns to.
        choosePayment(config, "hours");
        buy.disabled = false;
      } else {
        await api("/api/billing/dev/buy-hours", { method: "POST" });
        announce.textContent = t("dashboard.bought", { h: config.hour_pack.hours });
        refresh();
      }
    } catch (error) {
      buy.disabled = false;
      buy.after(errorBox(error));
    }
  });
  return h("section.card.hours", { "aria-labelledby": "hours-title" },
    h("div.spread", {}, h("h2.h3", { id: "hours-title" }, t("dashboard.hoursTitle")),
      h("span.small", {}, t("dashboard.periodEnds", { date: shortDate(view.period_end, locale()) }))),
    h("p.time-left", {}, t("dashboard.hoursLeft", { left: hoursMinutes(view.balance_seconds, t), total: hoursMinutes(total, t) }),
      h("span.wide-only", { "aria-hidden": "true" }, `${left}%`)),
    h("div.bar", { role: "img", "aria-label": `${left}%` },
      h("i", { style: `width:${left}%` })),
    forecastLine(forecast),
    view.purchased_seconds > 0
      ? h("p.small", {}, t("dashboard.purchased", { h: hoursMinutes(view.purchased_seconds, t) }))
      : null,
    // Payments off on a real server: more hours come from the admin, not from a button that cannot work.
    config.enabled || config.dev ? h("p", {}, buy) : manualAccessBox());
}

// The shared web search: free searches left, bought ones, and the pack. Hidden when the server has no shared key.
function searchCard(usage, config, refresh, announce) {
  if (!usage.enabled) return null;
  const out = (usage.day === 0 || usage.week === 0) && usage.bought === 0;
  // Billing on, but the pack has no price for these payments yet: no button that cannot work.
  const sold = config.dev || (config.enabled && config.charge.prices.searches);
  const buy = h("button.btn", { type: "button", text: t("dashboard.buySearches", { n: usage.pack.searches,
    p: chargeLabel(config, "searches", usage.pack.price_usd) }) });
  buy.addEventListener("click", async () => {
    buy.disabled = true;
    try {
      if (config.enabled) {
        choosePayment(config, "searches");
        buy.disabled = false;
      } else {
        await api("/api/billing/dev/buy-searches", { method: "POST" });
        announce.textContent = t("dashboard.boughtSearches", { n: usage.pack.searches });
        refresh();
      }
    } catch (error) {
      buy.disabled = false;
      buy.after(errorBox(error));
    }
  });
  return h("section.card", { id: "searches", "aria-labelledby": "searches-title" },
    h("h2.h3", { id: "searches-title" }, t("dashboard.searchTitle")),
    out ? h("p.banner.warn", { role: "status" }, t("dashboard.searchOut")) : null,
    h("p", {}, t("dashboard.searchFree", { day: usage.day, perDay: usage.per_day, week: usage.week,
      perWeek: usage.per_week })),
    usage.bought > 0 ? h("p.small", {}, t("dashboard.searchBought", { n: usage.bought })) : null,
    sold ? h("p", {}, buy) : null,
    h("p.small.dim", {}, t("dashboard.searchOwnKey")));
}

// The Remote plan: the machine is the person's own, so the page shows how to connect it, not hours.
function connectDialog(config) {
  const text = JSON.stringify(config, null, 2);
  modal((close) => {
    const copy = h("button.btn.ghost", { type: "button", text: t("dashboard.copy") });
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(text);
        copy.textContent = t("dashboard.copied");
      } catch (error) {
        if (!(error instanceof DOMException)) throw error;
      }
    });
    return h("div.stack", {},
      h("h2.h3", {}, t("dashboard.connectTitle")),
      h("p.dim", {}, t("dashboard.connectBody")),
      h("pre.code", {}, text),
      h("p.hint", {}, t("dashboard.connectOnce")),
      h("div.row", {}, copy, h("button.btn", { type: "button", autofocus: true, onclick: close, text: t("common.close") })));
  });
}

function remoteCard(view, machines, reload) {
  const connect = h("button.btn", { type: "button",
    text: machines.length ? t("dashboard.reconnect") : t("dashboard.connect") });
  const holder = h("p", {}, connect);
  connect.addEventListener("click", async () => {
    connect.disabled = true;
    try {
      const answer = await api("/api/machines/remote/connect", { method: "POST" });
      connectDialog(answer.runner_config);
      reload();
    } catch (error) {
      holder.after(errorBox(error));
    }
    connect.disabled = false;
  });
  return h("section.card", { "aria-labelledby": "remote-title" },
    h("div.spread", {}, h("h2.h3", { id: "remote-title" }, t("dashboard.remoteTitle")),
      h("span.small", {}, t("dashboard.periodEnds", { date: shortDate(view.period_end, locale()) }))),
    h("p", {}, t("dashboard.remoteText")),
    holder);
}

function machineCard(machines, own, reload) {
  const machine = machines[0];
  return h("section.card", { "aria-labelledby": "machine-title" },
    h("h2.h3", { id: "machine-title" }, t("dashboard.machinesTitle")),
    machine
      ? h("div.stack", {},
          h("p.row", {}, machinePill(machine.display_status),
            h("span.small", {}, `${machine.vcpu} vCPU · ${machine.memory_gb} GB · ${machine.disk_gb} GB`)),
          // A machine in trouble is not mended by waiting: say so, and offer a new one.
          machine.display_status === "error" && !own
            ? h("div.banner.err", { role: "alert" }, h("p", {}, t("machine.deadNote")),
                h("p", {}, h("button.btn", { type: "button", text: t("machine.reset"),
                  onclick: () => resetMachineDialog(machine, reload) })))
            : null,
          exportButton(`/api/machines/${machine.id}/export`, t("dashboard.export")))
      : h("p.dim", {}, own ? t("dashboard.noRemoteMachine") : t("dashboard.noMachine")));
}

function tasksCard(tasks, navigate) {
  return h("section.card.recent", { "aria-labelledby": "tasks-title" },
    h("div.spread", {}, h("h2.h3", { id: "tasks-title" }, t("dashboard.tasksTitle")),
      workspaceLink("chip", t("nav.newTask"), navigate)),
    tasks.length
      ? h("ul.list", {}, tasks.slice(0, 20).map((task) => h("li", {},
          h("div.spread", {}, h("a.title", { href: `/tasks/${task.id}`, "data-link": "" }, task.title || task.goal.split("\n")[0]),
            taskPill(task.status)),
          h("p.meta", {}, `${dateTime(task.created_at, locale())} · ${hoursMinutes(task.used_seconds, t)}`))))
      : emptyBox(t("dashboard.noTasks"), workspaceLink("btn", t("dashboard.firstTask"), navigate)));
}

// Under a minute the shown value is 0, and "−0" would read as a glitch.
const sign = (seconds) => (Math.abs(seconds) < 60 ? "" : seconds < 0 ? "−" : "+");

// What the customer chose to pay for the model: a key shows its last four, a ChatGPT sign-in its account.
function modelLine(key) {
  const name = key.provider === "other" ? t("onboarding.otherName") : key.label;
  return key.provider === "chatgpt" ? `${name}${key.chatgpt_email ? ` · ${key.chatgpt_email}` : ""}` : `${name} ••••${key.last4}`;
}

function feedCard(feed, refresh) {
  return h("section.card.charges", { "aria-labelledby": "feed-title" },
    h("h2.h3", { id: "feed-title" }, t("dashboard.feedTitle")),
    feed.length
      ? h("ul.list", {}, feed.map((row) => h("li", {},
          h("div.spread", {},
            h("span", {}, row.kind === "usage" && row.task_id
              ? h("a.title", { href: `/tasks/${row.task_id}`, "data-link": "" }, row.goal.split("\n")[0] || t("dashboard.kind.usage"))
              : t(`dashboard.kind.${row.kind}`)),
            h("b", {}, `${sign(row.seconds)}${hoursMinutes(Math.abs(row.seconds), t)}`)),
          h("p.row.meta", {}, dateTime(row.at, locale()), (row.kind === "refund" || row.kind === "adjustment") && row.reason ? ` · ${row.reason}` : "",
            row.kind === "usage" && row.task_id
              ? row.disputed
                ? h("span", {}, t("dashboard.disputeSent"))
                : h("button.linkbtn", { type: "button", onclick: () => disputeDialog(row, refresh), text: t("dashboard.dispute") })
              : null))))
      : h("p.dim", {}, t("dashboard.feedEmpty")));
}

function overview(root, view, navigate) {
  const tabs = h("div.switcher", { role: "group", "aria-label": t("dashboard.title") });
  for (const name of ["overview", "tasks", "charges"]) {
    const button = h("button", { type: "button", "aria-pressed": String(name === root.dataset.view),
      text: t(`overview.${name}`), onclick: () => {
        root.dataset.view = name;
        history.replaceState({ dashboardView: name }, "");
        for (const item of tabs.children) item.setAttribute("aria-pressed", String(item === button));
      } });
    tabs.append(button);
  }
  const label = t("pricing.planNames")[view.plan] || view.plan;
  return h("div.wide-only.overview", {},
    h("p.dim", {}, t("overview.subtitle")),
    h("div.spread", {}, tabs, workspaceLink("btn", t("nav.newTask"), navigate)),
    h("section.plan-summary", {},
      h("h2.h3", {}, t("overview.plan")),
      h("div.spread", {},
        h("span", {}, label),
        h("a.btn.ghost", { href: "/settings#plan", "data-link": "" }, t("overview.manage")))),
    view.own_machine ? null : h("h2.h3.limits", {}, t("overview.limits")));
}

export async function dashboardScreen(root, { navigate }) {
  root.dataset.view = history.state?.dashboardView || "overview";
  const announce = liveRegion();
  const load = async () => {
    const [ledgerView, config, machines, tasks, key, searches] = await Promise.all([
      api("/api/ledger"), api("/api/billing/config"), api("/api/machines"), api("/api/tasks"), api("/api/model-key"),
      api("/api/search/usage"),
    ]);
    const view = ledgerView.subscription;
    if (view.status === "none") {
      replace(root, h("h1.h2", {}, t("dashboard.title")),
        emptyBox(t("dashboard.noPlan"), h("a.btn", { href: "/start", "data-link": "" }, t("dashboard.startTrial"))));
      return;
    }
    // What the tasks of this period used, for the pace under the balance. A cheaper paid plan exists
    // below only Pro and Max, so only they get the downgrade hint.
    const used = (ledgerView.feed || [])
      .filter((row) => row.kind === "usage")
      .reduce((sum, row) => sum - Number(row.seconds || 0), 0);
    const forecast = runoutForecast({
      balanceSeconds: view.balance_seconds,
      usedSeconds: used,
      planSeconds: view.plan_seconds,
      periodStart: view.period_start,
      periodEnd: view.period_end,
      lowerable: view.plan === "pro" || view.plan === "max",
    });
    replace(root, h("div.stack-lg.dashboard", {},
      h("h1.h2", {}, t("dashboard.title")),
      overview(root, view, navigate),
      view.trial_reminder
        ? h("div.banner.warn", { role: "status" },
            h("p", {}, t("dashboard.trialBanner", { price: view.price_after_trial_usd })),
            h("p", {}, h("a.inline", { href: "/settings", "data-link": "" }, t("dashboard.toSettings"))))
        : null,
      view.own_machine ? remoteCard(view, machines, reload) : hoursCard(view, config, reload, announce, forecast),
      searchCard(searches, config, reload, announce),
      machineCard(machines, view.own_machine, reload),
      tasksCard(tasks, navigate),
      feedCard(ledgerView.feed, reload),
      h("section.card", {}, h("h2.h3", {}, t("dashboard.keyTitle")),
        h("p.row", {}, key.set
          ? modelLine(key)
          : t("dashboard.keyNone"),
          h("a.inline", { href: "/settings", "data-link": "" }, t("common.change")))),
      announce));
  };
  const reload = () => load().catch((error) => replace(root, errorBox(error, reload)));
  replace(root, skeleton(3), h("span.skeleton.block"), skeleton(4));
  // Back from paying: the server asks Platega, so a payment shows up even if its callback is late.
  await syncPayments().catch((error) => console.error(error));
  await load();
  const timer = setInterval(() => load().catch(() => {}), 15000);
  return () => clearInterval(timer);
}
