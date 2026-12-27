// The first screen's lines, by occupation: what a person with no idea what to ask can press to get a first useful file.
// The phone page speaks the same lines from the same file (cloud/mobile/js/starters.js); a test holds the two together.
// `photo`: the line works from a picture, so pressing it opens the photo picker as well. Square brackets mark what the
// person is expected to replace with their own words.

export const STARTERS = [
  {
    id: "accounting",
    label: { ru: "Бухгалтерия", en: "Accounting" },
    lines: [
      { ru: "Перенеси эти чеки в таблицу Excel: дата, продавец, сумма, итог за месяц", en: "Put these receipts into an Excel table: date, seller, amount, monthly total", photo: true },
      { ru: "Сделай в Excel реестр счетов к оплате: контрагент, сумма, срок оплаты, статус; просроченные выдели красным, внизу итоги", en: "Make an Excel register of bills to pay: supplier, amount, due date, status; highlight overdue ones in red, totals at the bottom", photo: false },
      { ru: "Найди сроки сдачи отчётности для ИП в [Кыргызстане] на январь, со ссылками на официальные источники, и сведи в таблицу-календарь", en: "Find the January filing deadlines for sole traders in [your country], with links to official sources, as a calendar table", photo: false },
    ],
  },
  {
    id: "clinic",
    label: { ru: "Клиника", en: "Clinic" },
    lines: [
      { ru: "Сделай памятку пациенту после удаления зуба: на одну страницу, простыми словами, в Word, чтобы распечатать", en: "Write a one-page aftercare sheet for a patient after a tooth extraction, in plain words, as a Word file to print", photo: false },
      { ru: "Составь в Excel расписание приёма на неделю: [2] врача, [3] кресла, приём по 30 минут, обед с 13 до 14", en: "Make a weekly appointment schedule in Excel: [2] doctors, [3] chairs, 30-minute slots, lunch 1–2 pm", photo: false },
      { ru: "Оформи этот прайс в аккуратный прайс-лист для печати, в Word", en: "Turn this price list into a neat printable price list in Word", photo: true },
    ],
  },
  {
    id: "shop",
    label: { ru: "Магазин", en: "Shop" },
    lines: [
      { ru: "Перенеси эту накладную в таблицу Excel и добавь колонку цены продажи с наценкой [30]%", en: "Put this delivery note into an Excel table and add a sale price column with a [30]% markup", photo: true },
      { ru: "Найди цены на [товар] у 5 магазинов в [ваш город], со ссылками, и сведи в таблицу", en: "Find prices for [product] at 5 shops in [your city], with links, as a table", photo: false },
      { ru: "Напиши описания для [10] товаров по этому списку, для карточек в Instagram: [список]", en: "Write Instagram descriptions for [10] products from this list: [list]", photo: false },
    ],
  },
  {
    id: "study",
    label: { ru: "Учёба", en: "Study" },
    lines: [
      { ru: "Сделай презентацию на [10] слайдов на тему [фотосинтез]: на слайдах коротко, что говорить — в заметках", en: "Make a [10]-slide presentation about [photosynthesis]: few words on the slides, what to say in the notes", photo: false },
      { ru: "Объясни тему [интегралы] простыми словами и составь 10 вопросов с ответами, чтобы проверить себя, в Word", en: "Explain [integrals] in plain words and write 10 questions with answers to test myself, in Word", photo: false },
      { ru: "Составь план подготовки к экзамену по [истории] до [20 января], по дням, в Excel", en: "Make a day-by-day plan to prepare for the [history] exam by [20 January], in Excel", photo: false },
    ],
  },
  {
    id: "business",
    label: { ru: "Бизнес", en: "Business" },
    lines: [
      { ru: "Сравни 5 CRM для небольшой компании: цена, есть ли русский язык, работает ли в [Кыргызстане]. Таблица со ссылками", en: "Compare 5 CRMs for a small company: price, language support, availability in [your country]. Table with links", photo: false },
      { ru: "Сделай в Excel финансовый план [кофейни] на год: аренда, зарплаты, закупки, выручка, когда выйдем в ноль", en: "Make a one-year financial plan for a [coffee shop] in Excel: rent, salaries, supplies, revenue, break-even month", photo: false },
      { ru: "Напиши коммерческое предложение для клиента по моему описанию и оформи в Word: [что продаёте, кому, цена]", en: "Write a sales proposal for a client from my notes and format it in Word: [what you sell, to whom, price]", photo: false },
    ],
  },
  {
    id: "home",
    label: { ru: "Дом", en: "Home" },
    lines: [
      { ru: "Закажи на ужин [плов на двоих], не дороже [1500]", en: "Order dinner: [pilaf for two], up to [1500]", photo: false },
      { ru: "Найди на Wildberries [электрический чайник] до [2000] рублей и положи в корзину", en: "Find [an electric kettle] up to [2000] roubles on Wildberries and put it into the cart", photo: false },
      { ru: "Составь меню на неделю на [троих] и список продуктов, в Word, чтобы распечатать", en: "Plan a week of meals for [three] with a shopping list, as a Word file to print", photo: false },
    ],
  },
];

// The fourth line of each occupation: the strongest one, which needs the person's own file.
export const AFTER_UPLOAD = {
  accounting: { ru: "Сверь эти две выписки и покажи, каких платежей нет в одной из них", en: "Compare these two statements and show which payments are missing from one of them" },
  clinic: { ru: "Из этой выгрузки записей посчитай, сколько пациентов не пришли в декабре, по врачам", en: "From this export of appointments, count how many patients did not show up in December, by doctor" },
  shop: { ru: "Найди в этом остатке товары, которые не продавались 60 дней", en: "Find the items in this stock list that have not sold in 60 days" },
  study: { ru: "Сделай презентацию по этому файлу: [10] слайдов, на слайдах коротко", en: "Make a presentation from this file: [10] slides, few words on them" },
  business: { ru: "Прочитай этот договор и выпиши сроки, штрафы и что мы обязаны сделать", en: "Read this contract and list the deadlines, penalties and what we are obliged to do" },
  home: { ru: "Разбери эти квитанции за квартиру: за что сколько и что выросло", en: "Go through these utility bills: what each part costs and what went up" },
};

/** The part to type over, brackets included: the first [..] of a starter line, else the end. */
export function bracketSpan(text) {
  const start = text.indexOf("[");
  const end = start < 0 ? -1 : text.indexOf("]", start);
  return end < 0 ? [text.length, text.length] : [start, end + 1];
}
