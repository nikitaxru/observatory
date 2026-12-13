# DDW · Meade LX90 AudioStar

Контроллер купола, синхронизация щели с телескопом и программа наблюдений по погоде. **Station E и Guard C для стенда.** Нужна проверка штатных разъёмов, датчиков, силовой части и зазоров. До приёмки подключать приводы и оставлять установку без присмотра нельзя.

[Архитектура](docs/architecture.md) · [LX90 и AudioStar](docs/audiostar.md) · [Station E](hardware/station/station.kicad_pro) · [Guard C](hardware/guard/guard.kicad_pro) · [Разбор электроники](docs/electronics.md) · [Самопроверка и качество сборки](docs/assembly.md) · [Приёмка на месте](docs/commissioning.md)

## Контроллер в сборе

**[DDW-F0 для штатного синего корпуса](docs/retrofit.md)** заменяет центральную плату. Питание от DIRECT существующего блока Technical Innovations. На основании размещены три съёмных модуля. Два управляют приводами, третий объединяет ESP32-S3, Ethernet, USB-C и [гнездо 4P4C для AudioStar](docs/retrofit.md#audiostar-и-j6). Windows-сервер остаётся отдельно.

**[M2 · Два моста, измерение тока и испытания с моторами](docs/motors.md)** · [Схема M2 в KiCad](hardware/retrofit/motors/motors.kicad_pro)

Открыть `build/retrofit/motors/index.html`. Для обновления из исходников выполнить `dev-gate make retrofit-bench`. M2 рассчитан только на два настольных N20 с балластами.

[Что купить для стенда](docs/purchase.md) · [Схема стенда M1](docs/modules.md) · [Сборка и проверка макета F0](docs/bench.md) · [Проект KiCad](hardware/retrofit/retrofit.kicad_pro) · [Сеть и GPIO](docs/lan.md) · [Проверка блокировок](hardware/retrofit/check.py) · [Обмер и крепления](docs/ddw-fit.md) · [Модель для примерки](hardware/retrofit/assembly.py)

В F0 готовы функциональная схема, схемы логики и измерения тока и 3D-макет. Разводки, допуска к установке и прошивки ESP32 пока нет. Старый шкаф и заводские архивы Station E относятся к другой версии.

### Прежний шкаф 01 со встроенным компьютером

[Ethernet и USB](docs/controller.md) · [Архив варианта 01](docs/cabinet-01-archive.md) · [Профиль двух COM-портов](examples/cabinet.example.json) · [Компоновка](hardware/cabinet/layout.py) · [Жгуты](hardware/cabinet/wiring.py)

Пульт остаётся на HBX монтировки. На малый порт AudioStar подключается #505. Пульт и Pico видит один выбранный компьютер через общий хаб. В режиме Ethernet им служит встроенный мини-ПК, в режиме USB — внешний. Перестановка кабеля допустима только после штатной остановки. Для инвентаризации на Windows выполните `python -m host.cabinet` в окружении проекта. Профиль добавляется в локальный `site.json` под ключом `cabinet`.

После `make kit` из следующего раздела один раз выполните `dev-gate make cabinet-setup`, затем `dev-gate make cabinet`. Нужны uv с Python 3.12 для отдельного окружения САПР и доступ к GitHub/CDN пакетных менеджеров на этапе установки. Просмотрщик `build/cabinet/controller.html` открывается локально. В `build/DDW-controller.zip` находятся STEP, DXF для примерки, таблица подключений, документация и обе схемы. Для пересборки после изменения печатных плат обновите `make boards`.

## Платы и макет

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

## С чего начать на объекте

До подключения плат можно [проверить метеостанцию](docs/integration.md#проверка-метеостанции-без-приводов) командой `.venv/bin/python -m host.weather --site site.json`. Достаточно указать настройки MQTT и погодные пороги.

Rev E проверяет наличие питания J1 через GP15, даже когда Pico работает от USB. Для полной приёмки установить сервисные прошивки e2. Начать с [проверки D1 без USB на плате](docs/assembly.md#проверка-d1-без-подпитки-от-usb), затем проверить [фильтр J8](docs/assembly.md#переходный-процесс-на-j8). [Стендовая проверка](docs/assembly.md#стендовый-прогон) требует второго Pico и управляемого ключа питания J1 на оснастке. [Самопроверка при включении](docs/assembly.md#при-каждом-включении) выполняется без оснастки.

Подключение пластин к J8 требует [проверки Guard C](docs/assembly.md#проверка-guard-c) и [коммутации с K1](docs/commissioning.md#переключение-измерителя). До подключения приводов [проверить пульт по ASCOM](docs/audiostar.md), [проверить оба сигнала колеса](docs/commissioning.md#сбор-данных-до-настройки-вращения) и [измерить зону пластин](docs/commissioning.md#штатные-пластины). Наличие независимых INDEX, OPEN и CLOSED для управления приводами ещё нужно установить. [Проверка смещения и калибровка](docs/calibration.md) опирается на проход HOME. Между проходами общее проскальзывание колеса может остаться незамеченным.

В базовой комплектации J10, R34, R35 и C16 пропускаются. [Дополнительные метки](docs/night.md) и камера отключены. [Сравнение вариантов позиционирования](docs/position-comparison.html) открывается локально в браузере. [Возврат после watchdog](docs/recovery.md) требует отдельного допуска.
