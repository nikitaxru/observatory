"""Isolated bench only. W5500 SPI, RS-232 loopback without handset and two ADC channels."""


def interfaces():
    from time import sleep_ms

    from machine import ADC, UART, Pin, SoftSPI

    cs = Pin(10, Pin.OUT, value=1)
    spi = SoftSPI(baudrate=200000, polarity=0, phase=0, sck=Pin(12), mosi=Pin(11), miso=Pin(13))

    def read(address):
        cs.value(0)
        try:
            spi.write(bytes((0, address, 0)))  # common registers, read, VDM
            return spi.read(1)[0]
        finally:
            cs.value(1)

    try:
        for _ in range(10):
            if read(0x39) != 4:
                raise ValueError("E01 W5500 VERSIONR")
        print("W5500 SPI OK, PHY link:", read(0x2E) & 1)
    finally:
        spi.deinit()

    serial = UART(1, baudrate=9600, tx=17, rx=18, timeout=250, timeout_char=30)
    try:
        sleep_ms(50)
        serial.read()
        for pattern in (b"U\xaa\x00\xff", b"F0-TEST"):
            serial.write(pattern)
            if serial.read(len(pattern)) != pattern:
                raise ValueError("E02 RS loopback")
        print("RS loopback OK")
    finally:
        serial.deinit()
    readings = []
    for channel in (1, 2):
        adc = ADC(Pin(channel), atten=ADC.ATTN_11DB)
        sleep_ms(10)
        value = sum(adc.read_uv() for _ in range(32)) // 32000
        readings.append(value)
        print("ADC", channel, "mV", value, "- compare with meter")
    return readings
