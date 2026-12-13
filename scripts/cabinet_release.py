"""Offline presentation and acceptance of the assembly viewer. No device access."""

import base64
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import markdown
from playwright.sync_api import expect, sync_playwright

ROOT = Path("build/cabinet")


def renders(browser):
    page = browser.new_page(
        offline=True, viewport={"width": 1280, "height": 930}, device_scale_factor=1.5
    )
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda c: errors.append(c.text[:150]) if c.type == "error" else None)
    page.goto((ROOT / "controller.html").resolve().as_uri())
    expect(page.locator("option")).to_have_count(18, timeout=20000)

    def button(name):
        page.get_by_role("button", name=name, exact=True).click()

    for title, name in [
        ("Внутри", "cabinet"),
        ("Монтаж", "layout"),
        ("Ethernet", "ethernet"),
        ("USB", "usb"),
    ]:
        button(title)
        if name in ("ethernet", "usb"):
            expect(page.locator("#note")).to_contain_text("LAN" if name == "ethernet" else "USB")
        page.screenshot(path=str(ROOT / (name + ".png")))
    page.locator("select").select_option("A1")
    expect(page.locator("#part")).to_contain_text("Pico")
    for control in ["Скрыть метки", "+", "Сброс", "Показать метки"]:
        button(control)
    page.set_viewport_size({"width": 390, "height": 844})
    if page.evaluate("document.documentElement.scrollWidth") > 390 or errors:
        raise RuntimeError(("viewer", errors))
    return page


def guide(page):
    def sections(file):
        parts = Path("docs", file + ".md").read_text().split("\n## ")
        return [parts[0], *["## " + p for p in parts[1:]]]

    def md(*parts):
        return markdown.markdown("\n\n".join(parts), extensions=["tables", "fenced_code"])

    def picture(name):
        data = base64.b64encode((ROOT / (name + ".png")).read_bytes()).decode()
        return '<img src="data:image/png;base64,' + data + '">'

    main, ports, modes, setup, drives, panel = sections("controller")
    intro, order, lead, options, cable = sections("cabinet-01-archive")
    overview = """
    <div class="path">LAN → Мини-ПК <b>или</b> Внешний ПК → USB-B</div>
    <div class="paths"><div><b>H1 · USB 1</b><br>Station E → мосты → купол</div>
    <div><b>H1 · USB 2</b><br>RS-232 → #505 → AudioStar → LX90</div></div>"""
    pages = [
        md(main)
        + picture("cabinet")
        + overview
        + "<p>Откройте <b>controller.html</b> в браузере для осмотра в 3D. Выберите Ethernet или USB, чтобы увидеть положение кабеля. Переключение в модели не управляет реальным оборудованием.</p>",
        md(ports, modes),
        md(setup, panel),
        md(drives),
        md(intro, order),
        md(lead, options, cable),
    ]
    css = """
    @page{size:A4;margin:13mm 14mm}
    *{box-sizing:border-box;-webkit-print-color-adjust:exact;print-color-adjust:exact}
    body{margin:0;font:10pt/1.36 system-ui;color:#153242}
    article{break-after:page}article:last-child{break-after:auto}
    header{display:flex;justify-content:space-between;border-bottom:1pt solid #178172;
      color:#146653;padding-bottom:3mm;font-size:9pt;font-weight:700;letter-spacing:1px}
    h1,h2{font-size:16pt;line-height:1.15;margin:5mm 0 3mm;color:#0e655e}
    h1{font-size:20pt}p,li{margin:2mm 0}
    img{width:100%;border-radius:7px;margin:2mm 0}
    table{border-collapse:collapse;font-size:9.2pt;width:100%;line-height:1.28}
    td,th{padding:1.7mm;border-bottom:1px solid #bdcccf;text-align:left;vertical-align:top}
    td:first-child{min-width:22mm;font-weight:600}th{background:#e2f1ec}
    li{padding-left:1.5mm}ol,ul{padding-left:6mm}
    pre{font-size:8.3pt;padding:3mm;background:#f1f6f7;line-height:1.6}
    code{font-family:Menlo,monospace;overflow-wrap:anywhere;font-size:.91em}
    a{color:#006c8a} .path,.paths{background:#daeee9;padding:2.5mm;text-align:center}
    .paths{display:flex;background:#f1f6f7;justify-content:space-around}
    """
    doc = (
        "<html lang=ru><meta charset=utf-8><title>DDW 01 · Meade LX90</title><style>"
        + css
        + "</style>"
    )
    for i, body in enumerate(pages, 1):
        doc += f"<article><header>DDW &nbsp; / &nbsp; LX90 &nbsp; · &nbsp; СТЕНД<span>0{i} / 06</span></header>{body}</article>"
    page.goto("about:blank")
    page.set_content(doc + "</html>")
    page.emulate_media(media="print")
    page.set_viewport_size({"width": 687, "height": 1024})
    heights = page.locator("article").evaluate_all("els=>els.map(x=>x.offsetHeight)")
    if len(heights) != 6 or max(heights) > 1015:
        raise RuntimeError(f"guide pagination needs review: {heights}")
    page.pdf(path=str(ROOT / "DDW-guide.pdf"), prefer_css_page_size=True, print_background=True)


def package():
    dest = Path("build/DDW-controller.zip")
    files = [
        "controller.html",
        "DDW-guide.pdf",
        "DDW-cabinet.step",
        "panel-review.dxf",
        "panel-holes.csv",
        "wiring.csv",
        "cabinet.png",
        "layout.png",
        "usb.png",
        "ethernet.png",
    ]
    with ZipFile(dest, "w", ZIP_DEFLATED) as z:
        for name in files:
            z.write(ROOT / name, name)
        for name in (
            "examples/cabinet.example.json",
            "examples/site.example.json",
            "docs/controller.md",
            "docs/cabinet-01-archive.md",
        ):
            z.write(name, name)
        for board in ("station", "guard"):
            for name in ("bom.csv", "schematic.pdf", "fit.pdf"):
                z.write(Path("build/delivery", board, name), board + "/" + name)
    with ZipFile(dest) as z:
        if z.testzip() is not None:
            raise RuntimeError("archive verification")
    print(dest, dest.stat().st_size, "bytes")


if __name__ == "__main__":
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--single-process"])
        page = renders(browser)
        guide(page)
        browser.close()
    package()
