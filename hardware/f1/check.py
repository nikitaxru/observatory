"""Check the F1 electrical contract and BOM against a KiCad XML netlist."""

import argparse
import csv
import re
from pathlib import Path
from xml.etree import ElementTree

# Numbers are physical pin numbers. A dash requires a KiCad no-connect marker.
CONTRACT = {
    "J1": "VIN_FUSED PGND",
    "J2": "VIN_FUSED VM",
    "J3": "ROT_A ROT_B",
    "J4": "PL_A PL_B",
    "J5": "- GND IR_FEED AZA_RAW AZB_RAW AZ_BL_ISO",
    "J10": "AZ_BL_ISO",
    "J6": "GND - AS_TX AS_RX",
    "F1": "VIN_FUSED VIN_LOG_FUSED",
    "D90": "VIN_LOG VIN_LOG_FUSED",
    "F2": "DLED_POS VIN_FUSED",
    "CE1": "VIN_LOG GND",
    "CE2": "VIN_FUSED PGND",
    "CE5": "V5 GND",
    "D1": "ESP_5V V5",
    "D2": "VM PGND",
    "D54": "VIN_FUSED PGND",
    "D89": "V5 GND",
    "U1": "VIN_LOG GND V5_RAW",
    "U51": "WD1_PERM WD1_REF WD1_SENSE GND GND WD1_REF - WD1_SUP",
    "U52": "WD2_PERM WD2_REF WD2_SENSE GND GND WD2_REF - WD2_SUP",
    "Q42": "WD1_GATE WD_SERIES BRIDGE_OE_N",
    "Q45": "WD2_GATE GND WD_SERIES",
    "F6": "VM VM_MAN_FUSED",
    "X1": "VIN_FUSED PGND",
    "X2": "ROT_LOAD_A ROT_LOAD_B",
    "X3": "SHUT_LOAD_A SHUT_LOAD_B",
    "SW25": "ROT_LOAD_A ROT_LOAD_B ROT_A ROT_B ROT_REV_A ROT_REV_B",
    "SW28": "SHUT_LOAD_A SHUT_LOAD_B PL_A PL_B SHUT_REV_A SHUT_REV_B",
    "SW26": "VM_MAN_FUSED PGND ROT_REV_A ROT_REV_B",
    "SW27": "VM_MAN_FUSED PGND SHUT_REV_A SHUT_REV_B",
    "U55": "- ROT_CONNECTED V5 ROT_PRESENT_REF ROT_PRESENT_IN V5 GND AZ_REF AZA_BUF AZ_REF "
    "AZB_BUF GND AZB_LED_K AZA_LED_K",
    "U56": "DIAG_SEL0 TEMP_ROT GND WD1_DIAG V33 V33 WD2_DIAG DIAG_ADC TEMP_SHUT DIAG_SEL1",
    "D801": "AZA_LED_K AZA_LED_A",
    "D802": "AZB_LED_K AZB_LED_A",
    "D900": "V33 ROT_PROBE_SRC ROT_PROBE_SRC",
    "D901": "GND V33 ROT_PRESENT_IN",
    "D902": "WD1_DIAG WD2_DIAG V33",
    "U57": "ROT_FAULT_OR_A GND V33 BTS_FAULT_RAW V33 SH_FAULT_OR_A",
    "C905": "V33 GND",
    "C800": "V5 GND",
    "C900": "ROT_PRESENT_IN GND",
    "C901": "DIAG_ADC GND",
    "C902": "TEMP_ROT GND",
    "C903": "TEMP_SHUT GND",
    "C904": "V33 GND",
    "R804": "V5 AZ_REF",
    "R805": "AZ_REF GND",
    "R809": "ENC_A AZA_BUF",
    "R810": "ENC_B AZB_BUF",
    "R811": "V33 AZA_LED_A",
    "R812": "V33 AZB_LED_A",
    "R900": "ROT_PROBE_SRC ROT_A",
    "R901": "ROT_B PGND",
    "R902": "ROT_B ROT_PRESENT_IN",
    "R903": "ROT_PRESENT_IN GND",
    "R904": "V33 ROT_PRESENT_REF",
    "R905": "ROT_PRESENT_REF GND",
    "R906": "V33 ROT_CONNECTED",
    "R907": "WD1_PERM WD1_DIAG",
    "R908": "WD1_DIAG GND",
    "R909": "WD2_PERM WD2_DIAG",
    "R910": "WD2_DIAG GND",
    "R911": "V33 TEMP_ROT",
    "R912": "NTC_ROT_RETURN GND",
    "R913": "V33 TEMP_SHUT",
    "R914": "NTC_SHUT_RETURN GND",
    "R916": "DIAG_SEL0 GND",
    "R917": "DIAG_SEL1 GND",
    "R918": "BTS_FAULT_RAW BTS_FAULT",
    "R919": "V33 MCP_RST_N",
    "RT1": "TEMP_ROT NTC_ROT_RETURN",
    "RT2": "TEMP_SHUT NTC_SHUT_RETURN",
    "TP30": "MCP_RST_N",
    "TP31": "WD1_DIAG",
    "TP32": "WD2_DIAG",
    "R430": "BRIDGE_OE_N WD_DIAG_MID",
    "R431": "WD_DIAG_MID WD_STOP_33",
    "R432": "WD_STOP_33 GND",
    "R4": "VM VM_ADC",
    "R5": "VM_ADC GND",
    "C2": "VM_ADC GND",
    "D6": "GND V33 VM_ADC",
    "R231": "VIN_LOG FLOG_LED",
    "R232": "VIN_FUSED FMOTOR_LED",
    "R234": "VM FVM_LED",
    "D85": "GND FLOG_LED",
    "D86": "GND FMOTOR_LED",
    "D88": "GND FVM_LED",
    "R8": "V5 GND",
    "R12": "V5 GND",
    "R9": "WDI WDI_MID",
    "R11": "WDI_MID WDI_BUF_IN",
    "R10": "WDI GND",
    "R16": "WDI_BUF_IN GND",
    "U15": "BRIDGE_OE_N ROT_RPWM_IN ROT_RPWM_DRV BRIDGE_OE_N ROT_LPWM_IN ROT_LPWM_DRV "
    "GND ROT_EN ROT_EN_IN BRIDGE_OE_N - GND V5 V5",
    "U16": "BRIDGE_OE_N SH_RPWM_IN SH_RPWM_DRV BRIDGE_OE_N SH_LPWM_IN SH_LPWM_DRV GND WDI_5V "
    "WDI_BUF_IN GND SH_EN SH_EN_IN BRIDGE_OE_N V5",
    "U30": {
        4: "PL_ADC",
        5: "DIAG_ADC",
        6: "WD_STOP_33",
        7: "I2C_SDA",
        8: "SH_EN_CMD",
        9: "ROT_LPWM",
        10: "UART_TX",
        11: "UART_RX",
        12: "SH_I_ADC",
        15: "I2C_SCL",
        16: "SPI_CS",
        17: "SPI_MOSI",
        18: "SPI_SCK",
        19: "SPI_MISO",
        20: "W5500_RST_N",
        21: "ESP_5V",
        26: "ROT_I_ADC",
        27: "VM_ADC",
        28: "SH_RPWM",
        29: "SH_LPWM",
        30: "ENC_B",
        31: "ENC_A",
        32: "PL_PROBE",
        38: "WDI",
        39: "ROT_EN_CMD",
        40: "ROT_RPWM",
    },
    "U31": "P1A PUMP_P P1B P2A P2B PUMP_N - GND - GND UART_TX UART_RX AS_RX AS_TX GND V33",
    "U32": "GND GND SPI_MOSI SPI_SCK SPI_CS - GND V33 V33 - W5500_RST_N SPI_MISO",
    "R81": "V33 W5500_RST_N",
    "C39": "W5500_RST_N GND",
    "R60": "V33 PL_A",
    "R61": "PL_B PL_B_RETURN",
    "R75": "PL_B_RETURN GND",
    "R62": "PL_A PL_ADC",
    "R63": "V33 GND",
    "R64": "V5 IR_FEED",
    "R65": "V33 ENC_A",
    "R66": "AZA_RAW ENC_A",
    "R67": "V33 ENC_B",
    "R68": "AZB_RAW ENC_B",
    "R71": "PL_A GND",
    "R72": "PL_PROBE PL_A",
    "R73": "V33 PL_B",
    "R74": "PL_PROBE GND",
    "C21": "PL_ADC GND",
    "C22": "ENC_A GND",
    "C23": "ENC_B GND",
    "D30": "GND V33 PL_ADC",
    "D82": "GND V33 PL_PROBE",
    "D32": "GND V33 ENC_A",
    "D34": "GND V33 ENC_B",
}
# Supply fuse and electrically represented parts of the external panel.
OFF_BOARD = frozenset({"F2", "F6", "SW25", "SW26", "SW27", "SW28", "X1", "X2", "X3"})
LINKS = {"JP1": ("V5_RAW", "V5")}
CONTRACT.update(
    {
        "TP25": "ROT_IS",
        "TP27": "SH_IS",
        "TP29": "I2C_INT_N",
        **{ref: " ".join(nets) for ref, nets in LINKS.items()},
        **{
            f"TP{pin}": net
            for pin, net in enumerate(
                (
                    "VIN_LOG",
                    "V5",
                    "V33",
                    "GND",
                    "WDI",
                    "BRIDGE_OE_N",
                    "VM_ADC",
                    "ENC_A",
                    "ENC_B",
                    "ROT_RPWM_DRV",
                    "ROT_LPWM_DRV",
                    "ROT_EN",
                    "SH_RPWM_DRV",
                    "SH_LPWM_DRV",
                    "SH_EN",
                ),
                10,
            )
        },
    }
)
DDW_DIRECTIONS = ("CW", "CCW", "OPEN", "CLOSE")
CONTRACT.update(
    {
        "J7": "HC_KEY_CLOSE GND HC_B5 HC_KEY_CW HC_KEY_CCW HC_KEY_OPEN",
        "J8": "VIN_LOG USER1_OC USER2_OC USER3_OC USER4_OC",
        "J9": "HC_B5 EXT_CLOSE GND",
        "U33": "USER1_CMD USER2_CMD USER3_CMD USER4_CMD BUZZ_CMD PILOT_CMD GND GND "
        "VIN_LOG - PILOT_OC BUZZ_OC USER4_OC USER3_OC USER2_OC USER1_OC",
        "BZ1": "V5 BUZZ_OC",
        "D322": "V5 BUZZ_OC",
        "U34": "USER1_CMD USER2_CMD USER3_CMD USER4_CMD PILOT_CMD BUZZ_CMD ROT_CONNECTED DIAG_SEL1 "
        "V33 GND - I2C_SCL I2C_SDA - GND GND GND MCP_RST_N - I2C_INT_N "
        "HC_CW_SENSE HC_CCW_SENSE HC_OPEN_SENSE HC_CLOSE_SENSE UNI_N EXT_CLOSE_N BTS_FAULT DIAG_SEL0",
        "U54": "V33 ROT_FAULT_DRV SH_FAULT_DRV SH_IS_1V GND ROT_IS_1V",
        "C557": "V33 GND",
        "R332": "V33 I2C_SDA",
        "R333": "V33 I2C_SCL",
        "R334": "V33 I2C_INT_N",
        "C303": "V33 GND",
        "TP3": "PILOT_OC",
        "R309": "HC_B5 UNI_N",
        "R310": "V33 UNI_N",
        "R311": "EXT_CLOSE EXT_CLOSE_N",
        "R312": "V33 EXT_CLOSE_N",
        "R319": "VIN_LOG HC_B5",
        "D304": "GND V33 UNI_N",
        "D305": "GND V33 EXT_CLOSE_N",
        "C301": "UNI_N GND",
        "C302": "EXT_CLOSE_N GND",
    }
)
PWM_DRIVE = ("ROT_RPWM_DRV", "ROT_LPWM_DRV", "SH_RPWM_DRV", "SH_LPWM_DRV")
HAND_FILTERS = tuple(
    (
        f"HC_KEY_{name}",
        f"HC_{name}_SENSE",
        f"R{301 + 2 * i}",
        f"R{302 + 2 * i}",
        f"D{300 + i}",
        f"C{304 + i}",
    )
    for i, name in enumerate(DDW_DIRECTIONS)
) + (
    ("HC_B5", "UNI_N", "R309", "R310", "D304", "C301"),
    ("EXT_CLOSE", "EXT_CLOSE_N", "R311", "R312", "D305", "C302"),
)
for raw, sense, series, pull, clamp, cap in HAND_FILTERS:
    CONTRACT[series] = f"{raw} {sense}"
    CONTRACT[pull] = f"V33 {sense}"
    CONTRACT[clamp] = f"GND V33 {sense}"
    CONTRACT[cap] = f"{sense} GND"

for i, command in enumerate(("USER1", "USER2", "USER3", "USER4", "BUZZ", "PILOT")):
    CONTRACT[f"R{313 + i}"] = f"{command}_CMD GND"

PLATE_PARTS = ("R60", "R61", "R62", "R63", "R71", "R72", "R73", "R74", "R75", "C21", "D30", "D82")
VALUES = {
    "R8": "220 Ω / 0.25 W",
    "R12": "220 Ω / 0.25 W",
    "R9": "22 kΩ",
    "R11": "22 kΩ",
    "R10": "100 kΩ",
    "R60": "47 kΩ / 1%",
    "R61": "2.2 kΩ / 1% / 0.5 W",
    "R75": "2.2 kΩ / 1% / 0.5 W",
    "R62": "100 kΩ / 1%",
    "R63": "100 Ω / 0.25 W",
    "R71": "10 kΩ / 1%",
    "R72": "22 kΩ / 1%",
    "R73": "13.3 kΩ / 1%",
    "R74": "100 kΩ",
    "C21": "100 nF",
    "D30": "BAT54S",
    "D82": "BAT54S",
    "D901": "BAV199",
    "U15": "SN74HCT125D",
    "U16": "SN74HCT125D",
    "CE1": "220 µF / 35 V",
    "CE2": "2200 µF / 35 V",
    "C39": "100 nF",
    "D2": "SMDJ15A",
    "D54": "SMCJ16A",
    "F1": "ВПБ6-10В 2 А · 5×20",
    "R5": "10 kΩ / 1%",
    "R231": "2.87 kΩ / 1%",
    "D89": "1.5SMC6.8A",
    "R64": "220 Ω / 0.25 W",
    "R66": "2.2 kΩ / 1%",
    "R68": "2.2 kΩ / 1%",
    "R65": "68 kΩ / 1%",
    "R67": "68 kΩ / 1%",
    "D32": "BAS70-04",
    "D34": "BAS70-04",
    "C22": "1 nF",
    "C23": "1 nF",
}
CONTRACT["NT1"] = "PGND GND"
for axis, offset, bridge, a, b in (
    ("ROT", 0, 10, "ROT_A", "ROT_B"),
    ("SH", 100, 20, "PL_A", "PL_B"),
):
    for half, ref, out in (("R", bridge, axis + "_R_OUT"), ("L", bridge + 2, b)):
        CONTRACT[f"U{ref}"] = (
            f"PGND {axis}_{half}PWM_IN_BTS {axis}_INH {out} {axis}_{half}_SR {axis}_IS VM {out}"
        )
        VALUES[f"U{ref}"] = "BTS7960B"
    CONTRACT[f"U{bridge + 1}"] = (
        f"{axis}_R_OUT {axis}_R_OUT {a} {a} GND {axis}_ACS_CF {axis}_I_RAW V5"
    )
    VALUES[f"U{bridge + 1}"] = "ACS712ELCTR-20A-T"
    for number, suffix, value in (
        (22, "LPWM_IN_BTS", "4.7"),
        (23, "RPWM_IN_BTS", "4.7"),
        (24, "INH", "3.0"),
    ):
        CONTRACT[f"R{number + offset}"] = f"{axis}_{suffix} GND"
        VALUES[f"R{number + offset}"] = f"{value} kΩ / 1%"
    for i, half in enumerate(("R", "L"), 1):
        CONTRACT[f"R{600 + offset + i}"] = f"{axis}_{half}PWM_DRV {axis}_{half}PWM_IN_BTS"
        CONTRACT[f"R{610 + offset + i}"] = f"{axis}_{half}_SR PGND"
        CONTRACT[f"C{600 + offset + i}"] = "VM PGND"
        VALUES[f"R{600 + offset + i}"] = "1 kΩ"
        VALUES[f"R{610 + offset + i}"] = "0 Ω"
        VALUES[f"C{600 + offset + i}"] = "470 nF"
    CONTRACT[f"CE{510 + bridge}"] = "VM PGND"
    CONTRACT[f"R{550 + bridge}"] = f"{axis}_EN {axis}_INH"
    CONTRACT[f"R{551 + bridge}"] = f"{axis}_IS PGND"
    CONTRACT[f"C{530 + bridge}"] = f"{axis}_ACS_CF GND"
    CONTRACT[f"C{531 + bridge}"] = "V5 GND"
    VALUES[f"R{550 + bridge}"] = "330 Ω"
    VALUES[f"R{551 + bridge}"] = "1 kΩ"
    VALUES[f"CE{510 + bridge}"] = "220 µF / 35 V"
    VALUES[f"C{530 + bridge}"] = "1 nF"
    VALUES[f"C{531 + bridge}"] = "100 nF"
    CONTRACT[f"R{26 + offset}"] = f"{axis}_I_RAW {axis}_I_ADC"
    CONTRACT[f"R{27 + offset}"] = CONTRACT[f"C{13 + offset}"] = f"{axis}_I_ADC GND"
    VALUES[f"R{26 + offset}"] = "10 kΩ / 1%"
    VALUES[f"R{27 + offset}"] = "13.3 kΩ / 1%"
    VALUES[f"C{13 + offset}"] = "10 nF"
for number, name in enumerate(
    ("ROT_RPWM", "ROT_LPWM", "SH_RPWM", "SH_LPWM", "ROT_EN", "SH_EN"), 40
):
    CONTRACT[f"R{number}"] = f"{name + '_CMD' if name.endswith('_EN') else name} {name}_IN"
    VALUES[f"R{number}"] = "22 kΩ"
    CONTRACT[f"R{number + 10}"] = f"{name}_IN GND"
    VALUES[f"R{number + 10}"] = "100 kΩ"

for _, _, series, pull, clamp, cap in HAND_FILTERS:
    VALUES.update({series: "22 kΩ / 1%", pull: "150 kΩ / 1%", clamp: "BAT54S", cap: "10 nF"})
for axis, axis_digit in (("ROT", 56), ("SH", 57)):
    for suffix, pins, value in (
        (2, f"{axis}_IS {axis}_IS_1V", "18.2 kΩ / 1%"),
        (3, f"{axis}_IS_1V GND", "10 kΩ / 1%"),
        (4, f"{axis}_FAULT_DRV {axis}_FAULT_OR_A", "4.7 kΩ / 1%"),
    ):
        ref = f"R{axis_digit}{suffix}"
        CONTRACT[ref] = pins
        VALUES[ref] = value
VALUES.update(
    {
        "R319": "1 kΩ / 1% / 0.5 W",
        "U34": "MCP23017-E/SO",
        "U54": "TLV4062DBVR",
        "C557": "100 nF",
        "U33": "ULN2003ADR",
        "BZ1": "RUICHI HCM1205X",
    }
)

ADC1_PINS = {
    4: ("PL_ADC", 4),
    5: ("DIAG_ADC", 5),
    12: ("SH_I_ADC", 8),
    26: ("ROT_I_ADC", 1),
    27: ("VM_ADC", 2),
}
RESERVED_GPIO_PINS = {36: 0, 13: 3, 42: 19, 41: 20, 35: 35, 34: 36, 33: 37, 37: 45, 14: 46}
LOGIC_PREFIXES = ("74HC", "74HCT", "SN74", "CD74")
CHANNELS = {
    # Supply pin, then (output pin, input pins) for each channel.
    "SN74HCT125D": (14, ((3, (1, 2)), (6, (4, 5)), (8, (9, 10)), (11, (12, 13)))),
    "LM2903BIDR": (8, ((1, (2, 3)), (7, (5, 6)))),
    "TLV1704AIPWR": (3, ((2, (4, 5)), (1, (6, 7)), (14, (8, 9)), (13, (10, 11)))),
    "TLV4062DBVR": (1, ((2, (6,)), (3, (4,)))),
    "SN74LVC1G97DBVR": (5, ((4, (1, 3, 6)),)),
}
# LM2903B has no positive input clamp to VCC. Only these reviewed V5
# dividers may feed an input with its package supply off. TI SNOAA35F §6.7.
WD_UNUSED_BIAS = {("U51", 6): ("R408", "R409"), ("U52", 6): ("R423", "R424")}


def netlist(path: Path) -> tuple[dict[tuple[str, str], str], dict[str, tuple[str, str]]]:
    tree = ElementTree.parse(path)
    sheets = tree.findall("./design/sheet")
    if len(sheets) != 9 or any(s.findtext("title_block/rev") != "8" for s in sheets):
        raise ValueError("expected F1 hierarchy with eight subsheets")
    nodes: dict[tuple[str, str], str] = {}
    reserved = set()
    adc_pins = set()
    for net in tree.findall("./nets/net"):
        name = net.attrib["name"]
        for node in net.findall("node"):
            key = node.attrib["ref"], node.attrib["pin"]
            if key in nodes:
                raise ValueError(f"pin listed twice: {key}")
            nodes[key] = name
            if key[0] == "U34":
                physical = int(key[1])
                port = (
                    f"GPA{physical - 21}"
                    if 21 <= physical <= 28
                    else f"GPB{physical - 1}"
                    if physical <= 8
                    else None
                )
                if port and node.get("pinfunction", "").removesuffix(f"_{physical}") != port:
                    raise ValueError(
                        f"U34.{physical}: expected physical {port}, found {node.get('pinfunction')}"
                    )
                if physical in (8, 28) and "output" not in node.get("pintype", ""):
                    raise ValueError(
                        f"U34.{physical}: expected selector address on an output-only pin"
                    )
            if key[0] == "U30":
                pin = int(key[1])
                function = re.match(r"GPIO(\d+)(?:_|$)", node.get("pinfunction", ""))
                gpio = int(function[1]) if function else None
                if pin in ADC1_PINS:
                    adc_net, adc_gpio = ADC1_PINS[pin]
                    if (
                        gpio != adc_gpio
                        or name.rsplit("/", 1)[-1] != adc_net
                        or not 1 <= gpio <= 10
                    ):
                        raise ValueError(f"U30.{pin}: expected ADC1 GPIO{adc_gpio} on {adc_net}")
                    adc_pins.add(pin)
                if pin in RESERVED_GPIO_PINS:
                    if gpio != RESERVED_GPIO_PINS[pin]:
                        raise ValueError(f"U30.{pin}: unexpected reserved GPIO pin mapping")
                    reserved.add(pin)
                if gpio in RESERVED_GPIO_PINS.values():
                    if (
                        not name.startswith("unconnected-(")
                        or len(net.findall("node")) != 1
                        or "no_connect" not in node.get("pintype", "")
                    ):
                        raise ValueError(f"U30.{pin}: GPIO{gpio} is reserved, got {name}")
    if reserved != RESERVED_GPIO_PINS.keys():
        raise ValueError("missing no-connect marker or pin on a reserved ESP32 GPIO")
    if adc_pins != ADC1_PINS.keys():
        raise ValueError("missing ADC1 measurement input")
    items = {
        c.attrib["ref"]: (c.findtext("value", ""), c.findtext("footprint", ""))
        for c in tree.findall("./components/comp")
        if not c.attrib["ref"].startswith("#")
    }
    return nodes, items


def check_links(nodes):
    """Simulations exercise the populated assembly with both test links fitted."""
    for ref, nets in LINKS.items():
        actual = tuple(nodes.get((ref, str(pin))) for pin in (1, 2))
        if actual != nets:
            raise ValueError(f"{ref}: expected link across {nets}, found {actual}")


def check_unused_inputs(nodes, items):
    """An idle channel must never be hard-fed from a different power domain."""

    def net(ref, pin):
        return nodes[ref, str(pin)]

    packages = unused = fixed = 0
    for ref, (value, _) in items.items():
        if value not in CHANNELS:
            continue
        packages += 1
        supply, channels = CHANNELS[value]
        rail = net(ref, supply)
        for output, inputs in channels:
            idle = net(ref, output).startswith("unconnected-(")
            for pin in inputs:
                if not idle and (ref, pin) not in {("U16", 10), ("U57", 3)}:
                    continue
                unused += idle
                fixed += not idle
                bias = net(ref, pin)
                if bias in ("GND", rail):
                    continue
                divider = WD_UNUSED_BIAS.get((ref, pin))
                if value == "LM2903BIDR" and divider:
                    top, bottom = divider
                    actual = {key for key, name in nodes.items() if name == bias}
                    if (
                        items[top][0] == "40.2 kΩ"
                        and items[bottom][0] == "10 kΩ"
                        and net(top, 1) == "V5"
                        and net(bottom, 2) == "GND"
                        and actual == {(top, "2"), (bottom, "1"), (ref, "2"), (ref, str(pin))}
                    ):
                        continue
                raise ValueError(f"{ref}.{pin}: idle/fixed input on {bias} with package on {rail}")
    if (packages, unused, fixed) != (7, 8, 2):
        raise ValueError("comparator/buffer channel inventory changed; review input supply domains")
    print(
        f"Power domains: {packages} comparator/buffer packages, {unused} unused and {fixed} fixed inputs"
    )


def check_smd_pinout(nodes, items):
    """Verify that the package audit matches every physical pin in the netlist."""
    packages = ("Package_SO:", "Package_TO_SOT_SMD:", "Diode_SMD:", "LED_SMD:")
    expected = {
        (ref, pin)
        for ref, pin in nodes
        if ref in items and (items[ref][1].startswith(packages) or ref == "U56")
    }
    seen = set()
    with (
        Path(__file__).with_name("smd-pinout.csv").open(encoding="utf-8-sig", newline="") as stream
    ):
        for row in csv.DictReader(stream, delimiter=";"):
            ref, pin = key = row["Позиция"], row["Номер вывода"]
            if key not in expected or key in seen:
                raise ValueError(f"package audit has an unexpected or duplicate pin: {key}")
            actual = nodes[key].rsplit("/", 1)[-1]
            actual = "NC" if actual.startswith("unconnected-") else actual
            if (row["Деталь"], row["Корпус / посадка"]) != items[ref] or row["Цепь"] != actual:
                raise ValueError(f"package audit disagrees with the native netlist: {ref}.{pin}")
            if not row["Источник"].startswith("https://"):
                raise ValueError(f"missing datasheet link for {ref}.{pin}")
            seen.add(key)
    if seen != expected:
        raise ValueError(f"unreviewed physical package pins: {sorted(expected - seen)}")
    return len(seen)


def check(path: Path) -> None:
    nodes, items = netlist(path)
    check_links(nodes)
    check_unused_inputs(nodes, items)
    logic = {ref for ref, (value, _) in items.items() if value.startswith(LOGIC_PREFIXES)}
    if logic != {"U15", "U16", "U57"}:
        raise ValueError(f"expected three logic packages, found {sorted(logic)}")
    forbidden = {
        "Q0",
        "U2",
        "U6",
        "U7",
        "U8",
        "U9",
        "U13",
        "U14",
        "SW1",
        "F3",
        "F4",
        "F5",
        "SW2",
        "SW3",
        "R82",
        "U40",
        "JP3",
        "J11",
        "J12",
        "J13",
        "J14",
        "J15",
        "J16",
        "J17",
    }
    forbidden |= {
        "J18",
        "J19",
        "J20",
        "K25",
        "Q46",
        "JP2",
        "U35",
        "R300",
        "R320",
        "R321",
        "R330",
        "R331",
        "R335",
        *(f"Q{i}" for i in range(30, 35)),
        *(f"D{i}" for i in range(306, 320)),
        *(f"R{i}" for i in (*range(322, 330), *range(336, 344))),
    }
    if forbidden & items.keys():
        raise ValueError(f"retired parts remain: {sorted(forbidden & items.keys())}")

    count = 0
    net_names: dict[str, str] = {}
    for ref, mapping in CONTRACT.items():
        expected = dict(enumerate(mapping.split(), 1)) if isinstance(mapping, str) else mapping
        for pin, want in expected.items():
            raw = nodes.get((ref, str(pin)), "")
            actual = "-" if raw.startswith("unconnected-(") else raw.rsplit("/", 1)[-1]
            if actual != want:
                raise ValueError(f"{ref}.{pin}: {raw or 'missing'}, expected {want}")
            if want != "-" and net_names.setdefault(want, raw) != raw:
                raise ValueError(f"{ref}.{pin}: isolated copy of {want} on another sheet")
            count += 1

    exclusive_rails = {
        "V5_RAW": {("U1", "3"), ("JP1", "1")},
        "DLED_POS": {("F2", "1")},
        "VIN_LOG_FUSED": {("F1", "2"), ("D90", "2")},
        "VIN_LOG": {
            ("D90", "1"),
            ("R410", "1"),
            ("R425", "1"),
            ("J8", "1"),
            ("U33", "9"),
            ("R231", "1"),
            ("U1", "1"),
            ("CE1", "1"),
            ("R319", "1"),
            ("TP10", "1"),
        },
        "VIN_FUSED": {
            ("F2", "2"),
            ("CE2", "1"),
            ("J1", "1"),
            ("J2", "1"),
            ("D54", "1"),
            ("R232", "1"),
            ("F1", "1"),
            ("X1", "1"),
        },
        "VM": {
            ("J2", "2"),
            ("D2", "1"),
            ("CE520", "1"),
            ("CE530", "1"),
            ("U10", "7"),
            ("U12", "7"),
            ("U20", "7"),
            ("U22", "7"),
            ("C601", "1"),
            ("C602", "1"),
            ("C701", "1"),
            ("C702", "1"),
            ("R234", "1"),
            ("R4", "1"),
            ("F6", "1"),
        },
        "ROT_IS": {("U10", "6"), ("U12", "6"), ("R561", "1"), ("R562", "1"), ("TP25", "1")},
        "SH_IS": {("U20", "6"), ("U22", "6"), ("R571", "1"), ("R572", "1"), ("TP27", "1")},
    }
    for rail, expected in exclusive_rails.items():
        actual = {pin for pin, name in nodes.items() if name == rail and not pin[0].startswith("#")}
        if actual != expected:
            raise ValueError(f"unexpected load or feed of {rail}: {sorted(actual)}")
    plate_return = nodes[("R61", "2")]
    if {pin for pin, net in nodes.items() if net == plate_return} != {("R61", "2"), ("R75", "1")}:
        raise ValueError("unexpected connection between the two plate bias resistors")
    az_bl = nodes[("J5", "6")]
    if {pin for pin, net in nodes.items() if net == az_bl} != {("J5", "6"), ("J10", "1")}:
        raise ValueError("AZ BL must stop at the isolated terminal")

    for axis, driver, pin, pad, tp in (
        ("ROT", "U15", "8", "R560", "TP21"),
        ("SH", "U16", "11", "R570", "TP24"),
    ):
        net = f"{axis}_EN"
        members = {key for key, name in nodes.items() if name == net}
        if members != {(driver, pin), (pad, "1"), (tp, "1")}:
            raise ValueError(f"unexpected drive nets on {net}: {members}")
    for net, buffer, buffer_pin, pad, probe in zip(
        PWM_DRIVE,
        ("U15", "U15", "U16", "U16"),
        ("3", "6", "3", "6"),
        ("R601", "R602", "R701", "R702"),
        ("TP19", "TP20", "TP22", "TP23"),
        strict=True,
    ):
        members = {key for key, name in nodes.items() if name == net}
        if members != {(buffer, buffer_pin), (pad, "1"), (probe, "1")}:
            raise ValueError(f"unexpected drive nets on {net}: {members}")
    grounds = [
        ref
        for ref, (_, footprint) in items.items()
        if "Star" in footprint
        and any(name == "GND" for (position, _), name in nodes.items() if position == ref)
        and any(name == "PGND" for (position, _), name in nodes.items() if position == ref)
    ]
    if grounds != ["NT1"]:
        raise ValueError(f"expected a single ground tie: {grounds}")
    components = ElementTree.parse(path).findall("./components/comp")
    dnp = {item.get("ref") for item in components if item.find("property[@name='dnp']") is not None}
    if dnp != {"R319"}:
        raise ValueError(f"unexpected population status: {sorted(dnp)}")
    off_board = {
        item.get("ref")
        for item in components
        if item.find("property[@name='exclude_from_board']") is not None
        and not item.get("ref", "").startswith("#")
    }
    if off_board != OFF_BOARD:
        raise ValueError(f"unexpected harness positions: {sorted(off_board ^ OFF_BOARD)}")
    missing = {
        ref for ref, (_, footprint) in items.items() if ref not in off_board and not footprint
    }
    if missing:
        raise ValueError(f"on-board symbols missing footprints: {sorted(missing)}")
    for ref, value in VALUES.items():
        if items[ref][0] != value:
            raise ValueError(f"{ref}: unexpected value for the modeled circuit")

    with Path(__file__).with_name("bom.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream, delimiter=";"))
    expanded = {}
    selected = {}
    external = {}
    for row in rows:
        refs = row["Позиция"].split()
        if len(refs) != int(row["Кол-во"]):
            raise ValueError(f"incorrect BOM quantity: {refs}")
        for ref in refs:
            if ref in expanded or ref in external:
                raise ValueError(f"duplicate BOM position: {ref}")
            if row["Лист"] == "external":
                external[ref] = row["Номинал"], row["Статус"], row["Посадочное место"]
                continue
            expanded[ref] = row["Номинал"], row["Посадочное место"]
            if row["Статус"] != "По схеме":
                selected[ref] = row["Статус"]
    if expanded != items:
        changed = {
            ref for ref in expanded.keys() | items.keys() if expanded.get(ref) != items.get(ref)
        }
        raise ValueError(f"KiCad/BOM mismatch: {sorted(changed)}")
    if external != {
        "SW1": ("ALL STOP · DC ≥20 А", "Наличие подтверждается", ""),
    }:
        raise ValueError(f"unexpected external BOM positions: {external}")
    if any(
        selected.get(ref) != status
        for ref, status in {
            "F2": "Подбор",
            "D2": "Наличие проверить",
            "U54": "Наличие проверить",
        }.items()
    ):
        raise ValueError(f"unexpected open BOM positions: {selected}")
    with (
        Path(__file__)
        .with_name("smd-sourcing.csv")
        .open(encoding="utf-8-sig", newline="") as stream
    ):
        sourcing = list(csv.DictReader(stream, delimiter=";"))
    sourced = set()
    for row in sourcing:
        refs = row["Позиции"].split()
        if len(refs) != int(row["Кол-во"]) or sourced.intersection(refs):
            raise ValueError(f"SMD sourcing quantities or duplicate references: {refs}")
        for ref in refs:
            value, footprint = items[ref]
            if (
                value != row["Номинал"]
                or footprint.split(":")[1] != row["Корпус / посадочное место"]
            ):
                raise ValueError(f"{ref}: source selection differs from the KiCad part")
        sourced.update(refs)
    if sourced.intersection(off_board):
        raise ValueError("the SMD replacement list includes harness parts")
    pinout_count = check_smd_pinout(nodes, items)
    print(
        f"F1: {count} pins checked, {len(logic)} logic packages, {len(rows)} BOM lines, "
        f"{len(items)} schematic positions, {len(external)} external, {len(sourced)} SMD rows expanded, "
        f"{pinout_count} audited package pins"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xml", type=Path)
    check(parser.parse_args().xml)
