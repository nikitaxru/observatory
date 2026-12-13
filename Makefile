# Execute from the repository root. No target opens a real device.
export PATH := $(CURDIR)/.venv/bin:$(PATH)
export PYTHONNOUSERSITE := 1
PY := .venv/bin/python
SOURCES := host firmware factory sim tests scripts hardware examples

.PHONY: conform help setup verify lint test firmware service simulate hardware assembly demo pico-setup pico boards viewer kit cabinet-setup cabinet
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
