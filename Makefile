SHELL := /bin/sh
.DEFAULT_GOAL := help

UV ?= uv
PYTHON ?= $(UV) run python
PYTEST ?= $(UV) run pytest
PYTEST_JOBS ?= 4
NODE ?= node
NPM ?= npm

ROM ?= auto
ROMS ?= all
ROMVIZ_OUTPUT ?= tmp/romviz/rom-atlas
INPUT ?=
OUTPUT ?=
OUTPUT_DIR ?=
NAME ?=
PROFILE ?=
CALIBRATION ?=
FROM_IMAGE ?=
ROLLBACK ?=
SESSION ?=
GUIDE ?=
RELEASE ?=
PREFLASH_ARGS ?=
FLASH_KIT_ARGS ?=
REPLACE_SETTINGS ?=
CORRESPONDENCE_SOURCE_EXPORT ?=
CORRESPONDENCE_TARGET_EXPORT ?=
CORRESPONDENCE_OUTPUT ?=
CORRESPONDENCE_ARGS ?=

PROFILE_OPTION = $(if $(strip $(PROFILE)),--profile "$(PROFILE)",)
CALIBRATION_OPTION = $(if $(strip $(CALIBRATION)),--calibration "$(CALIBRATION)",)

.PHONY: help setup check static-check source-check graph-check payload-check lint format-check typecheck check-deps check-deadcode check-file-limits check-shell check-workflows check-toml check-asm check-architecture hooks-install
.PHONY: test-python test-js test verify-firmware verify vendor-catalog
.PHONY: test-python-fast test-full test-hardware-records
.PHONY: romviz defs-generate runtime-targets-generate telemetry-update rom-correspondence census-homology rom-verify rom-build rom-extract rom-calibrate preflash flash-kit

help:
	@printf '%s\n' \
		'Usage: make <target> [VARIABLE=value]' \
		'' \
		'Targets:' \
		'  help              Show this help.' \
		'  setup             Install dependencies and build the graph.' \
		'  check             Validate static analysis, tracked sources, L0 exports, projections,' \
		'                    payload locks, and the firmware architecture model, and rebuild' \
		'                    the ROM atlas from them.' \
		'  static-check      Run ruff, ruff format, ty, deptry, vulture, file limits, shellcheck,' \
		'                    actionlint, tombi, SH-2E assembly lint, and architecture gate.' \
		'  source-check      Run offline source, projection, and JS syntax validators (no Memgraph or Docker).' \
		'  graph-check       Run Memgraph-backed KB, definition, and ROM atlas checks.' \
		'  payload-check     Verify GNU SH-2E payload locks in the Docker toolchain image.' \
		'  lint              Run ruff check across the repository.' \
		'  format-check      Run ruff format --check across the repository.' \
		'  typecheck         Run strict ty type checking across tools/ and patches/.' \
		'  check-deps        Run deptry dependency checks on root and tools/kb.' \
		'  check-deadcode    Run vulture dead-code detection.' \
		'  check-file-limits Enforce [tool.file_limits] physical line-count limits.' \
		'  check-shell       Run shellcheck on tracked shell scripts.' \
		'  check-workflows   Run actionlint (with shellcheck) on GitHub Actions workflows.' \
		'  check-toml        Run tombi lint across tracked TOML files.' \
		'  check-asm         Run offline static SH-2E assembly lint on tracked .s/.S files.' \
		'  check-architecture  Enforce layered package boundaries and acyclicity.' \
		'  hooks-install     Install the local pre-commit hooks from .pre-commit-config.yaml.' \
		'  test-python       Run the complete Python test contract.' \
		'  test-python-fast  Run offline Python tests without the slow or graph markers.' \
		'  test-js           Run the pin-tracer test contract.' \
		'  test              Run fast offline Python tests and the JavaScript contract.' \
		'  test-full         Run the complete Python and JavaScript contracts.' \
		'  test-hardware-records  Run road-log and hardware-record audit tests.' \
		'  verify-firmware   Run the repository-contained GNU SH-2E executable gate.' \
		'  verify            Qualify firmware evidence, then run check and test-full.' \
		'  vendor-catalog    Rebuild the machine-readable vendor catalog.' \
		'  romviz            Rebuild the multi-file interactive ROM atlas bundle.' \
		'  defs-generate     Regenerate DTC projections and primary JSON definitions from Memgraph.' \
		'  runtime-targets-generate Rebuild GNU SH-2E payload locks for relocated ROMs.' \
		'  telemetry-update  Derive the JK08A CAN telemetry layout locks and payload manifest' \
		'                    from the telemetry sources, then rebuild the relocated payloads.' \
		'  rom-correspondence Compare the function-signature exports of two layouts.' \
		'  census-homology   Regenerate the 1ND0A-1ME3B table-level census correspondence from L0.' \
		'  rom-verify        Verify the unified ROM build in memory; requires INPUT.' \
		'  rom-build         Build the unified modified ROM; requires INPUT and OUTPUT.' \
		'  rom-extract       Extract the calibration and build profile of a ROM; requires INPUT.' \
		'  rom-calibrate     Apply a calibration file over a fresh build; requires INPUT, CALIBRATION, and OUTPUT.' \
		'  preflash          Qualify a built image of one ROM for flashing; requires INPUT and an exact ROM.' \
		'  flash-kit         Build, qualify, and package one self-contained flash-kit directory; requires ROM and OUTPUT_DIR.' \
		'' \
		'Variables:' \
		'  ROM               Exact ROM or auto detection for ROM builds (default: auto); exact for preflash.' \
		'  ROMS              ROM models or all for romviz (default: all).' \
		'  ROMVIZ_OUTPUT     ROM atlas output path.' \
		'  INPUT             Input ROM path for rom-verify, rom-build, rom-extract, rom-calibrate, and preflash.' \
		'  OUTPUT            Output ROM path for rom-build and rom-calibrate.' \
		'  PROFILE           Local unified-builder profile: optional rom-build input, rom-extract output.' \
		'  UPGRADE           Set for rom-build to preserve calibration and settings from an existing complete image; PROFILE replaces its Launch Control settings.' \
		'  DISABLE_LAUNCH_CONTROL  Set with UPGRADE and no PROFILE to upgrade with every Launch Control map disabled.' \
		'  CALIBRATION       Local calibration file: rom-extract output, rom-calibrate input.' \
		'  REPLACE_SETTINGS  Non-empty to let rom-calibrate replace the extracted settings.' \
		'  CORRESPONDENCE_SOURCE_EXPORT  Source export directory, such as l0/<layout>.' \
		'  CORRESPONDENCE_TARGET_EXPORT  Target export directory, such as l0/<layout>.' \
		'  CORRESPONDENCE_OUTPUT  Optional function-correspondence CSV path.' \
		'  CORRESPONDENCE_ARGS  Optional additional correspondence arguments.' \
		'  UV, PYTHON, PYTEST  Python entry points (default: uv, uv run python, uv run pytest).' \
		'  NODE, NPM         JavaScript entry points (default: node, npm).' \
		'  GHIDRA_HOME, GHIDRA_JAVA_HOME  Ghidra and JDK >= 21 roots; unset paths use Homebrew.' \
		'  VQ_SH_ELF_IMAGE   Local GNU gate image tag in the default Docker context.' \
		'  VQ_SH_ELF_SKIP_BUILD  Set to 1 to reuse the image after its input-label check.' \
		'  VQ_SH_ELF_STOCK_TIMEOUT_SECONDS  Bounded ignition-consumer timeout; validated by run.sh.'

setup:
	$(UV) sync --frozen
	$(UV) run kb instance up
	$(UV) run kb sync

check:
	$(PYTHON) -m tools.run_checks --python "$(PYTHON)" --uv "$(UV)" --node "$(NODE)" --romviz-output "$(ROMVIZ_OUTPUT)"

lint:
	$(UV) run ruff check .

format-check:
	$(UV) run ruff format --check .

typecheck:
	$(UV) run ty check

check-deps:
	$(UV) run deptry .
	$(UV) run deptry --config tools/kb/pyproject.toml tools/kb/src
	$(UV) run deptry --config tools/romcore/pyproject.toml tools/romcore/src

check-deadcode:
	$(UV) run vulture

check-file-limits:
	$(PYTHON) -m tools.check_file_limits

check-shell:
	$(UV) run shellcheck tools/ghidra/*.sh tools/sh_elf_run/*.sh

check-workflows:
	$(UV) run actionlint

check-toml:
	$(UV) run tombi lint --offline --error-on-warnings

check-asm:
	$(PYTHON) -m tools.check_sh2e_asm

check-architecture:
	$(PYTHON) -m tools.check_architecture

static-check:
	$(PYTHON) -m tools.run_checks --lane static --python "$(PYTHON)" --uv "$(UV)" --node "$(NODE)"

source-check:
	$(PYTHON) -m tools.run_checks --lane source --python "$(PYTHON)" --uv "$(UV)" --node "$(NODE)"

graph-check:
	$(PYTHON) -m tools.run_checks --lane graph --python "$(PYTHON)" --uv "$(UV)" --node "$(NODE)" --romviz-output "$(ROMVIZ_OUTPUT)"

payload-check:
	$(PYTHON) -m tools.run_checks --lane payloads --python "$(PYTHON)" --uv "$(UV)" --node "$(NODE)"

hooks-install:
	$(UV) run pre-commit install

test-python:
	$(PYTEST) -q -n $(PYTEST_JOBS) --dist loadgroup -m "not graph and not hardware_record"
	$(PYTEST) -q -m "graph and not hardware_record"

test-python-fast:
	$(PYTEST) -q -n $(PYTEST_JOBS) --dist loadgroup -m "not graph and not slow and not hardware_record"

test-hardware-records:
	$(PYTEST) -q -m "hardware_record"

test-js:
	$(NPM) --prefix tools/pin-tracer test

test: test-python-fast test-js

test-full: test-python test-js

verify-firmware:
	tools/sh_elf_run/run.sh --verbose

vendor-catalog:
	$(PYTHON) -m tools.vendor.build_catalog

verify:
	+$(MAKE) verify-firmware
	+$(MAKE) check
	+$(MAKE) test-full

romviz:
	@test -n "$(strip $(ROMVIZ_OUTPUT))" || { printf '%s\n' 'ROMVIZ_OUTPUT is required' >&2; exit 2; }
	$(PYTHON) -m tools.romviz.build $(ROMS) --output "$(ROMVIZ_OUTPUT)"

defs-generate:
	$(PYTHON) -m tools.mapkit.dtc_group_enable --check
	$(PYTHON) -m tools.mapkit.factory_switches --check
	$(PYTHON) -m tools.mapkit.stock_calibrations --check
	$(PYTHON) -m tools.mapkit.build_rom_defs
	$(PYTHON) -m tools.mapkit.validate_map_switching

runtime-targets-generate:
	tools/sh_elf_run/generate-targets.sh

telemetry-update:
	@$(UV) run kb project --check patches/can_telemetry/can-telemetry-profile.toml || { printf '%s\n' 'regenerate it with uv run kb project patches/can_telemetry/can-telemetry-profile.toml' >&2; exit 1; }
	$(PYTHON) -m patches.can_telemetry.can_telemetry_profile --check
	tools/sh_elf_run/generate-targets.sh --telemetry --update
	tools/sh_elf_run/generate-targets.sh

rom-correspondence:
	@test -n "$(strip $(CORRESPONDENCE_SOURCE_EXPORT))" || { printf '%s\n' 'CORRESPONDENCE_SOURCE_EXPORT is required' >&2; exit 2; }
	@test -n "$(strip $(CORRESPONDENCE_TARGET_EXPORT))" || { printf '%s\n' 'CORRESPONDENCE_TARGET_EXPORT is required' >&2; exit 2; }
	$(PYTHON) -m tools.rom_correspondence \
		"$(CORRESPONDENCE_SOURCE_EXPORT)" \
		"$(CORRESPONDENCE_TARGET_EXPORT)" $(if $(strip $(CORRESPONDENCE_OUTPUT)),--output "$(CORRESPONDENCE_OUTPUT)",) $(CORRESPONDENCE_ARGS)

census-homology:
	$(PYTHON) -m tools.census_homology$(if $(strip $(CORRESPONDENCE_SOURCE_EXPORT)), --source-export "$(CORRESPONDENCE_SOURCE_EXPORT)",)$(if $(strip $(CORRESPONDENCE_TARGET_EXPORT)), --target-export "$(CORRESPONDENCE_TARGET_EXPORT)",)

rom-verify:
	@test -n "$(strip $(INPUT))" || { printf '%s\n' 'INPUT is required' >&2; exit 2; }
	$(PYTHON) -m patches.build_rom "$(INPUT)" --rom "$(ROM)" $(PROFILE_OPTION) --verify-only

rom-build:
	@test -n "$(strip $(INPUT))" || { printf '%s\n' 'INPUT is required' >&2; exit 2; }
	@test -n "$(strip $(OUTPUT))" || { printf '%s\n' 'OUTPUT is required' >&2; exit 2; }
	$(PYTHON) -m patches.build_rom "$(INPUT)" --rom "$(ROM)" $(PROFILE_OPTION) --output "$(OUTPUT)"$(if $(strip $(UPGRADE)), --upgrade,)$(if $(strip $(DISABLE_LAUNCH_CONTROL)), --disable-launch-control,)

rom-extract:
	@test -n "$(strip $(INPUT))" || { printf '%s\n' 'INPUT is required' >&2; exit 2; }
	$(PYTHON) -m patches.extract_calibration "$(INPUT)" --rom "$(ROM)" $(CALIBRATION_OPTION) $(PROFILE_OPTION)

rom-calibrate:
	@test -n "$(strip $(INPUT))" || { printf '%s\n' 'INPUT is required' >&2; exit 2; }
	@test -n "$(strip $(CALIBRATION))" || { printf '%s\n' 'CALIBRATION is required' >&2; exit 2; }
	@test -n "$(strip $(OUTPUT))" || { printf '%s\n' 'OUTPUT is required' >&2; exit 2; }
	$(PYTHON) -m patches.apply_calibration "$(INPUT)" --calibration "$(CALIBRATION)" --output "$(OUTPUT)"$(if $(strip $(REPLACE_SETTINGS)), --replace-settings,)

preflash:
	@test -n "$(strip $(INPUT))" || { printf '%s\n' 'INPUT is required' >&2; exit 2; }
	@test "$(ROM)" != auto || { printf '%s\n' 'ROM must name the exact ROM of the image' >&2; exit 2; }
	$(PYTHON) -m patches.preflash "$(INPUT)" --rom "$(ROM)" --pytest "$(PYTEST)" $(PREFLASH_ARGS)

flash-kit:
	@test -n "$(strip $(OUTPUT_DIR))" || { printf '%s\n' 'OUTPUT_DIR is required' >&2; exit 2; }
	@test "$(ROM)" != auto || { printf '%s\n' 'ROM must name the exact ROM of the kit' >&2; exit 2; }
	$(PYTHON) -m patches.flash_kit --rom "$(ROM)" --output-dir "$(OUTPUT_DIR)" \
		$(if $(strip $(NAME)),--name "$(NAME)",) \
		$(PROFILE_OPTION) \
		$(CALIBRATION_OPTION) \
		$(if $(strip $(FROM_IMAGE)),--from-image "$(FROM_IMAGE)",) \
		$(if $(strip $(ROLLBACK)),--rollback "$(ROLLBACK)",) \
		$(if $(strip $(SESSION)),--session "$(SESSION)",) \
		$(if $(strip $(GUIDE)),--guide "$(GUIDE)",) \
		$(if $(strip $(RELEASE)),--release "$(RELEASE)",) \
		$(FLASH_KIT_ARGS)
