# Execute from the repository root. No target opens a real device.
export PATH := $(CURDIR)/.venv/bin:$(PATH)
export PYTHONNOUSERSITE := 1
PY := .venv/bin/python
SOURCES := host firmware factory sim tests scripts hardware examples

.PHONY: conform help setup verify lint test firmware service simulate hardware assembly demo pico-setup pico boards viewer kit cabinet-setup cabinet
.PHONY: f1-verify f1-firmware f1-service f1-test f1-lint
help:
	@printf '%s\n' 'setup     Install the locked environment with uv' \
	    'verify    Run the standard offline checks, including KiCad and ngspice' \
	    'pico-setup Download and verify the pinned RP2040 and MicroPython inputs' \
	    'pico      Execute firmware on the virtual RP2040 after pico-setup' \
	    'lint      Check formatting, imports and module boundaries' \
	    'test      Run software and loopback integration tests' \
	    'firmware  Cross-compile for RP2040, without flashing' \
	    'f1-verify   Prepare F1 service/site images and run model checks' \
	    'f1-pcb-preflight  Check the native F1 project and ngspice models' \
	    'f1-pcb    Export F1 manufacturing files after clean schematic and PCB checks' \
	    'service   Cross-compile isolated fixture programs' \
	    'simulate  Run the endurance, recovery and two-night scenarios' \
	    'hardware  Verify CAD, extract the BOM and run circuit simulations' \
	    'assembly  Simulate the fixture and inject assembly faults' \
	    'boards    Check and export bare PCB archives, STEP, GLB and renders' \
	    'viewer    Embed the exported models into an offline 3D viewer' \
	    'kit       Export both boards, viewer, breadboard and complete prototype kit' \
	    'retrofit     Check DDW-F0 schematic, exercise interlocks and export PDF' \
	    'retrofit-bench Export the shared insert layout and acceptance protocol' \
	    'retrofit-fit Render the DDW-F0 mechanical mock-up after cabinet-setup' \
	    'cabinet-setup  Install the isolated CAD tools and fetch the Pololu STEP' \
	    'cabinet   Build the enclosure, wiring and guide after boards and cabinet-setup' \
	    'conform   Run external ConformU on local simulators only' \
	    'demo      Run a virtual observation on a synthetic sky'

setup:
	uv sync --locked --all-extras

verify: lint firmware service test simulate assembly

boards:
	$(PY) -m scripts.fabricate

viewer:
	node scripts/viewer/build.mjs

kit: boards
	$(MAKE) viewer
	$(PY) -m scripts.kit

cabinet-setup:
	uv venv --allow-existing --python 3.12 build/cadenv
	uv pip install --python build/cadenv/bin/python cadquery==2.6.1 ezdxf==1.4.3 playwright==1.58.0 Markdown==3.10.2 reportlab==4.4.10
	build/cadenv/bin/python -m playwright install chromium --only-shell
	mkdir -p build/enclosure
	curl -fsSL https://www.pololu.com/file/0J1277/g2-high-power-motor-driver-md31b.step -o build/enclosure/g2.step

cabinet:
	$(PY) -m hardware.cabinet.wiring
	build/cadenv/bin/python -m hardware.cabinet.cad
	node scripts/viewer/build-cabinet.mjs
	build/cadenv/bin/python scripts/cabinet_release.py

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

F1 := build/f1
F1_SOURCES := $(wildcard firmware/f1/*.py) firmware/control.py firmware/sensors.py tests/test_f1.py \
    tests/test_f1_sim.py sim/f1.py

f1-lint:
	ruff check $(F1_SOURCES)
	ruff format --check $(F1_SOURCES)
	$(PY) scripts/check_project.py

f1-test:
	$(PY) -m unittest tests.test_f1 tests.test_f1_sim -v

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

f1-verify: f1-firmware f1-lint f1-test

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

.PHONY: retrofit retrofit-bench retrofit-fit retrofit-modules retrofit-motors retrofit-bench-zip retrofit-legacy
KICAD_CLI ?= kicad-cli
.PHONY: f1-pcb-preflight f1-pcb
F1_CHECKS := build/f1/checks
f1-pcb-preflight:
	@mkdir -p $(F1_CHECKS)
	"$(KICAD_CLI)" sch erc --severity-all --exit-code-violations -o $(F1_CHECKS)/erc.rpt hardware/f1/f1.kicad_sch
	"$(KICAD_CLI)" pcb drc --schematic-parity --severity-all --exit-code-violations -o $(F1_CHECKS)/drc.rpt hardware/f1/f1.kicad_pcb
	"$(KICAD_CLI)" sch export netlist --format kicadxml -o $(F1_CHECKS)/f1.xml hardware/f1/f1.kicad_sch
	$(PY) hardware/f1/check.py $(F1_CHECKS)/f1.xml
	$(PY) hardware/f1/plates.py $(F1_CHECKS)/f1.xml
	$(PY) hardware/f1/az.py $(F1_CHECKS)/f1.xml
	$(PY) hardware/f1/diagnostics.py $(F1_CHECKS)/f1.xml
	$(PY) hardware/f1/faults.py $(F1_CHECKS)/f1.xml --csv $(F1_CHECKS)/faults.csv
	$(PY) hardware/f1/faults.py $(F1_CHECKS)/f1.xml --block pilot-dnp

f1-pcb:
	$(PY) -m hardware.f1.pcb --kicad-cli "$(KICAD_CLI)"

F0 := build/retrofit
FIT := $(F0)/4p4c/DDW-F0
retrofit:
	@mkdir -p $(F0)
	"$(KICAD_CLI)" sch erc --exit-code-violations -o $(F0)/erc.txt hardware/retrofit/retrofit.kicad_sch
	"$(KICAD_CLI)" sch export netlist --format kicadxml -o $(F0)/retrofit.xml hardware/retrofit/retrofit.kicad_sch
	$(PY) -m hardware.retrofit.check $(F0)/retrofit.xml
	"$(KICAD_CLI)" sch export pdf --exclude-pdf-property-popups -o $(F0)/retrofit.pdf hardware/retrofit/retrofit.kicad_sch

M1_SCH := hardware/retrofit/modules/modules.kicad_sch
retrofit-modules:
	@mkdir -p $(F0)/modules
	"$(KICAD_CLI)" sch erc --exit-code-violations -o $(F0)/modules/erc.txt $(M1_SCH)
	"$(KICAD_CLI)" sch export netlist --format kicadxml -o $(F0)/modules/modules.xml $(M1_SCH)
	"$(KICAD_CLI)" sch export pdf --exclude-pdf-property-popups -o $(F0)/modules/modules.pdf $(M1_SCH)

M2_SCH := hardware/retrofit/motors/motors.kicad_sch
retrofit-motors:
	@mkdir -p $(F0)/motors
	"$(KICAD_CLI)" sch erc --exit-code-violations -o $(F0)/motors/erc.txt $(M2_SCH)
	"$(KICAD_CLI)" sch export netlist --format kicadxml -o $(F0)/motors/motors.xml $(M2_SCH)
	"$(KICAD_CLI)" sch export pdf --exclude-pdf-property-popups -o $(F0)/motors/motors.pdf $(M2_SCH)

retrofit-bench: retrofit
	$(PY) -m hardware.retrofit.bench $(F0)/retrofit.xml

retrofit-legacy: retrofit retrofit-modules retrofit-motors
	$(PY) -m hardware.retrofit.bench $(F0)/retrofit.xml --legacy
	.venv/bin/mpy-cross -march=xtensawin -o $(F0)/modules/f0_logic.mpy examples/f0_logic.py
	.venv/bin/mpy-cross -march=xtensawin -o $(F0)/motors/bench_ports.mpy examples/bench_ports.py
	.venv/bin/mpy-cross -march=xtensawin -o $(F0)/motors/motors.mpy examples/motors.py
	$(PY) -m hardware.retrofit.power $(F0)

retrofit-bench-zip: retrofit-legacy
	$(PY) -m hardware.retrofit.bench --zip $(F0)

retrofit-fit: retrofit-bench
	build/cadenv/bin/python -m hardware.retrofit.assembly
	"$(KICAD_CLI)" pcb render --quality basic --background opaque --width 1900 --height 1600 --zoom 0.89 --rotate "-12,0,-6" -o $(FIT).png $(FIT).kicad_pcb
	"$(KICAD_CLI)" pcb render --quality high --background opaque --width 1680 --height 1360 --zoom 2.45 --pivot "-6.6,2.3,1.25" --rotate "-6,76,2" --light-camera 0.55 -o $(FIT)-ports.png $(FIT).kicad_pcb
	"$(KICAD_CLI)" pcb render --quality basic --background opaque --width 1900 --height 1700 --zoom 0.74 --rotate "-45,12,-18" -o $(FIT)-lift.png $(FIT)-lift.kicad_pcb
	"$(KICAD_CLI)" pcb export step --force --include-silkscreen -o $(FIT).step $(FIT).kicad_pcb
