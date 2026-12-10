// Dashboard: the statement of the account on one screen. The hours left, drawn over the period with
// the pace carried forward; the machine, the model key and the shared search beside them; then the
// tasks and the ledger of the period, each row with the balance it left.
import { chargeLabel, syncPayments } from "../billing.js";
import { balanceChart } from "../chart.js";
import { resetMachineDialog } from "../machinereset.js";
import { choosePayment } from "../paydialog.js";
import { api } from "../api.js";
import { h, modal, replace, skeleton } from "../dom.js";
import { exportButton } from "../exporter.js";
import { balanceSeries, dateTime, hoursMinutes, percentLeft, runoutForecast, shortDate } from "../format.js";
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
  if (forecast.tone === "empty") return h("p.small", {}, t("dashboard.runout.empty"));
  // Running out before the next charge is the one forecast that asks something of the person.
  return h(`p.small${forecast.tone === "early" || forecast.tone === "tight" ? ".alert" : ""}`, {}, t(`dashboard.runout.${forecast.tone}`, {
    // "lower" points at the next charge, a day rather than a moment; the rest are moments.
    date: forecast.tone === "lower"
      ? shortDate(new Date(forecast.at).toISOString(), locale())
      : dateTime(new Date(forecast.at).toISOString(), locale()),
    used: hoursMinutes(forecast.projected, t),
    total: hoursMinutes(forecast.total, t),
  }));
}

function buyHoursButton(config, refresh, announce) {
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
  return buy;
}

function hoursCard({ view, config, refresh, announce, forecast, series }) {
  const total = view.plan_seconds;
  const chart = balanceChart({
    points: series.points, forecast, total: Math.max(total, view.balance_seconds),
    periodStart: view.period_start, periodEnd: view.period_end, lang: locale(),
    label: t("dashboard.chartLabel", { left: hoursMinutes(view.balance_seconds, t), total: hoursMinutes(total, t),
      date: shortDate(view.period_end, locale()) }),
  });
  return h("section.card.hours", { "aria-labelledby": "hours-title" },
    h("div.spread", {}, h("h2.h3", { id: "hours-title" }, t("dashboard.hoursTitle")),
      h("span.small", {}, t("dashboard.periodEnds", { date: shortDate(view.period_end, locale()) }))),
    h(`p.figure${view.balance_seconds <= 0 ? ".empty" : ""}`, {},
      h("span.big", {}, hoursMinutes(view.balance_seconds, t)),
      h("span.of", {}, t("dashboard.ofTotal", { total: hoursMinutes(total, t) }))),
    chart || h("div.bar", { role: "img", "aria-label": `${percentLeft(view.balance_seconds, total)}%` },
      h("i", { style: `width:${percentLeft(view.balance_seconds, total)}%` })),
    forecastLine(forecast),
    view.purchased_seconds > 0
      ? h("p.small", {}, t("dashboard.purchased", { h: hoursMinutes(view.purchased_seconds, t) }))
      : null,
    // Payments off on a real server: more hours come from the admin, not from a button that cannot work.
    config.enabled || config.dev ? h("p", {}, buyHoursButton(config, refresh, announce)) : manualAccessBox());
}

function quotaRow(label, left, of) {
  return h("div.quota-row", {},
    h("span", {}, label),
    h("div.bar", { "aria-hidden": "true" }, h("i", { style: `width:${percentLeft(left, of)}%` })),
    h("span", {}, h("span.num", {}, String(left)), ` / ${of}`));
}

// The shared web search: free searches left, bought ones, and the pack. Hidden when the server has no shared key.
function searchCard(usage, config, refresh, announce) {
  if (!usage.enabled) return null;
  const out = (usage.day === 0 || usage.week === 0) && usage.bought === 0;
  // Billing on, but the pack has no price for these payments yet: no button that cannot work.
  const sold = config.dev || (config.enabled && config.charge.prices.searches);
  const buy = h("button.btn.ghost", { type: "button", text: t("dashboard.buySearches", { n: usage.pack.searches,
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
    h("div.quota", { role: "group", "aria-label": t("dashboard.searchFree", { day: usage.day, perDay: usage.per_day,
      week: usage.week, perWeek: usage.per_week }) },
      quotaRow(t("dashboard.searchDay"), usage.day, usage.per_day),
      quotaRow(t("dashboard.searchWeek"), usage.week, usage.per_week)),
    usage.bought > 0 ? h("p.small", {}, t("dashboard.searchBought", { n: usage.bought })) : null,
    sold ? h("p", {}, buy) : null,
    h("p.small", {}, t("dashboard.searchOwnKey")));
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
  return h("section.card.hours", { "aria-labelledby": "remote-title" },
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
          h("p", {}, machinePill(machine.display_status)),
          h("dl.facts-list", {},
            h("dt", {}, t("dashboard.cpu")), h("dd", {}, `${machine.vcpu} vCPU`),
            h("dt", {}, t("dashboard.memory")), h("dd", {}, `${machine.memory_gb} GB`),
            h("dt", {}, t("dashboard.disk")), h("dd", {}, `${machine.disk_gb} GB`)),
          // A machine in trouble is not mended by waiting: say so, and offer a new one.
          machine.display_status === "error" && !own
            ? h("div.banner.err", { role: "alert" }, h("p", {}, t("machine.deadNote")),
                h("p", {}, h("button.btn", { type: "button", text: t("machine.reset"),
                  onclick: () => resetMachineDialog(machine, reload) })))
            : null,
          exportButton(`/api/machines/${machine.id}/export`, t("dashboard.export")))
      : h("p.dim", {}, own ? t("dashboard.noRemoteMachine") : t("dashboard.noMachine")));
}

// What the customer chose to pay for the model: a key shows its last four, a ChatGPT sign-in its account.
function modelLine(key) {
  const name = key.provider === "other" ? t("onboarding.otherName") : key.label;
  return key.provider === "chatgpt" ? `${name}${key.chatgpt_email ? ` · ${key.chatgpt_email}` : ""}` : `${name} ••••${key.last4}`;
}

function keyCard(key) {
  return h("section.card", { "aria-labelledby": "key-title" },
    h("h2.h3", { id: "key-title" }, t("dashboard.keyTitle")),
    key.set
      ? h("p", {}, h("code", {}, modelLine(key)))
      : h("p.banner.warn", { role: "status" }, t("dashboard.keyNone")),
    h("p", {}, h("a.inline", { href: "/settings", "data-link": "" }, t("common.change"))));
}

function tasksCard(tasks, navigate) {
  return h("section.card.wide", { "aria-labelledby": "tasks-title" },
    h("div.spread", {}, h("h2.h3", { id: "tasks-title" }, t("dashboard.tasksTitle")),
      workspaceLink("btn", t("nav.newTask"), navigate)),
    tasks.length
      ? h("div.table-scroll", {}, h("table.ledger.tasks-table", {},
          h("thead", {}, h("tr", {},
            h("th", { scope: "col" }, t("dashboard.colTask")),
            h("th", { scope: "col" }, t("dashboard.colStatus")),
            h("th", { scope: "col" }, t("dashboard.colStarted")),
            h("th.n", { scope: "col" }, t("dashboard.colUsed")))),
          h("tbody", {}, tasks.slice(0, 20).map((task) => h("tr", {},
            h("td.what", {}, h("a.title", { href: `/tasks/${task.id}`, "data-link": "" }, task.goal.split("\n")[0])),
            h("td.state", {}, taskPill(task.status)),
            h("td.when", {}, dateTime(task.created_at, locale())),
            h("td.n", {}, hoursMinutes(task.used_seconds, t)))))))
      : emptyBox(t("dashboard.noTasks"), workspaceLink("btn", t("dashboard.firstTask"), navigate)));
}

// Under a minute the shown value is 0, and "−0" would read as a glitch.
const sign = (seconds) => (Math.abs(seconds) < 60 ? "" : seconds < 0 ? "−" : "+");

function feedCard(feed, after, refresh) {
  return h("section.card.wide", { "aria-labelledby": "feed-title" },
    h("h2.h3", { id: "feed-title" }, t("dashboard.feedTitle")),
    feed.length
      ? h("div.table-scroll", {}, h("table.ledger.feed-table", {},
          h("thead", {}, h("tr", {},
            h("th", { scope: "col" }, t("dashboard.colDate")),
            h("th", { scope: "col" }, t("dashboard.colEntry")),
            h("th.n", { scope: "col" }, t("dashboard.colHours")),
            h("th.n", { scope: "col" }, t("dashboard.colBalance")),
            h("th", { scope: "col" }, h("span.sr", {}, t("dashboard.dispute"))))),
          h("tbody", {}, feed.map((row) => h("tr", {},
            h("td.when", {}, dateTime(row.at, locale())),
            h("td.what", {}, row.kind === "usage" && row.task_id
              ? h("a.title", { href: `/tasks/${row.task_id}`, "data-link": "" }, row.goal.split("\n")[0] || t("dashboard.kind.usage"))
              : t(`dashboard.kind.${row.kind}`),
              (row.kind === "refund" || row.kind === "adjustment") && row.reason ? h("span.small", {}, ` · ${row.reason}`) : null),
            h(`td.n.hours${row.seconds > 0 ? ".plus" : ""}`, {}, `${sign(row.seconds)}${hoursMinutes(Math.abs(row.seconds), t)}`),
            h("td.n.after", { "data-label": t("dashboard.colBalance") }, after.has(row) ? hoursMinutes(after.get(row), t) : ""),
            h("td.act", {}, row.kind === "usage" && row.task_id
              ? row.disputed
                ? h("span.small", {}, t("dashboard.disputeSent"))
                : h("button.linkbtn", { type: "button", onclick: () => disputeDialog(row, refresh), text: t("dashboard.dispute") })
              : null))))))
      : h("p.dim", {}, t("dashboard.feedEmpty")));
}

function planLine(view) {
  const name = t(`pricing.planNames.${view.status === "trialing" ? "trial" : view.plan}`);
  return h("p.small", {}, `${name} · ${t("dashboard.periodEnds", { date: shortDate(view.period_end, locale()) })}`);
}

export async function dashboardScreen(root, { navigate }) {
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
    const feed = ledgerView.feed || [];
    // What the tasks of this period used, for the pace under the balance. A cheaper paid plan exists
    // below only Pro and Max, so only they get the downgrade hint.
    const used = feed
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
    const series = balanceSeries({ feed, balanceSeconds: view.balance_seconds, periodStart: view.period_start });
    replace(root, h("div.stack-lg", {},
      h("div.page-head", {}, h("h1.h2", {}, t("dashboard.title")), planLine(view)),
      view.trial_reminder
        ? h("div.banner.warn", { role: "status" },
            h("p", {}, t("dashboard.trialBanner", { price: view.price_after_trial_usd })),
            h("p", {}, h("a.inline", { href: "/settings", "data-link": "" }, t("dashboard.toSettings"))))
        : null,
      h("div.dash", {},
        view.own_machine
          ? remoteCard(view, machines, reload)
          : hoursCard({ view, config, refresh: reload, announce, forecast, series }),
        machineCard(machines, view.own_machine, reload),
        keyCard(key),
        searchCard(searches, config, reload, announce),
        tasksCard(tasks, navigate),
        feedCard(feed, series.after, reload)),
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
