# Execute from the repository root. No target opens a real device.
export PATH := $(CURDIR)/.venv/bin:$(PATH)
export PYTHONNOUSERSITE := 1
PY := .venv/bin/python
KICAD_CLI ?= kicad-cli
SOURCES := firmware hardware host sim tests scripts

.PHONY: help setup verify lint test demo conform
.PHONY: f1-firmware f1-service f1-pcb-preflight f1-pcb
help:
	@printf '%s\n' 'setup     Install the locked environment with uv' \
	    'verify    Run every check that needs no equipment' \
	    'lint      Check formatting, imports, module boundaries and links' \
	    'test      Run all software tests' \
	    'demo      Run a virtual observation on a synthetic sky' \
	    'conform   Run external ConformU on local simulators only' \
	    'f1-firmware Build the board firmware' \
	    'f1-service  Build the bench program for the first power-up' \
	    'f1-pcb-preflight  Check the schematic, the board and the circuit models' \
	    'f1-pcb    Export manufacturing files after clean checks'

setup:
	uv sync --locked --all-extras

verify: lint f1-firmware test f1-pcb-preflight

lint:
	ruff check $(SOURCES)
	ruff format --check $(SOURCES)
	$(PY) scripts/check_project.py

test:
	$(PY) -m unittest discover -s tests -t .

F1 := build/f1

f1-service:
	@mkdir -p $(F1)/service/firmware/f1
	cp firmware/__init__.py firmware/sensors.py firmware/wire.py $(F1)/service/firmware/
	cp firmware/f1/*.py $(F1)/service/firmware/f1/
	printf '%s\n' 'from machine import Pin' 'for number in (47, 15, 48):' \
	    '    Pin(number, Pin.OUT, value=0)' 'from firmware.f1.app import run' \
	    'run("service")' >$(F1)/service/main.py

f1-firmware: f1-service
	@mkdir -p $(F1)/compiled $(F1)/site/firmware/f1
	cp $(F1)/service/firmware/*.py $(F1)/site/firmware/
	cp $(F1)/service/firmware/f1/*.py $(F1)/site/firmware/f1/
	sed 's/run("service")/run("site")/' $(F1)/service/main.py >$(F1)/site/main.py
	@set -e; for path in firmware/f1/*.py firmware/sensors.py firmware/wire.py $(F1)/site/main.py; do \
	    .venv/bin/mpy-cross -march=xtensawin -o $(F1)/compiled/$$(basename "$$path" .py).mpy "$$path"; \
	done
	.venv/bin/mpy-cross -march=xtensawin -o $(F1)/compiled/service_main.mpy $(F1)/service/main.py

demo:
	@mkdir -p build/demo
	$(PY) -m sim.demo

conform:
	$(PY) -m sim.conform

F1_CHECKS := $(F1)/checks
f1-pcb-preflight:
	@mkdir -p $(F1_CHECKS)
	"$(KICAD_CLI)" sch erc --severity-all --exit-code-violations -o $(F1_CHECKS)/erc.rpt hardware/f1/f1.kicad_sch
	"$(KICAD_CLI)" pcb drc --schematic-parity --severity-all --exit-code-violations -o $(F1_CHECKS)/drc.rpt hardware/f1/f1.kicad_pcb
	$(PY) hardware/f1/copper.py hardware/f1/f1.kicad_pcb
	"$(KICAD_CLI)" sch export netlist --format kicadxml -o $(F1_CHECKS)/f1.xml hardware/f1/f1.kicad_sch
	$(PY) hardware/f1/check.py $(F1_CHECKS)/f1.xml
	$(PY) hardware/f1/plates.py $(F1_CHECKS)/f1.xml
	$(PY) hardware/f1/az.py $(F1_CHECKS)/f1.xml
	$(PY) hardware/f1/diagnostics.py $(F1_CHECKS)/f1.xml
	$(PY) hardware/f1/faults.py $(F1_CHECKS)/f1.xml --csv $(F1_CHECKS)/faults.csv
	$(PY) hardware/f1/faults.py $(F1_CHECKS)/f1.xml --block pilot-dnp

f1-pcb:
	$(PY) -m hardware.f1.pcb --kicad-cli "$(KICAD_CLI)"
