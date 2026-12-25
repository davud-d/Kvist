// What Kvist reads and presses on Wildberries' pages. A class there ends in a generated part ("productTitle--ktP8Z"), so
// only the readable beginning is used, with data attributes and the words on the buttons.
(() => {
  const all = (selector, root = document) => [...root.querySelectorAll(selector)];
  const part = (name, root = document) => root.querySelector(`[class*="${name}--"]`);
  const text = element => (element?.innerText || "").trim();
  const lines = element => text(element).split("\n").map(line => line.trim()).filter(Boolean);
  const flat = element => lines(element).join(" / ");
  const pause = ms => new Promise(done => setTimeout(done, ms));
  const money = line => /^\d[\d\s]*(?:[.,]\d+)?\s*(?:₽|₸|֏|₾|₼|\$|€|с|сом|сум|Br|BYN|so.?m)(?:\s|$)/.test(line);
  const numberIn = address => (address || "").match(/\/catalog\/(\d+)\//)?.[1] || "";

  async function until(look, ms) {
    const end = Date.now() + ms;
    for (;;) {
      const found = look();
      if (found || Date.now() > end) return found;
      await pause(150);
    }
  }
  // A page is drawn before its buttons work, so a press that changed nothing is made again.
  async function press(button, look, ms = 1500) {
    for (let tries = 0; tries < 3; tries += 1) {
      button()?.click();
      const found = await until(look, ms);
      if (found) return found;
    }
    return null;
  }
  // The page counts its prices up from zero for show, very slowly in a tab behind others. This is what it counts up to:
  // the price of one, without the discount of the WB Wallet.
  function units() {
    try {
      return Object.fromEntries((JSON.parse(localStorage.getItem("_basket"))?.basketItems || [])
        .map(item => [String(item.cod1S || item.nmId || item.id), Number(item.priceWithCouponAndDiscount) || 0]));
    } catch { return {}; }
  }
  const orderButtons = () => part("orderButtonsWrapper");
  const buyButton = () => all("button", orderButtons() || document).find(button => /^(добавить )?в корзину/i.test(text(button)));
  const sizeButtons = () => all('[class*="sizesListButton--"]');
  const sizeName = button => lines(button)[0] || "";
  const rows = () => all(".j-b-basket-item");
  const rowOf = line => rows().find(row => row.dataset.basketItemId === line);

  return {
    ready(kind) {
      const page = text(document.body);
      if (kind === "home") return Boolean(document.querySelector("#searchInput"));
      if (kind === "search") return all('[data-nm-id] [data-testid="product-card-current-price"]').length > 0 || /ничего не наш|не нашли/i.test(page);
      if (kind === "product") return Boolean(part("productTitle") && (orderButtons() || /нет в наличии/i.test(page))) || /не найдено/i.test(page);
      if (kind === "cart") return rows().length > 0 || /в корзине пока пусто/i.test(page);
      return document.readyState === "complete" && page.length > 300;
    },
    where: () => text(document.querySelector(".j-geocity-link")),
    signedIn() {
      // The cart's link comes with the rest of the header: without it the page has not said yet.
      const links = all("header a, header button");
      return links.some(link => link.href?.includes("/lk/basket")) && !links.some(link => /^войти$/i.test(text(link)));
    },
    says: () => `${document.title}: ${flat(document.body)}`.slice(0, 400),
    orders: () => text(document.querySelector("main") || document.body),

    results: () => all("[data-nm-id]").map(card => {
      const said = lines(card);
      const rating = said.findIndex(line => /^[1-5](?:[.,]\d)?$/.test(line));
      const wallet = said.find(line => /кошельком/i.test(line)) || "";
      return {
        id: card.dataset.nmId, name: card.querySelector("a[aria-label]")?.getAttribute("aria-label") || "",
        price: `${text(card.querySelector('[data-testid="product-card-current-price"]'))} ${wallet}`.trim(),
        rating: rating < 0 ? "" : said[rating], reviews: rating < 0 ? "" : (said[rating + 1] || "").replace(/^·\s*/, ""),
        delivery: said.at(-1) || "",
      };
    }).filter(item => item.name),

    async product() {
      const number = numberIn(location.pathname);
      // The page's own file with the full description; it names the same thing in every release.
      const file = await until(() => performance.getEntriesByType("resource").map(entry => entry.name)
        .find(name => name.includes(`/${number}/info/`) && name.endsWith("/card.json")), 2500);
      let card = {};
      if (file) try { card = await (await fetch(file)).json(); } catch { card = {}; }
      const prices = [["with WB Wallet", part("priceBlockWalletPrice")], ["otherwise", part("priceBlockFinalPrice")]]
        .filter(([, element]) => text(element)).map(([name, element]) => `${text(element)} ${name}`);
      return {
        name: text(part("productTitle")) || card.imt_name || "", price: prices.join(" / ") || lines(part("priceBlock"))[0] || "",
        available: Boolean(orderButtons()), rating: lines(part("productCommonInfo"))[0] || "", delivery: flat(part("deliveryInfoWrap")),
        seller: flat(part("sellerInfoHeader")),
        sizes: sizeButtons().map(button => ({ name: sizeName(button), note: lines(button).slice(1).join(" "),
          available: !button.disabled && !/disabled|soldout/i.test(`${button.className} ${button.parentElement.className}`) })),
        variants: all('a[href*="/detail.aspx"]', part("sizesAndColors") || document.createElement("div")).map(link => ({
          id: numberIn(link.href), name: link.title || link.querySelector("img")?.alt || "", kind: "colour",
          current: numberIn(link.href) === number, available: true })),
        facts: (card.options || []).map(one => [one.name, one.value]), description: String(card.description || ""),
      };
    },

    async add(size) {
      if (size) {
        const button = () => sizeButtons().find(one => sizeName(one).toLowerCase() === size.toLowerCase());
        if (!button()) return { added: false, said: `no size ${size}` };
        if (!await press(button, () => /sizeActive--/.test(button().className))) return { added: false, said: `the size ${size} cannot be chosen` };
      }
      if (!buyButton()) return { added: false, said: flat(orderButtons()) };
      const added = await press(buyButton, () => /в корзине/i.test(text(orderButtons())) || document.querySelector(".mo-modal__wrapper"), 2500);
      if (added instanceof Element) return { added: false, said: flat(added) };
      return { added: Boolean(added), said: "" };
    },

    cart() {
      const price = units();
      let summary = document.querySelector('[data-testid="basket-checkout-button"]');
      while (summary && !lines(summary).some(money)) summary = summary.parentElement;
      return {
        lines: rows().map(row => {
          const said = lines(row), name = text(part("goodInfoName", row)) || said[0] || "", options = said[said.indexOf(name) + 1] || "";
          const id = numberIn(row.querySelector('a[href*="/catalog/"]')?.href);
          return { line: row.dataset.basketItemId, id, name, options, unit: price[id] || 0,
                   quantity: Number(row.querySelector(".mo-input-count input")?.value) || 1, price: said.find(money) || "",
                   chosen: row.querySelector('input[type="checkbox"]')?.checked ?? true };
        }),
        total: lines(summary).filter(money).at(-1) || "", summary: flat(summary),
      };
    },

    async step(line, up) {
      const value = () => rowOf(line)?.querySelector(".mo-input-count input")?.value;
      const was = value();
      await press(() => rowOf(line)?.querySelector(`.mo-input-count__action_${up ? "end" : "start"}`), () => value() !== was);
      return Number(value()) || 0;
    },

    async remove(line) {
      // The last of the row's two icons; the other one only marks a favourite.
      const bin = () => rowOf(line) && all("button", part("basketItemControls", rowOf(line))).at(-1);
      return Boolean(await press(bin, () => !rowOf(line)));
    },
  };
})()
