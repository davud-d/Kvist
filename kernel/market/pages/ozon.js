// What Kvist reads and presses on Ozon's pages. Class names there are generated anew with every release, so everything
// goes by the page's own widget names, by the state it carries for its scripts, and by the words on the buttons.
(() => {
  const MONEY = /^\d[\d\s]*(?:[.,]\d+)?\s*(?:₽|₸|֏|₾|₼|\$|€|с|сом|сум|Br|BYN|so.?m)(?:\s|$)/;
  const all = (selector, root = document) => [...root.querySelectorAll(selector)];
  const widget = name => document.querySelector(`[data-widget="${name}"]`);
  const text = element => (element?.innerText || "").trim();
  const lines = element => text(element).split("\n").map(line => line.trim()).filter(Boolean);
  const flat = element => lines(element).join(" / ");
  const seen = element => element.getBoundingClientRect().width > 0;
  const pause = ms => new Promise(done => setTimeout(done, ms));
  const numberIn = address => (address || "").match(/\/product\/(?:[^/?]*-)?(\d+)/)?.[1] || "";

  function states(name) {
    return all(`[id^="state-${name}-"]`).flatMap(element => {
      try { return [JSON.parse(element.dataset.state)]; } catch { return []; }
    });
  }
  async function until(look, ms) {
    const end = Date.now() + ms;
    for (;;) {
      const found = look();
      if (found || Date.now() > end) return found;
      await pause(150);
    }
  }
  // A page is drawn before its buttons work, so a press that changed nothing is made again.
  async function press(button, look, ms = 2000) {
    for (let tries = 0; tries < 3; tries += 1) {
      button()?.click();
      const found = await until(look, ms);
      if (found) return found;
    }
    return null;
  }
  const layer = element => { while (element.parentElement !== document.body) element = element.parentElement; return element; };
  const rows = () => all('[data-widget="cartSplit"] input[inputmode]').map(input => {
    let row = input;
    while (row.parentElement && !row.querySelector('input[type="checkbox"]')) row = row.parentElement;
    return { row, input };
  });
  // The page writes the numbers of the goods into its state only when it loads, in the order of the rows.
  const numbers = () => states("cartSplit").flatMap(state => (state.cartItems || []).map(item => String(item.controls?.favoriteToggle?.id || "")));
  const rowOf = line => rows()[numbers().indexOf(line)];
  const buyButton = () => all('[data-widget="webAddToCart"] button').find(seen);

  return {
    ready(kind) {
      if (kind === "home") return Boolean(widget("searchBarDesktop"));
      if (kind === "search") return all(".tile-root").some(tile => lines(tile).some(line => MONEY.test(line))) || /ничего не наш|не нашли|nothing found/i.test(text(document.body));
      if (kind === "product") return Boolean(widget("webProductHeading") && (buyButton() || widget("webOutOfStock"))) || Boolean(widget("webOutOfStock"));
      if (kind === "cart") return rows().length > 0 || Boolean(widget("emptyCart"));
      return document.readyState === "complete" && text(document.body).length > 300;
    },
    where: () => lines(widget("addressBookBarWeb")).filter(word => word !== "•").join(", "),
    signedIn: () => states("profileMenuAnonymous").length === 0,
    says: () => `${document.title}: ${flat(document.body)}`.slice(0, 400),
    orders: () => text(document.querySelector('[data-widget="orderList"], [data-widget="container"]') || document.body),

    async results() {
      // The first screen brings a few goods, the next ones come as the page is scrolled.
      for (let count = 0; count < all(".tile-root").length && count < 24;) {
        count = all(".tile-root").length;
        window.scrollTo(0, document.body.scrollHeight);
        await until(() => all(".tile-root").length > count, 1500);
      }
      return all(".tile-root").map(tile => {
      const said = lines(tile);
      const rating = said.findIndex(line => /^[1-5](?:[.,]\d)?$/.test(line));
      const names = all('a[href*="/product/"]', tile).map(text).filter(Boolean);
      return {
        id: numberIn(tile.querySelector('a[href*="/product/"]')?.getAttribute("href")), name: names.at(-1) || "",
        price: said.find(line => MONEY.test(line)) || "", rating: rating < 0 ? "" : said[rating],
        reviews: rating < 0 ? "" : said[rating + 1] || "", delivery: said.at(-1) || "",
      };
      }).filter(item => item.id && item.name);
    },

    product() {
      const described = all('script[type="application/ld+json"]').flatMap(script => {
        try { return [JSON.parse(script.textContent)]; } catch { return []; }
      }).find(data => data["@type"] === "Product") || {};
      // Every size and colour is a product of its own. A colour has only a picture: its price and a word say what it is.
      const variants = states("universalAspects").flatMap(state => state.items || []).flatMap(item => Object.values(item))
        .filter(item => Array.isArray(item?.variants)).flatMap(item => item.variants.map(one => {
          const { price, image, common, ...named } = one;
          const words = [...JSON.stringify(named).matchAll(/"text":"([^"]+)"/g)].map(found => found[1]);
          return { id: numberIn(common?.refreshDeeplink), kind: image ? "another look" : "", current: Boolean(common?.isSelected),
                   name: (words.length ? words : [price?.price?.[0]?.text || ""]).join(" "), available: !common?.isOutOfStock };
        })).filter(one => one.id);
      return {
        name: text(widget("webProductHeading")) || described.name || "", price: flat(widget("webPrice")),
        available: Boolean(buyButton()), rating: flat(widget("webSingleProductScore")), delivery: lines(buyButton()).slice(1).join(" "),
        seller: states("webCurrentSeller").map(state => [...JSON.stringify(state).matchAll(/"(?:text|title|name|content)":"([^"]+)"/g)].map(found => found[1])
          .find(word => /^(ИП|ООО|АО|ОсОО|ТОО|LLC|Ozon)(\s|$)/.test(word)) || "").find(Boolean) || "", sizes: [], variants,
        facts: (described.additionalProperty || []).map(one => [one.name, [].concat(one.value).join(", ")]),
        description: String(described.description || ""),
      };
    },

    async add() {
      const inCart = () => /в корзине|in cart/i.test(text(buyButton()));
      if (inCart()) return { added: true, said: "" };
      if (!buyButton()) return { added: false, said: flat(widget("webOutOfStock")) };
      // Clothes: a dialog in a layer above the page repeats the sizes, with this one chosen, and has the real button.
      const page = layer(buyButton());
      const confirm = () => all("button").find(button => layer(button) !== page && seen(button) && /^(в корзину|add to cart)/i.test(text(button)));
      if (!await press(buyButton, () => inCart() || confirm(), 3000)) return { added: false, said: "" };
      if (inCart()) return { added: true, said: "" };
      await pause(300);
      return { added: Boolean(await press(confirm, () => inCart() || !confirm(), 3000)), said: "" };
    },

    cart() {
      const ids = numbers(), total = text(widget("total"));
      return {
        lines: rows().map(({ row, input }, index) => {
          const said = lines(row);
          const price = said.find(line => MONEY.test(line)) || "";
          const info = said.slice(0, said.indexOf(price)).filter(line => !/^осталось|^осталась|^\d.*\/\s*(ед|шт)/i.test(line));
          return { line: ids[index] || "", id: ids[index] || "", name: info[0] || "", options: info.length > 1 ? info.at(-1) : "",
                   quantity: Number(input.value) || 1, price, chosen: row.querySelector('input[type="checkbox"]').checked };
        }),
        total: total.match(/(?:Общая стоимость|Итого|Total)\s*\n\s*([^\n]+)/)?.[1] || "", summary: flat(widget("total")),
      };
    },

    async step(line, up) {
      const { input } = rowOf(line);
      const was = input.value;
      const button = () => all("button", input.parentElement.parentElement).at(up ? -1 : 0);
      await press(button, () => rowOf(line)?.input.value !== was);
      return Number(rowOf(line)?.input.value) || 0;
    },

    async remove(line) {
      const count = rows().length;
      const { row } = rowOf(line);
      const sure = await press(() => all("[quantity] button", row).at(-1),
        () => all("button").find(button => layer(button) !== layer(row) && /^(удалить|delete)$/i.test(text(button))));
      if (!sure) return false;
      sure.click();
      return Boolean(await until(() => rows().length < count, 5000));
    },
  };
})()
