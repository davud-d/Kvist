# Ordering food

Kvist finds a restaurant, reads its menu, fills the cart and shows you the order. You check it and pay. It works with
Yandex Eda in **Kyrgyzstan** and **Uzbekistan**, from Kvist on your own computer.

## How to order

Say what you want, or type `/food`:

```text
/food plov for two, up to 1500 som
```

1. The first time, Kvist asks to open the order window, and the window asks you to sign in to Yandex. Both happen once: the
   sign-in, the country and the address are remembered. **Go on without signing in** skips it until the payment.
2. The window shows your cart as it fills. Kvist picks a restaurant or offers a few, as you prefer.
3. When the order is ready, the page shows every dish, packaging, delivery, the service fee, the full total and what is
   left of your budget. The address comes from your last order; **Choose another address** offers your saved ones and a search, and
   the total is counted again.
4. **Go to payment at Yandex** opens the payment page. The last button is yours to press.
5. Kvist sees the new order and tells you how long to wait. If you press **Do not order**, you can write what to change.

It works in every Kvist interface: the terminal ones, Kvist Desktop and Pixel, the web page, VS Code, JetBrains and Zed. Where
Kvist cannot start a turn by itself (the web page, Kvist Desktop, JetBrains, Zed, the Classic Legacy terminal), it waits for your answer
without ending the turn; stop the task to call the wait off. From a phone the order window opens on the computer, and you pay there.

## What you need

A browser: Chrome, Edge, Brave, Chromium, Vivaldi, Yandex Browser, Firefox, LibreWolf or Waterfox. Nothing else is
installed. Kvist looks for it on Windows, macOS, Linux, FreeBSD, OpenBSD and NetBSD. If yours is in an unusual place, name it:
`KVIST_FOOD_BROWSER=/path/to/browser`.

## Money and privacy

- Kvist has no tool that pays. It never asks for a card, a phone number or a code.
- The window has its own browser profile in `~/.kvist/plugins/data/food/`, separate from your usual one. The Yandex sign-in
  and your last delivery address stay there: delete that folder to forget them. A snap browser and OpenBSD's packages keep it in the browser's own folder, in
  `kvist-food`.
- While the window is open, it accepts control from programs on this computer. On a computer you share with others, close it
  after ordering.
- After the sign-in Kvist reads your latest orders and saved addresses, to know where to deliver and whether an order went through.
- Yandex sees the searches and the delivery address, as on its site. The model you use sees them too.

## Limits

- Yandex has no official interface for ordering, so Kvist uses the requests of its site. They may stop working when the site
  changes. Then Kvist says so, and you can order in the Yandex Go app.
- Restaurants only, without grocery shops.
- In Kvist Cloud, ordering is not available: your Yandex sign-in would have to live on a server.
- Kvist cannot tell what a menu leaves out. With an allergy, ask the restaurant.
