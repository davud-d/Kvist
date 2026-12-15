// The last funnel step: the model key. A working key sends the person to the workspace,
// where tasks are written. The machine has been preparing since sign-in.
import { api } from "../api.js";
import { fromBoot } from "../boot.js";
import { h, replace, skeleton } from "../dom.js";
import { t } from "../i18n.js";
import { keyWidget } from "../keywidget.js";

export async function onboardingScreen(root, { navigate }) {
  replace(root, skeleton(3));
  const [subscription, providers, saved] = await Promise.all([
    fromBoot("subscription", () => api("/api/billing/subscription")),
    fromBoot("providers", () => api("/api/model-providers")),
    fromBoot("key", () => api("/api/model-key")),
  ]);
  if (subscription.status === "none") {
    navigate("/start", { replace: true });
    return null;
  }
  if (saved.set) {
    // The key already works: nothing to set up here, and the workspace is its own page, not a screen of this app.
    location.replace("/workspace/");
    return null;
  }
  replace(root,
    h("section.stack-lg", {},
      h("h1.h2", { text: t("onboarding.title") }),
      h("p.small", { text: t("onboarding.lead") }),
      keyWidget({ providers, saved, onValid: () => location.replace("/workspace/") })));
  return null;
}
