// Path → screen. The pricing page is not here: it is prerendered HTML served by the server.
import { connectionsScreen } from "./screens/connections.js";
import { dashboardScreen } from "./screens/dashboard.js";
import { onboardingScreen } from "./screens/onboarding.js";
import { startScreen } from "./screens/start.js";
import { taskScreen } from "./screens/task.js";

export const routes = [
  { pattern: /^\/connections\/?$/, screen: connectionsScreen, title: "nav.settings", nav: "/settings" },
  { pattern: /^\/start\/?$/, screen: startScreen, title: "start.title", nav: null, funnel: true },
  { pattern: /^\/onboarding\/?$/, screen: onboardingScreen, title: "onboarding.title", nav: null, funnel: true },
  { pattern: /^\/dashboard\/?$/, screen: dashboardScreen, title: "nav.dashboard", nav: "/dashboard" },
  { pattern: /^\/tasks\/(\d+)\/?$/, screen: taskScreen, title: "task.goal", nav: null },
  { pattern: /^\/settings\/?$/, screen: (root, ctx) => import("./screens/settings.js").then((m) => m.settingsScreen(root, ctx)), title: "nav.settings", nav: "/settings" },
  { pattern: /^\/admin\/?$/, screen: (root, ctx) => import("./screens/admin.js").then((m) => m.adminScreen(root, ctx)), title: "nav.admin", nav: "/admin" },
];
