// The one place that talks HTTP to Kvist Cloud. Every state-changing call carries X-Kvist-Client: the server
// refuses a POST without it (a cross-site form cannot set it).

import { localized } from "./format.js";

// What is said when nobody said anything: a proxy's page instead of the server's answer (a release, an overload).
const NO_ANSWER = "The server did not answer. Try again in a minute. / Сервер не ответил. Попробуйте ещё раз через минуту.";

export class ApiError extends Error {
  constructor(status, code, message, extra = {}) {
    super(code);
    this.status = status;
    this.code = code;
    this.localized = localized(message);
    this.extra = extra;
  }
}

/** api("/api/tasks", {method: "POST", body: {...}}) -> parsed JSON; rejects with ApiError. */
export async function api(path, { method = "GET", body, signal } = {}) {
  let response;
  try {
    response = await fetch(path, {
      method,
      credentials: "same-origin",
      signal,
      // A file goes as a form: the browser writes its own Content-Type, with the boundary.
      headers: { "X-Kvist-Client": "1", "X-Time-Zone": Intl.DateTimeFormat().resolvedOptions().timeZone,
        ...(body === undefined || body instanceof FormData ? {} : { "Content-Type": "application/json" }) },
      body: body === undefined || body instanceof FormData ? body : JSON.stringify(body),
    });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError(0, "offline", "No connection. Check the network and try again. / Нет соединения. Проверьте сеть и попробуйте ещё раз.");
  }
  const text = await response.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    // A proxy's error page: the status below says enough.
  }
  if (!response.ok) {
    const failure = data?.error ?? data?.detail ?? {};
    throw new ApiError(response.status, failure.code ?? `http_${response.status}`, failure.message || NO_ANSWER, failure);
  }
  return data;
}

export const post = (path, body = {}) => api(path, { method: "POST", body });
