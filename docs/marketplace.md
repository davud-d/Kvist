# Shopping on Ozon and Wildberries

Kvist looks for a thing in both shops, compares, puts it into the cart and shows you the cart. You check it, choose the
pickup point and pay. There is no command to learn, just say it:

```text
find an electric kettle up to 2000, compare Ozon and Wildberries
a black cotton T-shirt, size M, two of them, from Wildberries
```

1. The first time, Kvist asks whether it may shop for you.
2. It searches and reads the cards out of your sight.
3. It tells you what it would take and why. Without a size it asks for one.
4. Before the first Wildberries cart, a window opens where you sign in. It closes by itself, and Kvist does not ask again.
5. It puts the goods into the cart of your account and compares the total with your budget. What was there before stays.
6. The cart opens in your browser; the Wildberries one is in the app on your phone as well. The pickup point, the delivery
   day and the payment are yours.

After you pay, ask "how is my order?": Kvist reads the page of your orders. It does not learn of the payment by itself.

## What works where

| | Wildberries | Ozon |
| --- | --- | --- |
| Linux | one sign-in, then nothing on the screen | a tab of your browser, with the Kvist bridge |
| macOS, BSD | a tab of your browser with the bridge, else a separate window | a tab of your browser, with the Kvist bridge |
| Windows | a separate window | not available |
| Kvist Cloud | one sign-in in a window beside the chat, then nothing on the screen | links instead of a cart |

Both shops check that a real browser is there and turn plain requests away. Kvist does not disguise itself, so it uses what
each shop accepts:

- **Wildberries** accepts a page that is not on the screen. On Linux this takes GTK 3, WebKitGTK 4.1 and their Python bindings
  (`webkit2gtk-4.1` and `python-gobject` in Arch, `gir1.2-webkit2-4.1` and `python3-gi` in Debian and Ubuntu); most desktops have
  them. Without them it works as on macOS.
- **Ozon** accepts only the browser you use yourself: Firefox, Waterfox or LibreWolf with the [Kvist bridge](browser-mcp.md). It
  is set up once, `kvist --browser-bridge install` and a restart of the browser. After that Ozon opens in a tab behind yours.

In **Kvist Cloud** you can also sign in to Wildberries before the first purchase: settings, "Food and shopping", **Connect**. When the cart
is ready, Kvist gives you a link to it: open it in your browser or in the app and pay there. Ozon turns away computers in a data
centre, so there Kvist finds the thing by a web search and sends you links; you put it into the cart yourself.

If Ozon asks to confirm that you are not a robot, Kvist puts that tab in front of you and waits. It does not pass such checks
for you.

## Money and privacy

- Kvist has no tool that pays, and it never asks for a card, a phone number or a code.
- **The Wildberries sign-in** you make in Kvist's window lies in `~/.kvist/plugins/data/marketplace/wb/`, in a folder only your
  user can open. It opens your Wildberries account, goes to Wildberries alone, and the model never sees it. To delete it, ask:
  "forget my Wildberries sign-in".
- In Kvist Cloud that folder is on your machine there. **Disconnect** in the settings deletes it.
- **The Ozon sign-in** stays in your browser. Kvist does not read or copy it.
- The model you use sees what the pages show: the goods, your cart, the delivery place and, if you ask about an order, the
  page of your orders.
- The cart is the real one of your account.

## Limits

- Neither shop has an official interface for this. Kvist reads their pages, so a new design of a site may break something
  until Kvist is updated. Then it says so.
- Wildberries is `wildberries.ru`. Ozon leads to the site of your country by itself.
- Prices and delivery days are for the place chosen in the shop. If it is the wrong city, change it on the shop's page.
- Some prices are only for those who pay with the shop's own card or wallet; the checkout may count another total.
- Kvist cannot tell whether a thing is genuine.
- Goods sold only to adults are not bought for someone Kvist knows to be under 18.
- One Kvist at a time can use the Wildberries sign-in; another one waits until that task ends.
