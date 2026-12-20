// Time is shown as work time on the model the account starts with, not as wallet time. A plan's hours are
// wallet hours; one minute of work on this model takes COEF of them. The test pins COEF to llm_models.json.
export const DEFAULT_COEF = 5;
export const PREVIEW_WALLET_MINUTES = 75;

export const previewWorkMinutes = () => PREVIEW_WALLET_MINUTES / DEFAULT_COEF;

/** Whole hours of work for wallet hours: 50 → 10. Never zero for a non-empty plan. */
export function workHours(walletHours) {
  return Math.max(1, Math.round(walletHours / DEFAULT_COEF));
}
