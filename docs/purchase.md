# Что купить для проверки контроллера DDW · M1

Москва, 13 декабря 2026 года. Проверены карточки, заказов и резервов нет. Это один низковольтный стенд для [проверки схемы](modules.md). Если деталь есть, повторно покупать её не нужно.

Сохраняем штатный синий корпус DDW, БП Technical Innovations, двигатели, концевики, энкодер и проводку. Пользуемся имеющимися Windows-сервером, локальной сетью и AudioStar. Для проверки RS-232 здесь нужна только ответная часть разъёма и петля. Отдельный компьютер, маршрутизатор, пульт, шкаф, USB-хаб и блок питания для купола в смету не входят.

## 1. Детали стенда

Цены в последнем столбце за нужное количество. Для «Амперкота» указан остаток на Таганке, для «Амперки» — на складе. Наличие изделия не гарантирует совпадение ревизии.

| Купить | Нужно | Наличие и условие | ₽ |
|---|---:|---|---:|
| [SN74HC08N · Амперка](https://amperka.ru/product/chip-sn74hc08n) | 4 | Более 50, DIP-14 | 320 |
| [SN74HC00N · Амперка](https://amperka.ru/product/chip-sn74hc00n) | 1 | Более 10, DIP-14 | 80 |
| [74HC74N · Радио-ТМБ](https://www.radio-tmb.ru/katalog/radiodetali/mikroskhemy/74hc74n-dip14-k1564tm2) | 2 | Продавец в Тамбове пишет «в наличии». Количество и отправка в Москву не подтверждены. Из двух основных магазинов точного предложения нет. Только HC, DIP-14 | 50 |
| [LM393N · Амперкот](https://amperkot.ru/msk/catalog/mikroshema_lm393n__dip8_dvoynoy_malomoschnyiy_komparator-39778170.html) | 2 | 33, DIP-8. Артикул 39778170. Сходный [LM393P](https://amperkot.ru/msk/catalog/mikroshema_lm393p__dip8_dvoynoy_komparator-25202890.html) в резерве | 12 |
| [100 нФ · Амперка](https://amperka.ru/product/capacitor-ceramic-100n) | 11 | Более 10 упаковок, две по 10 шт. Подогнать шаг 2,54 мм | 180 |
| [Плата 90 × 150 мм · Амперкот](https://amperkot.ru/msk/catalog/pcb_maketnaya_plata_dlya_payki_dvustoronnyaya_9x15sm-23875058.html) | 1 | 101. Для L нужно 26 × 40 отдельных площадок | 140 |
| [Плата 80 × 120 мм · Амперкот](https://amperkot.ru/msk/catalog/pcb_maketnaya_plata_dlya_payki_dvustoronnyaya_8x12sm-23870638.html) | 2 | 148. Для AZ и SH нужно по 26 × 20 отдельных площадок. Одна заготовка на обе платы допустима, если хватает места под пропил и поля | 160 |
| [PLS-40 · Амперкот](https://amperkot.ru/msk/catalog/lineyka_shtyirevaya_40_pin_254mm_pls40__4sht-23813280.html) | 1 комплект | 180 комплектов по 4 линейки, для L, AZ и SH нужно 34 контакта. Можно соединить проводами | 16 |

Итого по этим строкам **958 ₽**. Для первого опыта L ONLY достаточно L, одной отладочной платы с кабелем, резисторов, семи конденсаторов и сигнальных перемычек. Лабораторный источник и измерительные приборы в стоимость не включены.

## 2. Модули с проверкой перед покупкой

| Купить | Нужно | Наличие и что сверить | ₽ |
|---|---:|---|---:|
| [WeAct ESP32-S3 N8R8 · Амперкот](https://amperkot.ru/msk/catalog/plata_razrabotchika_weact_esp32s3_n8r8_esp32s3devkitc1-40123550.html) | 1 | 17. Нужны RGB на GPIO48 и свободные 38, 42, 47. Модуль без USB и гребёнок не подходит. [DevKit в Амперке](https://amperka.ru/product/esp32-s3-devkitc-1) отсутствует | 990 |
| [W5500 RC5 · Амперкот](https://amperkot.ru/msk/catalog/w5500_modul_ethernet_tcp_ip_wiz820io_rc5-24513384.html) | 1 | 144. **До фото чипа отложить.** В заголовке также указан [WIZ820io с W5200](https://docs.wiznet.io/Product/Modules/Ethernet-Module/wiz820io). Нужны W5500, 3,3 В, RJ45 и схема сброса. [Другая плата W5500](https://amperkot.ru/msk/catalog/plata_setevaya_ethernet_w5500_spi-24346551.html) отсутствует | 460 |
| [MAX3232 · Амперкот](https://amperkot.ru/msk/catalog/modul_konverter_interfeysov_ttlrs232_na_max3232-38900461.html) | 1 | 117. Нужен готовый преобразователь TTL ↔ RS-232, проверенный при 3,3 В. Сверить стороны TX/RX | 35 |
| [Гнездо 4P4C · Амперкот](https://amperkot.ru/msk/catalog/razem_telefonnyiy_rj11_dlya_montazha_na_platu_4p4c-39951358.html) | 1 | 41. Проверить габариты, ориентацию и нумерацию. На стенде установить отдельно на проводах. Вилка для петли отдельно | 10 |

Всего по двум таблицам **2 453 ₽**. Если нет беспаечной макетки, с ней получится **3 043 ₽**. В расчёте есть позиции, требующие проверки. Резисторы, расходники и доставка оплачиваются отдельно.

| Если нет своей | Нужно | Наличие | ₽ |
|---|---:|---|---:|
| [BB830 · Амперка](https://amperka.ru/product/breadboard) | 1 | Более 10. Только для проверки сигналов | 590 |

## 3. Резисторы и монтажные материалы

Для трёх макеток и тестера нужны выводные резисторы 0,25 Вт, допуск 1%. В таблице магазинов ниже перечислены варианты для отбора мультиметром. В «Амперке» у проверенных номиналов допуск 5%, в «Амперкоте» допуск в карточке не подтверждён. Не считать их гарантированными 1%. Обычные 5% достаточно использовать для двух временных подтяжек L ONLY.

| Номинал | Нужно, шт. | Амперкот · по 10 шт. | Амперка · по 10 шт. |
|---|---:|---|---|
| 1 кОм | 20, из них 16 на BB830 | [Нет в наличии](https://amperkot.ru/msk/catalog/rezistor_1k__10_sht_1_4w-23963732.html) | [60 ₽](https://amperka.ru/product/resistor-1k) |
| 10 кОм | 20 и 2 временных | [15 ₽, 119 уп.](https://amperkot.ru/msk/catalog/rezistor_10k__10_sht_1_4w-23814550.html) | [60 ₽](https://amperka.ru/product/resistor-10k) |
| 2,2 кОм | 2 | [18 ₽, 39 уп.](https://amperkot.ru/msk/catalog/rezistor_22k__10_sht_1_4w-24145184.html) | [60 ₽](https://amperka.ru/product/resistor-2k2) |
| 47 кОм | 2 | [18 ₽, 279 уп.](https://amperkot.ru/msk/catalog/rezistor_47k__10_sht_1_4w-39171381.html) | [60 ₽](https://amperka.ru/product/resistor-47k) |
| 51 кОм | 2 | [18 ₽, 1 уп.](https://amperkot.ru/msk/catalog/rezistor_51k__10_sht_1_4w-39171382.html) | [60 ₽](https://amperka.ru/product/resistor-51k) |

[Комплект 1% из 30 номиналов на Маркете](https://market.yandex.ru/card/nabor-rezistorov-600-sht-30-znacheniy-1-soprotivleniye-metallicheskoy-plenki-komponenty-14-vt-10-om-1-mom/6055304058) содержит все пять нужных номиналов по описанию. Проверить количество каждого. При 20 шт. на номинал ещё два временных по 10 кОм взять отдельно либо использовать два из AZ до её пайки. Альтернативы — [1 кОм](https://market.yandex.ru/card/025-vt-1-kom--1-metalloplenochnyy-rezistor/103101173841) и [10 кОм](https://market.yandex.ru/card/025-vt-10-kom--1-metalloplenochnyy-rezistor/103100825897).

Проверить в запасах USB-кабель с данными, патч-корд, изолированный монтажный провод, ответные контакты, две перемычки B6–B7 и вилку 4P4C с коротким хвостом для петли. Стоимость резисторов, расходников и доставки не учтена.

## 4. Запасные предложения

На маркетплейсах найдены карточки. Остаток и доставку по адресу в Москве подтвердить не удалось. На Wildberries подходящие позиции с проверяемой ревизией не подтверждены.

| Позиция | Ozon | Яндекс Маркет |
|---|---|---|
| Ethernet | [W5500](https://www.ozon.ru/product/setevoy-modul-ethernet-w5500-tsr-ip-ethernet-dlya-arduino-plata-rasshireniya-3119662937/) | [W5500](https://market.yandex.ru/card/modul-lan-ethernet-w5500/101392762882) |
| RS-232 | [MAX3232](https://www.ozon.ru/product/modul-max3232-rs232-ttl-2823876979/) | [MAX3232](https://market.yandex.ru/card/modul-preobrazovatelya-rs232-v-ttl-estardyn-max3232/5570518776) |
| Логика и развязка питания | — | [HC08](https://market.yandex.ru/card/sn74hc08n-mikroskhema-dip-14-texas/5979031673), [HC00](https://market.yandex.ru/card/mikroskhema-74hc00-n/4593736775), [100 нФ, 2,54 мм](https://market.yandex.ru/card/kondensatory-100-nf-50-sht-keramicheskiye-x7r-mnogosloynyye-rabocheye-napryazheniye-50-v-rasstoyaniye-mezhdu-vyvodami-254-mm/5813787356) |

## Для установки в купол

Покупку силовых компонентов отложить. Для допуска F0 нужны реальные измерения DIRECT, пуска и торможения обеих групп, проверка аварийного останова, контактов заслонки и проводки. Только после этого можно выбрать мосты, K0, K1, клеммы, защиту, шунты и преобразователь. [Pololu #2994](https://www.pololu.com/product/2994) пока кандидат. [IBT-2 на Ozon](https://www.ozon.ru/product/dvoynoy-drayver-shagovogo-dvigatelya-postoyannogo-toka-bts7960-43a-pwm-vysokomoshchnyy-modul-3124473594/) без переработки интерфейса и испытаний его не заменяет.

В M1 нет обязательной покупки INA240. Артикул Ozon со скриншота не виден. У [СМДХ](https://smdx.ru/ina240-a1) похожий модуль по 590 ₽, четыре в Санкт-Петербурге. У [Voltiq](https://voltiq.ru/shop/ina240-current-detection-module/) нет в наличии. Совместимость по REF не установлена. Такой модуль с R100 для силового канала F0 не подходит. Наличие всего комплекта HCS, INA240A1D и TLV9022D для окончательной проверки F0 в двух основных магазинах не подтверждено.
