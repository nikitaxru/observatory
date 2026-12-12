// Drive the actual Cortex-M0+ firmware through emulated peripherals only.
import assert from "node:assert/strict";
import { readFileSync, readSync, writeSync } from "node:fs";
import { ConsoleLogger, GPIOPinState, LogLevel, Simulator, USBCDC } from "../../build/rp2040/package/dist/esm/index.js";

const [, , image, role, initial] = process.argv;
const start = JSON.parse(initial);
const sim = new Simulator();
const { clock, rp2040: chip } = sim;
chip.logger = new ConsoleLogger(LogLevel.Error);
const rom = readFileSync("build/rp2040/b1.bin");
chip.loadBootrom(new Uint32Array(rom.buffer, rom.byteOffset, rom.length / 4));
const uf2 = readFileSync("build/rp2040/pico.uf2");
for (let i = 0; i < uf2.length; i += 512) {
  const block = uf2.subarray(i, i + 512);
  const offset = block.readUInt32LE(12) - 0x10000000;
  const length = block.readUInt32LE(16);
  assert(offset >= 0 && length === 256 && offset + length <= 0xa0000);
  chip.flash.set(block.subarray(32, 32 + length), offset);
}
chip.flash.set(readFileSync(image), 0xa0000);

const usb = new USBCDC(chip.usbCtrl);
const watchdog = chip.peripherals[0x40058];
// rp2040js sets an edge flag on every setInputValue call. Only deliver
// actual transitions, even when the 1 ms plant clock reuses a level.
const input = (pin, high) => {
  const pad = chip.gpio[pin];
  if (pad.rawInputValue !== Boolean(high)) pad.setInputValue(Boolean(high));
};
const high = (pin) => chip.gpio[pin].value === GPIOPinState.High;
const adc = (ch, mv) => { chip.adc.channelValues[ch] = Math.round(mv * 4095 / 3300); };
const after = (ms, fn) => clock.createAlarm(fn).schedule(ms * 1e6);
const now = () => clock.micros / 1000;
const report = (msg) => writeSync(1, JSON.stringify(msg) + "\n");

let angle = start.angle ?? 0, position = start.position ?? 0;
let maxGap = 0, lastSample = 0, lastChannel = -1, samples = 0;
// G2 CS is inactive during the low part of each PWM period. Sample the
// simulated pin at ADC acquisition, independently of the 1 ms plant clock.
const current = { periods: 0, missed: 0, active: 0, low: 0 };
let onAt = 0, hits = 0, monitoring = false, conversions = 0, fault = "";
chip.gpio[16].addListener(() => {
  if (high(16)) onAt = clock.micros;
});
const convert = chip.adc.onADCRead;
let probeStep = false;
let startupAt = null, transitionAt = null, gapAt = null, selectedAt = null;
chip.adc.onADCRead = (channel) => {
  if (channel === 2 && start.startupCase) {
    // Force one burst to land inside the RC transition. Relative timing
    // starts with the first ADC poll, independent of USB and ROM boot time.
    startupAt ??= now();
    if (samples < 18) adc(2, 926);
    else if (samples === 18 || start.startupCase === "unlocked") {
      transitionAt ??= now();
      adc(2, 805);
    }
    if (gapAt === null && now() - startupAt >= 410 && start.startupCase !== "unlocked") {
      // The digital inputs have already been read for this iteration.
      const index = start.startupCase === "index";
      const pin = index ? 2 : 10;
      assert(!high(18) && !high(19));
      fault = index ? "index_drop" : "aux_rise";
      gapAt = now();
      input(pin, !index);
      after(1, () => {
        fault = "";
        input(pin, index);
      });
    }
  }
  if (channel === 2 && probeStep && high(14)) {
    const age = Math.max(0, now() - rise - 0.025);
    adc(2, 926 - 859 * Math.exp(-age / 0.751));
  }
  if (channel === 0 && lastChannel !== 0) {
    if (lastSample) maxGap = Math.max(maxGap, now() - lastSample);
    lastSample = now();
    samples++;
    monitoring = role === "station" && high(19) && !high(18);
    hits = conversions = 0;
  }
  if (role === "station" && channel === 0) {
    // The last conversion after the DMA transfer is discarded by the firmware.
    conversions++;
    if (fault === "adc_stall") return;
    if (fault === "adc_invalid" && conversions === 19) {
      after(0.002, () => chip.adc.completeADCRead(0, true));
      return;
    }
    const active = monitoring && high(16) && clock.micros - onAt >= (start.settleUs ?? 2)
      && fault !== "az_disconnected" && !(fault === "single_period" && conversions > 25);
    if (monitoring && conversions <= 50) {
      if (active) {
        hits++;
        current.active++;
      } else {
        current.low++;
      }
      if (conversions % 25 === 0) {
        current.periods++;
        if (!hits) current.missed++;
        hits = 0;
      }
    }
    adc(0, active ? (fault === "az_overload" ? 285 : 98) : 0);
  }
  if (lastChannel === 0 && channel !== 0 && monitoring) {
    assert(conversions >= 50 && conversions <= 54, "bad ADC burst length");
  }
  lastChannel = channel;
  convert(channel);
};

let armed = false, selected = false, rise = null, pulseMs = null;
chip.gpio[19].addListener(() => { if (high(19)) armed = true; });
chip.gpio[18].addListener(() => {
  if (high(18)) {
    selected = true;
    selectedAt ??= now();
  }
});
if (start.beforeSelect) {
  // An OPEN command writes DIR before the first SELECT. Inject an
  // unsolicited PROOF here, after the firmware has sampled the inputs.
  chip.gpio[17].addListener(() => {
    if (high(17) && gapAt === null) {
      assert(!high(18) && !high(19));
      gapAt = now();
      fault = "aux_rise";
      input(10, true);
      after(1, () => {
        fault = "";
        input(10, false);
      });
    }
  });
}
if (role === "dut") {
  input(13, false);
  input(15, true);
  input(1, true);
  adc(2, 65);
  chip.gpio[14].addListener(() => {
    if (high(14)) rise = now();
    else if (rise !== null) pulseMs = now() - rise;
  });
} else if (role === "jig") {
  chip.gpio[21].addListener(() => assert(!high(21), "jig drove J8 high"));
  adc(0, 0);
  chip.gpio[13].addListener(() => {
    // rp2040js keeps the input buffer independent of the driven pad.
    input(13, high(13));
    adc(0, high(13) ? 2450 : 0);
  });
  adc(1, 1640);
  adc(2, 2250);
}

const origin = Math.round(angle * 4);
let slip = 0;
let lastAB = -1;
let driveMs = 0;
let probeAfter = 284, lastRelay = false;
function plant() {
  // GP16 = slice 0 A. Read the compare and TOP registers, not Python state.
  const cc = chip.readUint32(0x4005000c) & 65535;
  const top = chip.readUint32(0x40050010) + 1;
  const duty = high(19) ? cc / top : 0;
  const direction = high(17) ? 1 : -1;
  const relay = high(18);
  if (lastRelay && !relay) probeAfter = now() + (start.guardMs ?? 284);
  lastRelay = relay;
  if (duty) {
    assert(duty <= 1);
    driveMs++;
    if (relay) {
      assert(Math.abs(angle) <= 1.2, "shutter powered off dock");
      position = Math.max(0, Math.min(1, position + direction / 4000));
    } else {
      angle += direction * duty * 0.016;
    }
  }
  const ab = [0, 1, 3, 2][(Math.round((angle - slip) * 4) - origin) & 3];
  if (ab !== lastAB) {
    input(0, ab & 2);
    input(1, ab & 1);
    lastAB = ab;
  }
  const home = Math.abs(angle) <= 1.2;
  input(2, home && fault !== "index_drop");
  input(3, home && position >= 1);
  input(4, home && position <= 0);
  input(10, fault === "aux_rise" || (relay && fault !== "aux_drop"));
  const load = direction > 0 ? position < 1 : position > 0;
  adc(1, duty && relay ? (load ? 115 : 50) : 0);
  const isolated = (relay && !start.probeAttached) || now() < probeAfter;
  adc(2, isolated || Math.abs(angle) > 3 ? 930 : 78);
  after(1, plant);
}

if (role === "station") {
  if (start.lan) input(22, false);
  for (const i of [5, 6, 7, 8, 9, 11]) input(i, true);
  if (start.service) input(7, false);
  input(13, !start.fixture);
  input(15, start.usbOnly);
  if (start.scratch) {
    // rp2040js exposes the watchdog but delegates reset and retention to the caller.
    watchdog.scratchData.set(start.scratch);
    watchdog.reason = start.reason;
  }
  plant();
}
if (role === "survey" || role === "breadboard") {
  input(15, false);
  adc(2, 65);
  for (const pin of [16, 17, 18, 19]) {
    chip.gpio[pin].addListener(() => assert(!high(pin), "unexpected drive output"));
  }
}

function state() {
  return {
    ms: now(), angle, position, armed, selected, driveMs, samples, maxGap, current,
    transitionAt, gapAt, selectedAt,
    pulseMs, outputs: [16, 17, 18, 19].map(high), scratch: [...watchdog.scratchData],
    reason: chip.readUint32(0x40058008),
  };
}

let frozen = false;
watchdog.onWatchdogTrigger = () => {
  assert(frozen, "unexpected watchdog reset");
  report(state());
  // Reset ends this machine. Do not let its peripherals advance after reset.
  process.exit(0);
};

let sent, line = "", outage = null;

function stallReader(event) {
  // Withhold host IN transactions. Dropping bytes in onSerialData is too
  // late: rp2040js has already completed the transfer and freed the FIFO.
  const ctrl = chip.usbCtrl;
  const update = ctrl.DPRAMUpdated.bind(ctrl);
  const address = 0x80 + 8 * usb.inEndpoint;
  const brief = event === "pause_tx";
  let blocked = null, off = null, rain = null;
  ctrl.DPRAMUpdated = (offset, value) => {
    if (offset === address && (value & (1 << 10))) {
      blocked ??= now();
      return;
    }
    update(offset, value);
  };
  chip.gpio[19].addListener(() => {
    if (blocked !== null && !high(19)) off ??= now();
  });
  if (event === "blocked_rain") {
    after(90, () => {
      rain = now();
      input(5, false);
      after(1, () => input(5, true));
    });
  }
  after(brief ? 75 : 10000, () => {
    assert(blocked !== null && (brief || off !== null), "missing blocked endpoint or brake");
    // Capture the independent plant before allowing even one more IN packet.
    outage = {
      beforeRead: state(), txHoldMs: now() - blocked, stopMs: off === null ? null : off - blocked,
      rainMs: rain === null ? null : off - rain,
    };
    ctrl.DPRAMUpdated = update;
    update(address, chip.usbDPRAMView.getUint32(address, true));
  });
}

function next() {
  // Virtual time is paused while the Python host chooses the next stimulus.
  const byte = Buffer.alloc(1);
  let request = "";
  while (readSync(0, byte, 0, 1, null)) {
    if (byte[0] === 10) break;
    request += byte.toString();
  }
  if (!request) return sim.stop();
  const { data, delay, event } = JSON.parse(request);
  if (role === "breadboard") {
    assert.equal(data, "");
    for (let i = 0; i < 4; i++) input(i + 2, Number(event[i]));
    sent = now();
    return;
  }
  if (event === "probe_step") probeStep = true;
  if (event === "probe_release") {
    assert.equal(chip.gpio[21].value, GPIOPinState.Low);
    input(14, true);
    after(0.2, () => assert.equal(chip.gpio[21].value, GPIOPinState.Input));
    after(12, () => input(14, false));
  }
  if (event === "wheel_slip") {
    assert(!high(19) && !high(18) && Math.abs(angle) > 10);
    // The shell moves relative to the wheel. Only the physical sensors move.
    slip = start.slipDeg;
    angle += slip;
  }
  if (["adc_stall", "adc_invalid", "az_disconnected", "single_period", "az_overload"].includes(event)) {
    assert(high(19) && !high(18), "expected active rotation");
    fault = event;
  }
  if (role === "survey") {
    assert.equal(data, "");
    // One cycle inside a single sampling interval. Both endpoints read 00.
    const phases = { cw: [1, 3, 2, 0], ccw: [2, 3, 1, 0], only_a: [2, 0], only_b: [1, 0] };
    (phases[event] ?? []).forEach((ab, i) => after(2 + 3 * i, () => {
      input(0, ab & 2);
      input(1, ab & 1);
    }));
    sent = now();
    return;
  }
  if (event === "bounce") {
    input(1, true);
    after(1, () => input(1, false));
  }
  if (event === "hang") {
    assert(high(19), "expected a running drive");
    frozen = true;
    sim.stop();
    // Stop executing instructions. The controller, PWM, inputs and watchdog
    // clocks continue until the actual RP2040 watchdog timer fires.
    setImmediate(() => {
      clock.tick(1100e6);
      throw new Error("watchdog did not fire");
    });
    return;
  }
  if (event === "strobe") {
    input(15, true);
    input(14, true);
    after(12, () => { input(14, false); input(15, false); });
  }
  if (["trip", "dry", "mains"].includes(event)) {
    const pin = { trip: 7, dry: 5, mains: 6 }[event];
    input(pin, false);
    after(1, () => input(pin, true));
  }
  if (event === "remove") input(13, true);
  if (event === "aux_drop" || event === "index_drop") {
    assert(high(19) && high(18), "expected shutter motion");
    const pin = event === "aux_drop" ? 10 : 2;
    fault = event;
    input(pin, false);
    after(1, () => {
      assert(!high(19), "ARM still enabled when contact recovered");
      fault = "";
      input(pin, true);
    });
  }
  if (event === "j1_on") input(15, false);
  if (event === "j1_loss") {
    assert(high(19), "expected active bridge");
    input(15, true);
    after(1, () => input(15, false));
  }
  if (event === "restore") {
    input(7, true);
    input(13, true);
  }
  if (event === "interrupt") {
    usb.sendSerialByte(3);
    usb.sendSerialByte(10);
  }
  if (event === "bad_crc") {
    // Send the next permission halfway through the outage, with one bad CRC
    // digit. Accepting it would extend the lease past the next good request.
    after(1400, () => {
      const broken = Buffer.from(data);
      const last = broken.length - 2;
      broken[last] = broken[last] === 48 ? 49 : 48;
      for (const byte of broken) usb.sendSerialByte(byte);
    });
  }
  if (event === "lan_outage") {
    assert(start.lan && high(19) && high(18) && position > 0);
    const cut = now();
    const stop = () => {
      if (high(19)) return after(1, stop);
      outage = { offAfter: now() - cut, peak: position };
    };
    stop();
    after(delay - 1, () => {
      assert(outage && position === 0 && !high(19) && !high(18));
      outage.closedBeforeReconnect = true;
    });
  }
  after(delay, () => {
    sent = now();
    if (["pause_tx", "blocked_tx", "blocked_rain"].includes(event)) {
      assert(high(19), "expected active drive before stalled host");
      stallReader(event);
    }
    if (start.lan) {
      const uart = chip.uart[1];
      assert(uart.enabled && uart.wordLength === 8);
      assert(Math.abs(uart.baudRate - 230400) < 2304);
      for (const [i, byte] of Buffer.from(data).entries()) {
        after((i + 1) * 10000 / uart.baudRate, () => uart.feedByte(byte));
      }
    } else {
      for (const byte of Buffer.from(data)) usb.sendSerialByte(byte);
    }
  });
}

function receive(bytes) {
  line += Buffer.from(bytes).toString();
  if (!line.endsWith("\n")) return;
  report({ ...state(), latency: now() - sent, line, outage, led: high(25) });
  line = "";
  outage = null;
  next();
}
if (start.lan) {
  // rp2040js 1.4.3 has no TX FIFO and unconditionally reasserts TX IRQ
  // even after UARTICR. Pace the 32-byte FIFO at 8N1 and signal its drain.
  const uart = chip.uart[1];
  const fifo = [];
  uart.checkInterrupts = () => {
    chip.setInterrupt(uart.irq, Boolean(uart.interruptStatus & uart.interruptMask));
  };
  const read = uart.readUint32.bind(uart);
  uart.readUint32 = (offset) => {
    if (offset !== 0x18 || !fifo.length) return read(offset);
    return (read(offset) & ~0x80) | 8 | (fifo.length === 32 ? 32 : 0);
  };
  function drain() {
    const byte = fifo.shift();
    if (fifo.length === 4) {
      uart.interruptStatus |= 32;
      uart.checkInterrupts();
    }
    if (fifo.length) after(10000 / uart.baudRate, drain);
    receive([byte]);
  }
  uart.onByte = (byte) => {
    assert(fifo.length < 32);
    if (!fifo.length) after(10000 / uart.baudRate, drain);
    fifo.push(byte);
  };
  usb.onSerialData = (bytes) => { throw new Error(Buffer.from(bytes).toString()); };
  after(1600, next);
  after(2900, () => assert(samples > 0, "ADC stalled"));
} else {
  usb.onDeviceConnected = next;
  usb.onSerialData = receive;
}
after(45000, () => { throw new Error("virtual time limit"); });
chip.core.PC = 0x10000000;
sim.execute();
