# mapkit - calibration-annotation tools described in
# tools/map-analysis-pipeline.md.
#
# Before this package, image reads lived in session scratchpads. Every session
# recreated its own hexadecimal dump and element unpacking, leaving no common
# way to verify results. This package places the same operations in Git with one
# element declaration and one map geometry.
#
#   rom.py       - image registry, array reads, and measurement;
#   show.py      - map or axis in physical units from graph plus image;
#   ptrscan.py   - address candidate scan without Ghidra;
#   definition_model.py - format-agnostic definition model builder from graph,
#                         DTC, and overrides (Stage 8, section 9);
#   build_rom_defs.py - project JSON definition pack builder;
#   calibrator_descriptions.py - calibrator-oriented description catalog and hygiene checks;
#   presentation.py - shared functional-category presentation policy.
#
# Run modules with `uv run python -m tools.mapkit.show ...`. Import with
# `from tools.mapkit import definition_model` (or `from romcore import rom`).
