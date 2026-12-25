// The page's words. The Kyrgyz and Uzbek ones are waiting for a native reader.
export const TEXTS = {
  ru: {
    name: "Русский", locale: "ru-RU", minutes: (time) => `${time} мин`, map: "На карте", wrong: "Что-то не так", more: "Добавить к заказу?", to: (dish) => `в «${dish}»`,
    add: "Добавить", take: "Убрать", search: "Другой адрес: улица и дом", bill: "Оплата", dishes: "Блюда", free: "бесплатно", over: "Больше бюджета на",
    fee: { packaging: "Пакет", delivery: "Доставка", service: "Сбор сервиса", other: "Прочее" }, where: "Карту вы выберете на странице Яндекса, она откроется после подтверждения.",
    pay: "Оплатить", confirm: "Подтвердить", cancel: "Отменить", sure: (sum) => `Откроется оплата Яндекса на ${sum}.`, signed: "Заказ собрала Kvist. Оплату проводит Яндекс Еда.",
    refused: { no_delivery: "Ресторан туда не доставляет. Выберите другой адрес.", failed: "Не получилось изменить заказ. Проверьте его и попробуйте ещё раз.", late: "Заказ уже изменился. Проверьте его ещё раз.", last: "Это последнее блюдо. Если заказ не нужен, нажмите «Что-то не так».", nothing: "Ничего не нашлось. Напишите город, улицу и дом." },
    signin: ["Войдите в Яндекс", "Вход открылся в соседней вкладке."], paying: ["Ждём оплату", "Она открылась в соседней вкладке. Эту не закрывайте."],
    ordered: ["Заказ принят", (time) => `Ждать ${time} мин.`], closes: (left) => `Страница закроется через ${left}.`,
    over_: { ordered: ["Заказ принят", "Эту вкладку можно закрыть. О доставке спросите у Kvist."], wrong: ["Вернитесь в Kvist", "Она спросит, что поправить. Корзина сохранилась, ничего не оплачено."], expired: ["Заказ не оформлен", "Ответа долго не было. Попросите Kvist показать заказ ещё раз: цены могли измениться."], failed: ["Оплата не открылась", "Ничего не заказано. Вернитесь в Kvist, она скажет, что случилось."], changing: ["Kvist меняет заказ", "Новая версия появится здесь сама."], lost: ["Kvist закрыта", "Страница больше не обновляется. Корзина в Яндексе сохранилась."] },
  },
  en: {
    name: "English", locale: "en-US", minutes: (time) => `${time} min`, map: "On the map", wrong: "Something is wrong", more: "Add to the order?", to: (dish) => `to “${dish}”`,
    add: "Add", take: "Remove", search: "Another address: street and house", bill: "Payment", dishes: "Dishes", free: "free", over: "Over the budget by",
    fee: { packaging: "Packaging", delivery: "Delivery", service: "Service fee", other: "Other" }, where: "You choose the card on Yandex's page. It opens after you confirm.",
    pay: "Pay", confirm: "Confirm", cancel: "Cancel", sure: (sum) => `Yandex's payment page opens for ${sum}.`, signed: "Kvist put the order together. Yandex Eda takes the payment.",
    refused: { no_delivery: "The restaurant does not deliver there. Choose another address.", failed: "The order could not be changed. Check it and try again.", late: "The order has changed meanwhile. Check it again.", last: "This is the last dish. If you do not want the order, press “Something is wrong”.", nothing: "Nothing was found. Write the city, street and house." },
    signin: ["Sign in to Yandex", "The sign-in opened in the next tab."], paying: ["Waiting for the payment", "It opened in the next tab. Keep this one open."],
    ordered: ["The order is placed", (time) => `${time} min to wait.`], closes: (left) => `This page closes in ${left}.`,
    over_: { ordered: ["The order is placed", "You can close this tab. Ask Kvist about the delivery."], wrong: ["Go back to Kvist", "She will ask what to fix. The cart is kept, nothing is paid."], expired: ["Nothing was ordered", "There was no answer for a long time. Ask Kvist to show the order again: prices may have changed."], failed: ["The payment did not open", "Nothing was ordered. Go back to Kvist to see what happened."], changing: ["Kvist is changing the order", "The new version will appear here by itself."], lost: ["Kvist is closed", "This page no longer updates. The cart at Yandex is kept."] },
  },
  ky: {
    name: "Кыргызча", locale: "ky-KG", minutes: (time) => `${time} мүн`, map: "Картада", wrong: "Бир нерсе туура эмес", more: "Заказга кошосузбу?", to: (dish) => `«${dish}» үчүн`,
    add: "Кошуу", take: "Алып салуу", search: "Башка дарек: көчө жана үй", bill: "Төлөм", dishes: "Тамактар", free: "акысыз", over: "Бюджеттен ашты",
    fee: { packaging: "Пакет", delivery: "Жеткирүү", service: "Сервис акысы", other: "Башка" }, where: "Картаны Яндекстин барагында тандайсыз, ал ырастагандан кийин ачылат.",
    pay: "Төлөө", confirm: "Ырастоо", cancel: "Жокко чыгаруу", sure: (sum) => `Яндексте ${sum} төлөм ачылат.`, signed: "Заказды Kvist чогултту. Төлөмдү Яндекс Еда жүргүзөт.",
    refused: { no_delivery: "Ресторан ал жакка жеткирбейт. Башка дарек тандаңыз.", failed: "Заказды өзгөртүү мүмкүн болгон жок. Текшерип, кайра аракет кылыңыз.", late: "Заказ өзгөрүп калды. Кайра текшериңиз.", last: "Бул акыркы тамак. Заказ керек болбосо, «Бир нерсе туура эмес» баскычын басыңыз.", nothing: "Эч нерсе табылган жок. Шаарды, көчөнү жана үйдү жазыңыз." },
    signin: ["Яндекске кириңиз", "Кирүү кошуна өтмөктө ачылды."], paying: ["Төлөмдү күтүп жатабыз", "Ал кошуна өтмөктө ачылды. Бул баракты жаппаңыз."],
    ordered: ["Заказ кабыл алынды", (time) => `${time} мүн күтүңүз.`], closes: (left) => `Барак ${left} секунддан кийин жабылат.`,
    over_: { ordered: ["Заказ кабыл алынды", "Бул өтмөктү жапсаңыз болот. Жеткирүү тууралуу Kvist'тен сураңыз."], wrong: ["Kvist'ке кайтыңыз", "Ал эмнени оңдоо керектигин сурайт. Себет сакталды, эч нерсе төлөнгөн жок."], expired: ["Заказ берилген жок", "Көпкө жооп болгон жок. Kvist'тен заказды кайра көрсөтүүнү сураныңыз: баалар өзгөрүшү мүмкүн."], failed: ["Төлөм ачылган жок", "Эч нерсе заказ кылынган жок. Kvist'ке кайтыңыз."], changing: ["Kvist заказды өзгөртүп жатат", "Жаңысы бул жерде өзү чыгат."], lost: ["Kvist жабылды", "Барак мындан ары жаңырбайт. Яндекстеги себет сакталды."] },
  },
  uz: {
    name: "O‘zbekcha", locale: "uz-UZ", minutes: (time) => `${time} daq`, map: "Xaritada", wrong: "Nimadir noto‘g‘ri", more: "Buyurtmaga qo‘shasizmi?", to: (dish) => `«${dish}» uchun`,
    add: "Qo‘shish", take: "Olib tashlash", search: "Boshqa manzil: ko‘cha va uy", bill: "To‘lov", dishes: "Taomlar", free: "bepul", over: "Budjetdan oshdi",
    fee: { packaging: "Paket", delivery: "Yetkazib berish", service: "Xizmat haqi", other: "Boshqa" }, where: "Kartani Yandex sahifasida tanlaysiz, u tasdiqlagandan keyin ochiladi.",
    pay: "To‘lash", confirm: "Tasdiqlash", cancel: "Bekor qilish", sure: (sum) => `Yandexda ${sum} to‘lov ochiladi.`, signed: "Buyurtmani Kvist yig‘di. To‘lovni Yandex Eats o‘tkazadi.",
    refused: { no_delivery: "Restoran u yerga yetkazmaydi. Boshqa manzil tanlang.", failed: "Buyurtmani o‘zgartirib bo‘lmadi. Tekshirib, qayta urinib ko‘ring.", late: "Buyurtma o‘zgardi. Qayta tekshiring.", last: "Bu oxirgi taom. Buyurtma kerak bo‘lmasa, «Nimadir noto‘g‘ri» tugmasini bosing.", nothing: "Hech narsa topilmadi. Shahar, ko‘cha va uyni yozing." },
    signin: ["Yandexga kiring", "Kirish yonidagi varaqda ochildi."], paying: ["To‘lovni kutyapmiz", "U yonidagi varaqda ochildi. Bu sahifani yopmang."],
    ordered: ["Buyurtma qabul qilindi", (time) => `${time} daqiqa kuting.`], closes: (left) => `Sahifa ${left} soniyadan keyin yopiladi.`,
    over_: { ordered: ["Buyurtma qabul qilindi", "Bu varaqni yopishingiz mumkin. Yetkazish haqida Kvistdan so‘rang."], wrong: ["Kvistga qayting", "U nimani tuzatish kerakligini so‘raydi. Savat saqlandi, hech narsa to‘lanmadi."], expired: ["Buyurtma berilmadi", "Uzoq vaqt javob bo‘lmadi. Kvistdan buyurtmani yana ko‘rsatishni so‘rang: narxlar o‘zgargan bo‘lishi mumkin."], failed: ["To‘lov ochilmadi", "Hech narsa buyurtma qilinmadi. Kvistga qayting."], changing: ["Kvist buyurtmani o‘zgartiryapti", "Yangisi shu yerda o‘zi paydo bo‘ladi."], lost: ["Kvist yopildi", "Sahifa endi yangilanmaydi. Yandexdagi savat saqlangan."] },
  },
};
export const CURRENCY = { KGS: { ru: "сом", en: "som", ky: "сом", uz: "som" }, UZS: { ru: "сум", en: "sum", ky: "сум", uz: "so‘m" } };
