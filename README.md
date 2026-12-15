# DDW · Meade LX90 AudioStar

Для синего корпуса Technical Innovations Model 4 проектируется **один контроллер F0**. На столе подключаем имитаторы и эквиваленты нагрузки, в обсерватории меняем только внешние соединения. Та же сборка остаётся в корпусе. Сейчас доступна механическая примерка без питания.

[Монтаж и этапы приёмки](docs/bench.md) · [Реестр компонентов F0](hardware/retrofit/components.csv) · [Закупка F0 и B1](docs/procurement.md) · [Схема F0](hardware/retrofit/retrofit.kicad_pro) · [Электрика DDW](docs/retrofit.md) · [Крепление и размеры](docs/ddw-fit.md) · [Сеть и GPIO](docs/lan.md)

**У F0 ещё нет производственных файлов и допуска к пуску.** Ведомости и программы M1/M2 для этой сборки не применять.

### Как посмотреть сборку F0 после клонирования

Нужны uv, Make, KiCad 10 с библиотеками 3D-моделей и доступ в интернет для загрузки зависимостей и модели Pololu. В репозитории хранятся исходники. Команды ниже создают локальные файлы в `build/`. Пример для Mac с локальной обёрткой `dev-gate`.

```sh
dev-gate make setup
dev-gate make cabinet-setup
dev-gate make retrofit-fit KICAD_CLI=/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli
```

На отдельной машине сборки без `dev-gate` используйте те же цели Make. Если `kicad-cli` доступен через PATH, параметр `KICAD_CLI` можно опустить. Для других путей к моделям задайте `KICAD10_3DMODEL_DIR`. В Linux для шаблона нужен DejaVu Sans.

Откройте `build/retrofit/bench/index.html` в браузере или `build/retrofit/4p4c/DDW-F0.kicad_pro` в KiCad. Рядом с 3D-моделью находятся `DDW-F0-fit.pdf` для примерки в масштабе 1:1 и `DDW-F0.step` для проверки габаритов.

### Где править исходники F0

| Что изменить | Исходник в Git | Что создаёт `make retrofit-bench` |
|---|---|---|
| Номиналы, позиционные обозначения, электрические связи | [Проект KiCad](hardware/retrofit/retrofit.kicad_pro) | Схема `retrofit.pdf`, таблица связей `schematic.csv` и монтажные карты |
| Артикулы, состояние выбора, ссылки и условия закупки | [Реестр](hardware/retrofit/components.csv) | `components.csv` со значениями KiCad. Сборка сверяет позиции реестра со схемой |
| Порядок работ | [Инструкция](docs/bench.md) | `bench.html` |
| Критерии приёмки | [Исходный протокол F0](hardware/retrofit/acceptance.csv) | `protocol.csv` и таблица протокола на монтажной карте |

Реестр включает альтернативы для одной и той же позиции. Статус «По схеме» описывает текущий проект. Колонка «Ожидаемые значения KiCad» связывает артикул со схемой. При расхождении сборка останавливается. Статусы «Кандидат», «Подбор» и «Требует переразводки» указывают, какие позиции остаются открытыми. Строки с `@` описывают комплектующие и оснастку вне схемы. Цены датированы. Состав экземпляра и результаты приёмки храните в отдельной локальной копии протокола.

## Предыдущие конструкции и стендовые программы

[Архитектура](docs/architecture.md) · [LX90 и AudioStar](docs/audiostar.md) · [Station E](hardware/station/station.kicad_pro) · [Guard C](hardware/guard/guard.kicad_pro) · [Разбор электроники](docs/electronics.md) · [Самопроверка](docs/assembly.md) · [Приёмка](docs/commissioning.md)

Для старых стендов сохранены [инструкция M1](docs/archive/retrofit/modules.md), [инструкция M2](docs/archive/retrofit/motors.md) и [их ведомость](docs/archive/retrofit/purchase.md). Выгрузку этих стендов создаёт `dev-gate make retrofit-legacy`.

### Прежний шкаф 01 со встроенным компьютером

[Ethernet и USB](docs/controller.md) · [Архив варианта 01](docs/cabinet-01-archive.md) · [Профиль двух COM-портов](examples/cabinet.example.json) · [Компоновка](hardware/cabinet/layout.py) · [Жгуты](hardware/cabinet/wiring.py)

Пульт остаётся на HBX монтировки. На малый порт AudioStar подключается #505. Пульт и Pico видит один выбранный компьютер через общий хаб. В режиме Ethernet им служит встроенный мини-ПК, в режиме USB — внешний. Перестановка кабеля допустима только после штатной остановки. Для инвентаризации на Windows выполните `python -m host.cabinet` в окружении проекта. Профиль добавляется в локальный `site.json` под ключом `cabinet`.

После `make kit` из следующего раздела один раз выполните `dev-gate make cabinet-setup`, затем `dev-gate make cabinet`. Нужны uv с Python 3.12 для отдельного окружения САПР и доступ к GitHub/CDN пакетных менеджеров на этапе установки. Просмотрщик `build/cabinet/controller.html` открывается локально. В `build/DDW-controller.zip` находятся STEP, DXF для примерки, таблица подключений, документация и обе схемы. Для пересборки после изменения печатных плат обновите `make boards`.

### Платы и макет предыдущей версии Station E

[Заказ прототипов](docs/fabrication.md) · [Сравнение с платой Германа](docs/comparison.md) · [Макет четырёх входов](docs/breadboard.html) · [Программа для макета](examples/breadboard.py)

Для печатных плат нужны настроенное окружение ниже и KiCad 10 с библиотекой 3D-моделей. Если путь нестандартный, задайте `KICAD10_3DMODEL_DIR`. Для автономного просмотра нужен Node.js только на этапе сборки.

```sh
npm ci --prefix scripts/viewer --ignore-scripts
dev-gate make kit
```

Откройте `build/delivery/boards.html` в браузере. Общий комплект сохранён в `build/DDW-prototypes.zip`. Фабрике нужны только два отдельных архива с `bare` в названии. Команда `dev-gate make boards` экспортирует платы без Node.js. После правки только интерфейса можно повторить `dev-gate make viewer`. Сборка не отправляет файлы на фабрику.

## Запуск без оборудования

Нужны Git, Make, uv, KiCad 10 CLI со стандартными библиотеками символов и корпусов, ngspice и Mosquitto с поддержкой MQTT 5. Python 3.13 и зависимости указаны в [pyproject.toml](pyproject.toml) и [uv.lock](uv.lock). Если `kicad-cli` вне PATH, задайте `KICAD_CLI` полным путём к нему.

```sh
make setup
dev-gate make verify
dev-gate make demo
```

В этой рабочей среде полные сборки и тесты запускаются через dev-gate. На отдельном сервере проверки без этой обёртки доступны цели Makefile. Команды не открывают реальные устройства.

| Что проверить | Где смотреть |
|---|---|
| Тесты и компиляция MicroPython | `build/tests.log`, `build/mpy/` |
| Слежение за M1 и проход через север | `build/tracking.html`, `build/tracking.csv`, `build/north.csv` |
| [Самопроверка при включении](docs/assembly.md#при-каждом-включении), проскальзывание и восстановление | `build/startup.csv`, `build/wheel-slip.csv`, `build/recovery.csv` |
| [Аварийный перезапуск](docs/program.md#если-процесс-наблюдений-прервался) и [служба Linux](examples/observatory.service) | `build/interruption.json` |
| Две виртуальные ночи | `build/alpaca.json`, `build/audiostar.json` |
| [Отключение измерителя J8](docs/electronics.md#подключение-guard-c) | `build/guard/schematic.pdf`, `build/guard/layout.pdf`, `build/guard/bom.csv`, `build/handover.csv`, `build/coast.csv`, `build/window.csv`, `build/common.csv` |
| [Приёмка Guard C до и после включения](docs/assembly.md#проверка-guard-c) | `build/guard/copper.csv`, `build/guard/joints.csv`, `build/guard/bridges.csv`, `build/guard/inspection.csv`, `build/guard/faults.csv` |
| Четыре листа схемы, карта монтажа и комплектовка | `build/schematic.pdf`, `build/layout.pdf`, `build/bom.csv` |
| Оснастка и приёмка | `build/fixture.pdf`, `build/station.d356`, `build/factory/copper.csv`, `build/factory/joints.csv`, `build/factory/bridges.csv`, `build/factory/inspection.csv`, `build/factory/simulation.json`, `build/factory/faults.csv` |
| [Проверка после пайки всех 1 830 пар цепей Station E](docs/assembly.md#проверка-всех-пар-цепей-station-e) | `build/factory/bridges-all.csv` для приёмки с `--all-nets` |
| ERC, DRC, паритет, 256 комбинаций логики и ngspice | `build/erc.txt`, `build/drc.txt`, `build/power.txt`, `build/encoder.txt`, `build/current.txt`, `build/mod1.csv`, `build/slider.csv`, вывод `make hardware` |

Для [выполнения MicroPython на виртуальном RP2040](docs/rp2040.md) нужен также Node.js. Один раз запустить `dev-gate make pico-setup`, затем `dev-gate make pico`. Отчёт об обмене по USB, работе АЦП, прерываниях и восстановлении после сброса находится в `build/rp2040/result.json`.

Отдельная проверка через [официальный клиент ASCOM ConformU](docs/integration.md#проверка-conformu) запускается командой `dev-gate make conform` с установленным ConformU. Итог находится в `build/conform/summary.json`.

## Исходники

- [hardware/station](hardware/station/station.kicad_sch) содержит редактируемую схему, [плату](hardware/station/station.kicad_pcb) и локальные библиотеки. Проверка работает с копией проекта. [Модели цепей](hardware/spice/mod1.cir) хранятся отдельно.
- [firmware](firmware/main.py) управляет входами и приводами через RP2040. [Калибровка](firmware/sitecfg.example.py) по умолчанию отключает запуск на объекте.
- [factory](factory/__main__.py) проверяет комплектовку и монтаж на изолированном стенде. Для эмулятора запустите `dev-gate make assembly`. [Сверка четырёх файлов измерений](docs/assembly.md#единая-проверка-до-подачи-питания) доступна до подключения к USB.
- [host](host/__main__.py) работает в одном из четырёх режимов. [Подключение ASCOM, Stellarium и MQTT](docs/integration.md) описывает `dome` и `follow`. Для [одного сеанса](examples/plan.json) и [расписания](docs/program.md) нужен явный `--plan`.
- [sim](sim/demo.py) содержит модели оборудования. [tests](tests/test_control.py) проверяет поведение, [scripts](scripts/check_hardware.py) проверяет проект и экспортирует результаты.
- `build/` целиком воспроизводится. Конфигурация площадки, журналы и FITS из `observations/` остаются локальными.

## Работа на объекте со Station E

До подключения плат можно [проверить метеостанцию](docs/integration.md#проверка-метеостанции-без-приводов) командой `.venv/bin/python -m host.weather --site site.json`. Достаточно указать настройки MQTT и погодные пороги.

Rev E проверяет наличие питания J1 через GP15, даже когда Pico работает от USB. Для полной приёмки установить сервисные прошивки e2. Начать с [проверки D1 без USB на плате](docs/assembly.md#проверка-d1-без-подпитки-от-usb), затем проверить [фильтр J8](docs/assembly.md#переходный-процесс-на-j8). [Стендовая проверка](docs/assembly.md#стендовый-прогон) требует второго Pico и управляемого ключа питания J1 на оснастке. [Самопроверка при включении](docs/assembly.md#при-каждом-включении) выполняется без оснастки.

Подключение пластин к J8 требует [проверки Guard C](docs/assembly.md#проверка-guard-c) и [коммутации с K1](docs/commissioning.md#переключение-измерителя). До подключения приводов [проверить пульт по ASCOM](docs/audiostar.md), [проверить оба сигнала колеса](docs/commissioning.md#сбор-данных-до-настройки-вращения) и [измерить зону пластин](docs/commissioning.md#штатные-пластины). Наличие независимых INDEX, OPEN и CLOSED для управления приводами ещё нужно установить. [Проверка смещения и калибровка](docs/calibration.md) опирается на проход HOME. Между проходами общее проскальзывание колеса может остаться незамеченным.

В базовой комплектации J10, R34, R35 и C16 пропускаются. [Дополнительные метки](docs/night.md) и камера отключены. [Сравнение вариантов позиционирования](docs/position-comparison.html) открывается локально в браузере. [Возврат после watchdog](docs/recovery.md) требует отдельного допуска.
