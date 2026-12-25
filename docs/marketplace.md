# Shopping on Ozon and Wildberries

Kvist looks for a thing in both shops, compares, puts it into the cart and shows you the cart. You check it, choose the
pickup point and pay. There is no command to learn, just say it:

```text
find an electric kettle up to 2000, compare Ozon and Wildberries
a black cotton T-shirt, size M, two of them, from Wildberries
```

1. The first time, Kvist asks whether it may shop for you.
2. It opens the shop in a tab of your browser, behind the tab you are in, searches and reads the cards.
3. It tells you what it would take and why. Without a size it asks for one.
4. It puts the goods into the cart and compares the total with your budget. What was in the cart before stays there.
5. The cart opens in front of you. The pickup point, the delivery day and the payment are yours.

After you pay, ask "how is my order?": Kvist reads the page of your orders. It does not learn of the payment by itself.

## Which browser

Both shops check that a real browser with a person is there and turn plain requests away. So Kvist works in your own
browser, on the shops' ordinary pages.

- **Firefox, Waterfox, LibreWolf with the [Kvist bridge](browser-mcp.md)** (Linux, macOS, BSD): both shops work, with the
  sign-in you already have there. To connect: `kvist --browser-bridge install`, then restart the browser.
- **Without the bridge, and on Windows**, Kvist opens a separate window of an installed browser, where you sign in once.
  Wildberries works there. Ozon refuses such a window.

If a shop asks to confirm that you are not a robot, Kvist puts that tab in front of you and waits. It does not pass such
checks for you.

## Money and privacy

- Kvist has no tool that pays, and it never asks for a card, a phone number or a code.
- Your sign-in stays in the browser. Kvist does not read or copy the shops' cookies.
- The model you use sees what the pages show: the goods, your cart, the delivery place and, if you ask about an order, the
  page of your orders.
- The cart is your real one, the same as on your phone.

## Limits

- Neither shop has an official interface for this. Kvist reads their pages, so a new design of a site may break something
  until Kvist is updated. Then it says so.
- Wildberries is `wildberries.ru`. Ozon leads to the site of your country by itself.
- Prices and delivery days are for the place chosen in the shop. If it is the wrong city, change it on the shop's page.
- Some prices are only for those who pay with the shop's own card or wallet; the checkout may count another total.
- Kvist cannot tell whether a thing is genuine.
- Goods sold only to adults are not bought for someone Kvist knows to be under 18.
- Not available in Kvist Cloud: the shops open in the browser on your computer.
