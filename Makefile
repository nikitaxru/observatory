# Execute from the repository root. No target opens a real device.
export PATH := $(CURDIR)/.venv/bin:$(PATH)
export PYTHONNOUSERSITE := 1
PY := .venv/bin/python
SOURCES := host firmware factory sim tests scripts hardware

.PHONY: conform help setup verify lint test firmware service simulate hardware assembly demo pico-setup pico
help:
	@printf '%s\n' 'setup     Install the locked environment with uv' \
	    'verify    Run the standard offline checks, including KiCad and ngspice' \
	    'pico-setup Download and verify the pinned RP2040 and MicroPython inputs' \
	    'pico      Execute firmware on the virtual RP2040 after pico-setup' \
	    'lint      Check formatting, imports and module boundaries' \
	    'test      Run software and loopback integration tests' \
	    'firmware  Cross-compile for RP2040, without flashing' \
	    'service   Cross-compile isolated fixture programs' \
	    'simulate  Run the endurance, recovery and two-night scenarios' \
	    'hardware  Verify CAD, extract the BOM and run circuit simulations' \
	    'assembly  Simulate the fixture and inject assembly faults' \
	    'conform   Run external ConformU on local simulators only' \
	    'demo      Run a virtual observation on a synthetic sky'

setup:
	uv sync --locked --all-extras

verify: lint firmware service test simulate assembly

pico-setup:
	$(PY) -m sim.rp2040.images

pico:
	$(PY) -m sim.rp2040

lint:
	ruff check $(SOURCES)
	ruff format --check $(SOURCES)
	$(PY) scripts/check_project.py

test:
	@mkdir -p build
	@$(PY) -m unittest discover -s tests -t . -v >build/tests.log 2>&1 || { tail -100 build/tests.log; exit 1; }
	@tail -4 build/tests.log

firmware:
	@mkdir -p build/mpy
	@set -e; for mod in main control current encoder sensors wire restart survey; do \
	    mpy-cross -march=armv6m -o build/mpy/$$mod.mpy firmware/$$mod.py; \
	done

simulate:
	@mkdir -p build
	$(PY) -m sim.endurance
	$(PY) -m sim.recovery
	$(PY) -m sim.marker_compare
	$(PY) -m sim.ring_demo
	$(PY) -m sim.network_demo
	$(PY) -m sim.audiostar
	$(PY) -m sim.interruption
	$(PY) -m sim.report

hardware:
	@mkdir -p build
	$(PY) -m scripts.check_hardware
	$(PY) -m hardware.spice.probe
	$(PY) -m hardware.spice.mod1
	$(PY) -m hardware.spice.window
	$(PY) -m hardware.spice.common
	$(PY) -m hardware.spice.fixture
	$(PY) -m hardware.spice.handover
	$(PY) -m hardware.spice.coast
	$(PY) -m hardware.spice.slider
	$(PY) -m hardware.spice.startup

service:
	@mkdir -p build/factory
	@set -e; for mod in dut jig service; do \
	    mpy-cross -march=armv6m -o build/factory/$$mod.mpy factory/$$mod.py; \
	done

assembly: service hardware
	$(PY) -m factory.inspection
	$(PY) -m factory.inspection --guard
	$(PY) -m factory.copper
	$(PY) -m factory.copper --assembled
	$(PY) -m factory.copper --bridges
	$(PY) -m factory.copper --bridges --all-nets
	$(PY) -m factory.copper --guard
	$(PY) -m factory.copper --guard --assembled
	$(PY) -m factory.copper --guard --bridges
	$(PY) -m factory --simulate --report build/factory/simulation.json
	$(PY) -m sim.assembly

demo:
	@mkdir -p build/demo
	$(PY) -m sim.demo

conform:
	$(PY) -m sim.conform
