// The finished food order, beside the chat: the same page Kvist opens on a person's own computer (kernel/food/page_files), served by
// the cloud. Only the order's data comes from the person's machine.

import { fill, h } from "../dom.js";
import { t } from "../i18n.js";
import { active, dropOrder, store } from "../store.js";

const ADDRESS = /^\/api\/tasks\/\d+\/pages\/[a-z0-9_-]+\/$/;
// The page says "The order is placed" for five seconds; when it says nothing any more, it is taken away all the same.
const LAST_WORDS_MS = 9000;

let shown = null; // {key, frame}
let leaving = 0;

addEventListener("message", (event) => {
  if (event.origin !== location.origin || event.source !== shown?.frame.contentWindow || event.data?.kvistOrder !== "over") return;
  const agent = store.agents.get(shown.agentId);
  if (agent) dropOrder(agent);
});

export const orderPanel = {
  title: () => t("your order"),
  render(agent, el) {
    const { address, closed } = agent.order;
    if (!ADDRESS.test(address)) return;
    const key = `${agent.id}:${address}`;
    if (shown?.key !== key) shown = { key, agentId: agent.id, frame: h("iframe", { class: "order-frame", src: `/order/?at=${encodeURIComponent(address)}`, title: t("your order") }) };
    if (shown.frame.parentNode !== el) fill(el, shown.frame);
    clearTimeout(leaving);
    if (closed) leaving = setTimeout(() => active() === agent && agent.order?.closed && dropOrder(agent), LAST_WORDS_MS);
  },
  gone() {
    clearTimeout(leaving);
    shown = null;
  },
};
