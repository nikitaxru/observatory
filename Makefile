# Execute from the repository root. No target opens a real device.
export PATH := $(CURDIR)/.venv/bin:$(PATH)
export PYTHONNOUSERSITE := 1
PY := .venv/bin/python
SOURCES := host firmware sim tests scripts hardware/spice

.PHONY: help setup verify lint test firmware simulate hardware demo
help:
	@printf '%s\n' 'setup     Install the locked environment with uv' \
	    'verify    Run all offline checks, including KiCad and ngspice' \
	    'lint      Check formatting, imports and module boundaries' \
	    'test      Run software and loopback integration tests' \
	    'firmware  Cross-compile for RP2040, without flashing' \
	    'simulate  Run the endurance, recovery and two-night scenarios' \
	    'hardware  Verify CAD, extract the BOM and run circuit simulations' \
	    'demo      Run a virtual observation on a synthetic sky'

setup:
	uv sync --locked --all-extras

verify: lint firmware test simulate hardware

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
	@set -e; for mod in main control sensors wire restart survey; do \
	    mpy-cross -march=armv6m -o build/mpy/$$mod.mpy firmware/$$mod.py; \
	done

simulate:
	@mkdir -p build
	$(PY) -m sim.endurance
	$(PY) -m sim.recovery
	$(PY) -m sim.marker_compare
	$(PY) -m sim.ring_demo
	$(PY) -m sim.network_demo
	$(PY) -m sim.report

hardware:
	@mkdir -p build
	$(PY) scripts/check_hardware.py
	$(PY) -m hardware.spice.probe
	$(PY) -m hardware.spice.mod1
	$(PY) -m hardware.spice.slider

demo:
	@mkdir -p build/demo
	$(PY) -m sim.demo
