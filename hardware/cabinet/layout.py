"""DDW enclosure. Coordinates in mm from the lower left of the 430 x 550 subpanel."""

from dataclasses import asdict, dataclass
from itertools import combinations

WIDTH, HEIGHT = 430, 550
# KiCad STEP origins are the drawing origins. Z is the seating face of the board.
BOARDS = {
    "A1": ("Station-E", 60, -126.12, 116.84, 71.12, 4.064),
    "A2": ("Guard-C", 72, -142, 67, 82, 4),
}
DRIVES = ("G1", "G2")
G2_SHA = "b7d7b8b48fa46add21103627fc129f2642f9a271d858578e5256e1c687475d61"


@dataclass(frozen=True)
class Item:
    name: str
    x: float
    y: float
    w: float
    h: float
    depth: float
    description: str


# Unless imported from a STEP file, dimensions are *allocated space*, not drill templates.
ITEMS = {
    "PC": Item("Мини-ПК", 22, 404, 145, 120, 62, "Windows 11 Pro · ASCOM Remote · локальный план"),
    "H1": Item("USB-хаб", 204, 478, 116, 40, 28, "Общий вход USB-B на панели · два USB-устройства"),
    "U1": Item("USB → RS-232", 208, 418, 100, 32, 28, "Отдельный COM-порт пульта · кабель #505"),
    "PS": Item("5 В", 367, 419, 17.5, 90, 72, "Mean Well DDR-15G-5 · питание Station E от резерва"),
    "A1": Item(
        "Station E", 23, 265, 116.84, 71.12, 30, "Pico · энкодер · блокировки · контроль тока"
    ),
    "A2": Item("Guard C", 175, 258, 67, 82, 35, "Отключает обе линии измерения на пластинах"),
    "G1": Item(
        "Азимут", 292, 320, 33.02, 20.32, 28, "Pololu G2 18v25 · группа двигателей вращения"
    ),
    "G2": Item(
        "Заслонка", 292, 255, 33.02, 20.32, 28, "Pololu G2 18v25 · через K1 и штатные пластины"
    ),
    "P1": Item("Защита AZ", 352, 305, 52, 52, 60, "Резерв места под защиту и буфер ветви вращения"),
    "P2": Item("Защита SH", 352, 240, 52, 52, 60, "Резерв места под защиту и буфер ветви заслонки"),
    "F": Item(
        "Ввод DC", 22, 93, 71, 89, 95, "Предохранители питания и логики · номиналы после обмера"
    ),
    "S": Item(
        "Блокировка", 109, 93, 48, 89, 115, "Стоп · ключ доступа · ручной взвод · контроль K0"
    ),
    "K0": Item(
        "Общий стоп", 175, 90, 68, 95, 125, "Снимает питание мостов, сохраняет питание логики"
    ),
    "Q": Item("Драйвер K1", 261, 99, 43, 78, 85, "Вход 3,3 В · ключ катушки с подавлением выброса"),
    "K1": Item("Пластины", 326, 90, 72, 95, 125, "Два полюса · NO обратной связи · зеркальный NC"),
    "X1": Item("Датчики", 24, 16, 175, 48, 75, "Энкодер, HOME, концевики, погода, доступ"),
    "X2": Item("Силовые линии", 235, 16, 166, 48, 75, "Вводы DC, двигатели, контакты заслонки"),
}
# Front-panel centres projected on the same origin. Door is a survey envelope.
PORTS = {"LAN": (38, 416), "PC-A": (116, 416), "USB-B": (202, 416), "RS-232": (303, 416)}
RAILS = [(12, 137, 401), (12, 40, 401), (341, 464, 70)]


def holes():
    for ref, (_, _, _, w, h, inset) in BOARDS.items():
        part = ITEMS[ref]
        for x in (inset, w - inset):
            for y in (inset, h - inset):
                yield ref, part.x + x, part.y + y, 3.2
    for ref in DRIVES:
        part = ITEMS[ref]
        for x, y in [(8.255, 2.286), (24.13, 18.034)]:
            yield ref, part.x + x, part.y + y, 2.2
    for i, (x, y, length) in enumerate(RAILS):
        for dx in [8, length - 8]:
            yield f"DIN{i + 1}", x + dx, y, 4.5


def validate():
    for p in ITEMS.values():
        if not (0 < p.x < p.x + p.w < WIDTH and 0 < p.y < p.y + p.h < HEIGHT and p.depth < 140):
            raise ValueError(p)
    for a, b in combinations(ITEMS.values(), 2):
        if a.x < b.x + b.w and b.x < a.x + a.w and a.y < b.y + b.h and b.y < a.y + a.h:
            raise ValueError((a, b))
    for (a, x, y, d), (b, xx, yy, dd) in combinations(holes(), 2):
        if (x - xx) ** 2 + (y - yy) ** 2 < (1 + (d + dd) / 2) ** 2:
            raise ValueError((a, b))
    result = {key: asdict(item) for key, item in ITEMS.items()}
    for key, (name, x, y, *_) in BOARDS.items():
        result[key].update(file=name, origin=[ITEMS[key].x - x, ITEMS[key].y - y, 12])
    return result
