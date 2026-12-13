"""Full-size paper check from the same solids as KiCad. Never use as a drill jig."""

import sys
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from hardware.retrofit.carrier import CARDS, GAP, LID, SUPPORTS, TERMINALS, THICK, H, W


def print_gauge(dest, parts):
    fonts = Path("/System/Library/Fonts/Supplemental")
    path = (
        fonts / "Arial.ttf"
        if sys.platform == "darwin"
        else Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    )
    pdfmetrics.registerFont(TTFont("DDW", str(path)))
    c = canvas.Canvas(str(dest), pagesize=A4)
    c.setTitle("DDW F0 / Проверка посадки 1:1")
    c.translate(25 * mm, A4[1] - 47 * mm)
    c.scale(mm, mm)
    ink, teal, rust = "#152f41", "#00665d", "#a5401b"
    c.setLineWidth(0.22)

    def text(x, y, txt, size=3, color=ink, centre=False):
        c.setFillColor(color)
        c.setFont("DDW", size)
        (c.drawCentredString if centre else c.drawString)(x, -y, txt)

    def rect(x, y, w, h, color=ink):
        c.setStrokeColor(color)
        c.rect(x, -y - h, w, h)

    def line(x, y, u, v, color=ink):
        c.setStrokeColor(color)
        c.line(x, -y, u, -v)

    def outline(ref, caption, color=teal):
        x, y, _, xx, yy, z = parts[ref]
        rect(x, y, xx - x, yy - y, color)
        text((x + xx) / 2, (y + yy) / 2 + 1, caption, 2.65, color, True)

    text(
        0,
        -31,
        "DDW    /    MODEL 4                                     F0    •    ПРИМЕРКА    /    1 : 1",
        3.4,
        teal,
    )
    text(0, -20, "Посадка в штатный корпус", 6.6)
    text(
        0, -12, "Печать А4, 100%. Вид спереди. Ввод БП слева, клеммы питания J1 справа внизу.", 3.2
    )
    text(0, -6, "Оранжевые окружности оценены по фото. Не сверлить по этому листу.", 3.2, rust)
    rect(0, 0, W, H)
    for card in CARDS:
        outline(card.ref, card.title)
        for x, y in card.posts:
            c.circle(x, -y, 1.6)
    for ref in ["PS1", "Q0", "Q1", "A1", "A2", "A4", "ENC", "DOCK", "FIELD", "F1", "F2", "F3"]:
        outline(ref, "PS1 · DC/DC" if ref == "PS1" else ref, ink)
    for ref, _, title in TERMINALS:
        outline(ref, ref + " " + title)
    for ref, title in [("RJ", "LAN"), ("USB", "USB"), ("J6", "4P4C")]:
        outline(ref, title, ink)
    for x, y in SUPPORTS:
        c.setStrokeColor(rust)
        c.circle(x, -y, 5)
        line(x - 2, y, x + 2, y, rust)
        line(x, y - 2, x, y + 2, rust)
    # The side is known, the entry height is not. Let the owner mark it on the scale.
    line(-7, 0, -7, H)
    for y in range(0, H + 1):
        tick = 2 if y % 10 == 0 else 1.3 if y % 5 == 0 else 0.6
        line(-7, y, -7 + tick, y)
        if y % 10 == 0:
            text(-11, y + 0.9, str(y), 2.6, ink, True)
    # Keep a second 100 mm reference perpendicular to the horizontal one.
    line(-15, 0, -15, 100, teal)
    for y in (0, 100):
        line(-16, y, -14, y, teal)
    c.saveState()
    c.translate(-17, -50)
    c.rotate(90)
    text(0, 0, "100 мм", 3, teal, True)
    text(-73, 0, "Ввод БП слева", 3, teal, True)
    c.restoreState()
    line(0, 154, 100, 154)
    for x in range(0, 101, 10):
        line(x, 152, x, 156)
    text(105, 155, "100 мм", 3)
    height = max(b[5] for b in parts.values())
    depth = THICK + height + LID
    below = max(-b[2] for b in parts.values()) - THICK
    text(
        0,
        166,
        f"Основание {W} × {H} мм. Проверьте обе шкалы, затем вырежьте по внешней линии.",
        3.1,
    )
    text(
        0, 173, "До вырезания отметьте высоту ввода БП на шкале слева. Примеряйте без питания.", 3.1
    )
    text(0, 184, "Проверить до изготовления", 4.5)
    for i, txt in enumerate(
        [
            "Шаг стоек по X  __________  мм       по Y  __________  мм       резьба  __________",
            f"От торца стойки до крышки  ______  мм. По модели нужно от {depth:.1f} мм с запасом {LID} мм.",
            f"Под платой выступы до {below:.1f} мм. При стойках {GAP} мм остаётся {GAP - below:.1f} мм.",
            "Ввод БП от верха платы ______ мм. Обе жилы до J1 по месту ______ / ______ мм.",
            "Проверьте ход петли ALL STOP, натяжение пары БП, доступ к винтам и защёлкам.",
            "Габариты без вилок и изгибов кабеля. J6 выступает за левый край на 1,5 мм.",
        ]
    ):
        text(0, 192 + i * 6.5, txt, 3.1)
    line(0, 230, 160, 230, teal)
    text(
        0,
        236,
        "Схема размещения. Габариты модулей предварительные. Установка под напряжением запрещена.",
        2.8,
        teal,
    )
    c.showPage()
    c.save()
