// The colours of the claude skin: Claude Code's default dark theme, as measured on its screen.
// One table, so a shade is changed in one place; the shared `color` palette of the skin is built from it.
export const cc = {
  brand: "#d77757",
  // The 3-letter highlight that sweeps over the spinner's verb.
  shimmer: "#eb9f7f",
  dim: "#999999",
  // The detail inside the spinner's parentheses ("thinking with medium effort").
  detail: "#a8a8a8",
  rule: "#888888",
  dash: "#505050",
  accent: "#b1b9f9",
  ok: "#4eba65",
  err: "#ff6b80",
  auto: "#ffc107",
  edits: "#af87ff",
  shell: "#fd5db1",
  userBg: "#373737",
  userText: "#ffffff",
  addBg: "#022800",
  addWordBg: "#044700",
  addFg: "#50c850",
  delBg: "#3d0100",
  delWordBg: "#5c1010",
  delFg: "#dc5a5a",
  statAdd: "#38a660",
  statDel: "#b3596b",
} as const

// Code in a diff (Monokai-like).
export const monokai = {
  keyword: "#f92672",
  definition: "#66d9ef",
  function: "#a6e22e",
  params: "#fd971f",
  string: "#e6db74",
  number: "#be84ff",
  comment: "#75715e",
  plain: "#f8f8f2",
} as const
