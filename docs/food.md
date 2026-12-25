# Ordering food

Kvist finds a restaurant or a shop, fills the cart and shows you the order. You check it and pay. It works with Yandex Eda in
**Russia, Kazakhstan, Belarus, Uzbekistan, Kyrgyzstan and Armenia**, from Kvist on your own computer: meals, groceries, drinks, pharmacies, flowers.

## Once: the sign-in

Type `/food`. Kvist asks whether it may order, opens the Yandex sign-in in your browser and waits in a dialog: "Did not open? Press C
to copy the link". The dialog closes by itself once you are in. No model takes part in this. The sign-in, the country and the address
are remembered. **Go on without signing in** puts it off until the payment. `/food` again lets you change the account or the
country, or delete the sign-in. Each country has a sign-in of its own.

## Then: just say it

```text
order a cola and some bread
plov for two, up to 1500 som
```

1. Kvist understands by itself that this is an order. The address comes from your last one.
2. It finds a restaurant or a shop and fills the cart, without a browser window. One order is one place.
3. When the order is ready, its page opens in your browser: dishes with their contents, packaging, delivery, the service fee and
   the full total. There you can change quantities, add what the restaurant offers and choose another address; the total is counted
   again at once.
4. **Pay**, then **Confirm**, opens Yandex's payment page. You choose the card and press the last button there. When the order
   appears in your account, Kvist's page shows it and closes, and Kvist tells you how long to wait.
5. **Something is wrong** takes you back to Kvist: it asks what to fix, the cart is kept.

It works in every Kvist interface: the terminal ones, Kvist Desktop and Pixel, the web page, VS Code, JetBrains and Zed. Where
Kvist cannot start a turn by itself (the web page, Kvist Desktop, JetBrains, Zed, the Classic Legacy terminal), it waits for your
answer without ending the turn; stop the task to call the wait off. From a phone, the pages open on the computer.

## In Kvist Cloud

There is nothing to install and no command to know. Write "order pilaf for two", or press **Connect** in the settings, under
"Food and shopping".

1. Beside the chat, on the phone over it, a window opens with Yandex's own sign-in page. Enter your phone number there, or press
   "QR code" and point the camera of the Yandex app at it. The window closes by itself. Closing it yourself puts the sign-in off
   until the payment.
2. The finished order opens in the same place, with the same page as on a computer.
3. **Pay** opens Yandex's payment page there too. If you close it before paying, you are back at the order.

The window is a browser on your own machine in the cloud. What you type in it passes through the cloud's server on its way
there; it is not stored, logged or shown to the model. A payment that hands you over to your bank's app on the same phone will not
find it from there: choose a card or a QR code. In Russia, Yandex may ask you to press "I'm not a robot" once.

## Which browser

With the [Kvist bridge](browser-mcp.md) in Firefox, Waterfox or LibreWolf, everything opens in the browser you use. After updating
Kvist, run `kvist --browser-bridge install` and restart that browser once: an older bridge cannot hand the sign-in over.

Without the bridge, the order page opens in your usual browser, while the sign-in and the payment open in a separate window of an
installed browser: Chrome, Edge, Brave, Chromium, Vivaldi, Yandex Browser, Firefox, LibreWolf or Waterfox, your default one first.
Another browser cannot hand the sign-in to Kvist. Nothing else is installed. Kvist looks for a browser on Windows, macOS, Linux,
FreeBSD, OpenBSD and NetBSD; name one in an unusual place with `KVIST_FOOD_BROWSER=/path/to/browser`.

## Money and privacy

- Kvist has no tool that pays. It never asks for a card, a phone number or a code.
- **The kept sign-in opens your whole Yandex account**, mail and disk included: Yandex has no separate one for food. It lies in
  `~/.kvist/plugins/data/food/`, in a file only your user can read. Kvist sends it to the site of Yandex Eda and nowhere else, and
  the model never sees it. On a computer you share, or if that is too much, use **Go on without signing in**.
- In Kvist Cloud the sign-in lies on your machine there, not in the cloud's database, and goes with the machine. **Disconnect** in the
  settings deletes it, also when your hours are used up.
- To delete the sign-in and the remembered address, type `/food` and choose it, or ask: "forget my Yandex sign-in". To end it at Yandex too, sign out of all
  devices in your Yandex ID.
- After the sign-in Kvist reads your latest orders and saved addresses, to know where to deliver and whether an order went through.
- Yandex sees the searches and the delivery address, as on its site. The model you use sees them too, and what you order.

## Limits

- Yandex has no official interface for ordering, so Kvist uses the requests of its site. They may stop working when the site
  changes. Then Kvist says so, and you can order in the Yandex Go app.
- Restaurants and shops, but not Yandex's own grocery (Alma Go, Lavka): it works in another way.
- Kvist does not order alcohol, tobacco, vapes or other adult goods for someone she knows to be under 18 (in Uzbekistan and
  Kazakhstan under 21 for alcohol, tobacco and nicotine). She knows it only from what the person told her; she does not check documents.
- Kvist cannot tell what a menu leaves out. With an allergy, ask the restaurant.
