// A sentence that ends in a way to reach support: the words of the link are part of the sentence ("If you have moved,
// {link}."), so each language puts them where its grammar wants, and the link is a real mail link.

import { h } from "./dom.js";

export const SUPPORT_ADDRESS = "support@kvist.site";

/** "If you have moved, {link}." -> ["If you have moved, ", "."]. A text without {link} has no link: [text, ""]. */
export function splitAtLink(template) {
  const at = template.indexOf("{link}");
  return at < 0 ? [template, ""] : [template.slice(0, at), template.slice(at + "{link}".length)];
}

export function supportSentence(template, linkText) {
  const [before, after] = splitAtLink(template);
  return h("span", {}, before, h("a", { href: `mailto:${SUPPORT_ADDRESS}` }, linkText), after);
}
