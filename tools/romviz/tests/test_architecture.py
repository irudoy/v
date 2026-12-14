"""Contract of the firmware architecture model, its gate, and its atlas binding."""

import csv
import io
import json
import re
import subprocess

import pytest

from kb import compile, repo
from kb.model import SymbolKey
from tools.romviz import architecture
from tools.romviz import build
from tools.romviz import model
from tools.romviz import graph_atlas
from kb.repo import KbError


SOURCE = architecture.DEFAULT_SOURCE
FINDINGS = architecture.ROOT / "defs" / "registries" / "JK08A.findings.csv"
# An address that no ledger names.
FREE_MAP = "0001fff0"

# Declared table-to-output impact signs for the chain families.
IMPACT_CLAIMS = (
    ("ignition-advance", "0000991a", "positive"),
    # Widened selection followed by low-word wrapping has no monotone sign.
    ("knock-retard", "00009b1a", "none"),
    ("fuel-pulse", "0000a9aa", "none"),
    ("intake-cvtc", "0000b43a", "positive"),
    ("idle-air", "0001465a", "positive"),
    ("electronic-throttle", "00013202", "negative"),
    # The same surface converts the pedal into a torque request and converts
    # requests back into an opening area, so its two paths disagree.
    ("electronic-throttle", "0000e98e", "mixed"),
)

# ROM: architecture mode, relocated tables and axes, unsupported tables and axes.
ROM_BINDINGS = {
    'JK08A': '7mfk', 'JK00A': '7mfk', 'JK03A': '7mfk', 'JK03B': '7mfk',
    'JK00C': 'jk00c', 'JK00D': 'jk00d', 'JK78C': 'jk78c', 'JL20A': 'jl20a',
    '1ND0A': '1nd', '1ND3B': '1nd', 'JU66B': '1nd', '1ME3B': '1me3b', '1EK7A': '1ek7a',
    '1PN5A': '1pn5a', '1PN5B': '1pn5a', '1PP9A': '1pn5a',
    '1BU4A': '1bu4a', '1BU5A': '1bu4a', '1WW2A': '1bu4a', '1WW3A': '1bu4a',
    '1WW3B': '1ww3b', '3EV2A': '1ww3b', '3EV3A': '1ww3b',
    '1MY2A': '1my2a', '1MY3A': '1my2a',
    '1CA4A': '1ca4a', '1CA5A': '1ca4a', '1CJ0A': '1ca4a', '1CJ1A': '1ca4a', '1CL0A': '1ca4a',
    '1NB0A': '1nb0a', '1NB0B': '1nb0a',
    '1BF0A': '1bf0a', '1BF2A': '1bf0a',
    '1BA0A': '1ba0a',
    '1CJ0C': '1cj0c', '1CJ1B': '1cj1b',
    '1MH2A': '1mh2a', '1NK6A': '1nk6a',
    'JK71B': 'jk71b', 'JK75C': 'jk75c',
    '1NH0C': '1nh0c', '1NH1C': '1nh0c', '1UV1B': '1nh0c',
    '1NH0D': '1nh0d', '1NF2D': '1nf2d', '1MB6A': '1mb6a',
}
# Images of one layout share a view while every image-restricted symbol treats
# them alike; the exact-mode byte table keeps JK08A apart, and the mailbox-26
# ICC record keeps JU66B apart from 1ND0A+1ND3B.
SHARED_VIEWS = {
    'JK08A', 'JK00A+JK03A+JK03B', 'JK00C', 'JK00D', 'JK78C', 'JL20A',
    '1ND0A+1ND3B', 'JU66B', '1ME3B', '1EK7A', '1PN5A+1PN5B+1PP9A',
    '1BU4A+1BU5A+1WW2A+1WW3A', '1WW3B+3EV2A+3EV3A', '1MY2A+1MY3A',
    '1CA4A+1CA5A+1CJ0A+1CJ1A+1CL0A', '1NB0A+1NB0B', '1BF0A+1BF2A',
    '1BA0A', '1CJ0C', '1CJ1B', '1MH2A', '1NK6A', 'JK71B', 'JK75C',
    '1NH0C+1NH1C+1UV1B', '1NH0D', '1NF2D', '1MB6A',
}


def _source_text():
    return SOURCE.read_text(encoding="utf-8")


def _rewritten(tmp_path, text):
    target = tmp_path / SOURCE.name
    target.write_text(text, encoding="utf-8")
    return architecture.Architecture(target)


def _with_map(tmp_path, confidence, role, text=None):
    """Load the source over a findings ledger with a map that no code reads."""
    ledger = FINDINGS.read_text(encoding="utf-8")
    fields = next(csv.reader(io.StringIO(ledger)))
    row = io.StringIO()
    csv.DictWriter(row, fieldnames=fields, lineterminator="\n").writerow({
        **dict.fromkeys(fields, ""),
        "addr": FREE_MAP,
        "confidence": confidence,
        "role": role,
        "semantics": "Calibration without a reader.",
    })
    findings = tmp_path / FINDINGS.name
    findings.write_text(ledger + row.getvalue(), encoding="utf-8")
    text = text or _source_text()
    source = text.replace(
        'findings = "defs/registries/JK08A.findings.csv"', f'findings = "{findings}"', 1
    )
    assert source != text
    return _rewritten(tmp_path, source)


def _singly_named_function(tracked, text):
    """Return a placed function whose address appears once in the source."""
    for block in tracked.blocks:
        for node_id in block.functions:
            addr = tracked.nodes[node_id].addr
            if text.count(f'"{addr}"') == 1:
                return addr
    raise AssertionError("every placed function is named more than once")


def _node_id(tracked, addr, kinds=("map", "axis")):
    return next(
        node.id
        for node in tracked.nodes.values()
        if node.addr == addr and node.kind in kinds
    )


@pytest.mark.slow
def test_native_placed_maf_states_without_legacy_rows_are_reviewed(tracked):
    native = compile.cached(repo.ROOT)
    addresses = ("ffff1e00", "ffff1e02", "ffff1e08", "ffff1e0a", "ffff1e10",
                 "ffff1e14", "ffff1e18", "ffff1e1a", "ffff1e1c", "ffff1e1e",
                 "ffff1e30", "ffff1e32", "ffff1e34", "ffff43ca", "ffff43cb")
    for address in addresses:
        assert address not in tracked.ledgers.variables
        node = tracked.nodes["signal:" + address]
        assert node.reviewed and node.block == "airflow-load"
        assert node.meta["origin"] == "kb" and node.meta["layout"] == "7mfk"
        symbol = native.symbols[SymbolKey("7mfk", "ram", int(address, 16))]
        assert node.source.startswith("kb/ram/")
        assert node.confidence == symbol.value("level")


@pytest.mark.slow
def test_native_placement_does_not_admit_an_unowned_signal(tmp_path):
    text = _source_text().replace('"ffff1e00"', '"ffffdead"', 1)
    broken = _rewritten(tmp_path, text)
    assert any("ffffdead is not a reviewed" in item for item in broken.errors)


@pytest.mark.slow
def test_a_function_without_a_block_fails_the_gate(tmp_path, tracked):
    text = _source_text()
    addr = _singly_named_function(tracked, text)
    broken = _rewritten(tmp_path, text.replace(f'"{addr}",', "", 1))
    assert any(f"reviewed function {addr} has no block" in item for item in broken.errors)
    assert any("suggest" in item for item in broken.errors)


@pytest.mark.slow
def test_an_address_outside_the_ledgers_fails_the_gate(tmp_path, tracked):
    text = _source_text()
    addr = _singly_named_function(tracked, text)
    broken = _rewritten(tmp_path, text.replace(f'"{addr}"', '"0000dead"', 1))
    assert any("0000dead is not a reviewed" in item for item in broken.errors)


@pytest.mark.slow
@pytest.mark.parametrize(
    ("confidence", "role", "fails"),
    (
        ("code", "table", True),
        ("code", "threshold", True),
        ("code", "dead", False),
        ("candidate", "table", False),
    ),
)
def test_a_code_confidence_map_without_a_block_fails_the_gate(
    tmp_path, tracked, confidence, role, fails
):
    assert tracked.lookup(FREE_MAP) == []
    extended = _with_map(tmp_path, confidence, role)
    assert extended.nodes[f"map:{FREE_MAP}"].block is None
    unattributed = [
        item for item in extended.errors if f"map {FREE_MAP} has no block" in item
    ]
    assert len(unattributed) == int(fails)
    assert any("pin the map" in item for item in extended.errors) is fails
    assert len(extended.errors) == 2 * int(fails)


@pytest.mark.slow
def test_a_pinned_map_passes_the_gate(tmp_path, tracked):
    existing_maps = set(tracked.block("crank-cam").maps)
    assert f"map:{FREE_MAP}" not in existing_maps
    text = _source_text()
    start = text.index('id = "crank-cam"\n')
    stop = text.index('[[block]]', start + 1)
    pinned = (text[:start] + text[start:stop].replace(
        'maps = [', f'maps = ["{FREE_MAP}", ', 1) + text[stop:])
    assert pinned != text
    extended = _with_map(tmp_path, "code", "table", pinned)
    assert extended.errors == []
    assert extended.nodes[f"map:{FREE_MAP}"].block == "crank-cam"
    assert set(extended.block("crank-cam").maps) == existing_maps | {f"map:{FREE_MAP}"}


@pytest.mark.slow
def test_specification_support_is_load_bearing(tmp_path, tracked):
    """Every step that no ledger relation covers names a specification."""
    text = _source_text()
    stripped = re.sub(r"(?m)^specs = \[[^\]]*\]\n", "", text)
    assert stripped != text
    broken = _rewritten(tmp_path, stripped)
    unsupported = [item for item in broken.errors if "has no ledger relation" in item]
    declared = [
        step
        for chain in tracked.chains
        for step in chain.steps
        if step.support == "specification"
    ]
    assert len(unsupported) == len(declared) > 0
    assert broken.errors == unsupported


@pytest.mark.slow
def test_a_step_cycle_fails_the_gate(tmp_path, tracked):
    # An appended step table belongs to the last chain of the source.
    chain = tracked.chains[-1]
    step = chain.steps[0]
    reversed_step = (
        "\n[[chain.step]]\n"
        f'from = "{tracked.nodes[step.target].addr}"\n'
        f'to = "{tracked.nodes[step.source].addr}"\n'
        f'effect = "{step.effect}"\n'
        'sign = "none"\n'
        f'via = ["{tracked.nodes[step.via[0]].addr}"]\n'
    )
    broken = _rewritten(tmp_path, _source_text() + reversed_step)
    assert any("steps form a cycle" in item for item in broken.errors)


def test_sign_composition():
    assert architecture.combine_sign("positive", "positive") == "positive"
    assert architecture.combine_sign("negative", "negative") == "positive"
    assert architecture.combine_sign("positive", "negative") == "negative"
    assert architecture.combine_sign("none", "positive") == "none"
    assert architecture.merge_signs(["positive", "positive"]) == "positive"
    assert architecture.merge_signs(["positive", "negative"]) == "mixed"
    assert architecture.merge_signs(["positive", "none"]) == "mixed"
    assert architecture.merge_signs([]) is None


@pytest.mark.slow
@pytest.mark.parametrize("chain_id, addr, sign", IMPACT_CLAIMS)
def test_chain_impact_states_the_direction(tracked, chain_id, addr, sign):
    chain = next(item for item in tracked.chains if item.id == chain_id)
    impact = chain.impact[_node_id(tracked, addr)]
    assert impact["sign"] == sign
    steps = [chain.steps[index] for index in impact["steps"]]
    assert steps and all(step.effect in architecture.EFFECTS for step in steps)


@pytest.mark.slow
def test_the_output_carries_no_impact_of_its_own(tracked):
    for chain in tracked.chains:
        assert chain.output not in chain.impact


@pytest.mark.slow
@pytest.mark.graph
def test_atlas_ships_the_gated_architecture(atlas, tracked):
    assert set(atlas['architectures']) == SHARED_VIEWS
    home = atlas['architectures']['JK08A']
    assert len(home['blocks']) == len(tracked.blocks)
    assert len(home['endpoints']) == len(tracked.endpoints)
    assert len(home['chains']) == len(tracked.chains)
    assert sum(len(chain['steps']) for chain in home['chains']) == sum(
        len(chain.steps) for chain in tracked.chains
    )
    assert (
        f"JK08A={len(tracked.blocks)} blocks, {len(tracked.chains)} chains"
        in build.summary(atlas)
    )
    document, files, manifest = build.build_bundle_files(atlas)
    assert "arch-canvas" in document
    assert set(manifest["chunks"]["architectures"]) == SHARED_VIEWS
    for rel_path in manifest["chunks"]["architectures"].values():
        assert rel_path in files


@pytest.mark.slow
@pytest.mark.graph
def test_every_rom_binds_the_architecture(atlas):
    bindings = {rom["id"]: rom["architecture"] for rom in atlas["roms"]}
    assert set(bindings) == set(ROM_BINDINGS)
    for rom, layout in ROM_BINDINGS.items():
        view = atlas['architectures'][bindings[rom]['source']]
        assert bindings[rom] == {'source': view['id'], 'mode': 'layout', 'layout': layout,
                                 'image': rom}
        assert view['id'] == '+'.join(view['images']) and rom in view['images']
        assert view['image'] == (rom if view['images'] == [rom] else None)
        assert view['layout'] == layout
        for node in view['nodes']:
            binding = node['meta']['binding']
            assert binding['layout'] == layout
            assert binding['image'] == view['image']
            assert not binding['images'] or rom in binding['images']
            assert binding['symbol'] == f'{layout}-{node["addr"]}/{node["meta"]["kbKind"]}'
        for chain in view['chainAvailability']:
            if chain['missing']:
                assert chain['id'] not in {item['id'] for item in view['chains']}


@pytest.mark.slow
@pytest.mark.graph
def test_catalog_scope_and_map_only_blocks_on_registered_roms(atlas):
    for view in atlas['architectures'].values():
        ids = {chain['id'] for chain in view['chainAvailability']}
        if view['layout'] in {'7mfk', 'jk00c', 'jk00d'}:
            assert all('vvel' not in chain_id.split('-') for chain_id in ids)
            assert all(chain['home'] != 'jk78c' for chain in view['chainAvailability']
                       if chain['missing'])
        if view['layout'] == '1nd':
            assert all(f'{chain_id.removesuffix("-1me3b")}-1nd' not in ids
                       for chain_id in ids if chain_id.endswith('-1me3b'))

    # JK78C vvel and 1EK7A limiters have bound functions and render as graph blocks,
    # while JL20A fuel-closed-loop remains a map-only inventory block.
    for rom, block_id in [('JK78C', 'vvel'), ('1EK7A', 'limiters')]:
        view = atlas['architectures'][rom]
        block = next(block for block in view['blocks'] if block['id'] == block_id)
        assert 'inventory' not in block
        assert any(view['nodes'][i]['kind'] == 'function' for i in block['members'])
        assert any(view['nodes'][i]['kind'] == 'map' for i in block['members'])

    view = atlas['architectures']['JL20A']
    block = next(block for block in view['blocks'] if block['id'] == 'fuel-closed-loop')
    assert any(view['nodes'][index]['kind'] == 'map' for index in block['inventory'])


@pytest.mark.parametrize("script", build.SCRIPTS)
def test_browser_script_syntax(script):
    result = subprocess.run(["node", "--check", build.HERE / script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.slow
@pytest.mark.graph
def test_coverage_agrees_with_the_bound_nodes_of_each_view(atlas):
    coverage = atlas['coverage']
    assert coverage['layouts'] == sorted(set(ROM_BINDINGS.values()))
    bound = set('SCDPB')
    for rom in atlas['roms']:
        view = atlas['architectures'][rom['architecture']['source']]
        column = coverage['layouts'].index(view['layout'])
        nodes = {(node.get('block'), node['meta']['binding']['meaning']) for node in view['nodes']}
        # A block member keeps the block of its meaning; other nodes take a derived block.
        members = {(node['block'], node['meta']['binding']['meaning']) for node in view['nodes']
                   if node.get('pinned') and node['kind'] in ('function', 'map', 'axis', 'signal')}
        listed = set()
        for block, entries in coverage['blocks'].items():
            for entry in entries:
                assert len(entry['states']) == len(coverage['layouts'])
                assert set(entry['states']) <= set(coverage['states'])
                images = entry.get('images', {}).get(view['layout'])
                if entry['states'][column] in bound and (not images or rom['id'] in images):
                    listed.add((block, entry['meaning']))
        assert members <= listed <= nodes


@pytest.mark.slow
@pytest.mark.graph
def test_chain_steps_carry_their_unresolved_semantic_review(atlas, tmp_path):
    for view in atlas['architectures'].values():
        steps = [step for chain in view['chains'] for step in chain['steps']]
        research = [step['research'] for step in steps if 'research' in step]
        assert all(item['state'] == 'unresolved' for item in research)

    record = {
        'state': 'unresolved',
        'source_commit': '0' * 40,
        'source_path': 'kb/chain/probe.toml',
        'source_sha256': '1' * 64,
        'order': 1,
        'step_sha256': '2' * 64,
        'original': '{}',
    }
    table = (
        '\n[chain.step.research]\n'
        f'state = "{record["state"]}"\n'
        f'source_commit = "{record["source_commit"]}"\n'
        f'source_path = "{record["source_path"]}"\n'
        f'source_sha256 = "{record["source_sha256"]}"\n'
        f'order = {record["order"]}\n'
        f'step_sha256 = "{record["step_sha256"]}"\n'
        f'original = "{record["original"]}"\n'
    )
    valid_dir = tmp_path / 'valid'
    valid_dir.mkdir()
    carried = _rewritten(valid_dir, _source_text() + table)
    assert carried.errors == []
    exported = carried.export()
    exported_research = [
        step['research']
        for chain in exported['chains']
        for step in chain['steps']
        if 'research' in step
    ]
    assert record in exported_research

    invalid_dir = tmp_path / 'invalid'
    invalid_dir.mkdir()
    invalid = _rewritten(
        invalid_dir,
        _source_text() + table.replace('state = "unresolved"', 'state = "resolved"', 1),
    )
    assert any('.research needs one unresolved source-bound record' in err for err in invalid.errors)


@pytest.mark.slow
@pytest.mark.graph
def test_same_layout_images_keep_exact_mode_byte_applicability(atlas):
    sources = {rom['id']: rom['architecture']['source'] for rom in atlas['roms']}
    for rom in ('JK08A', 'JK00A', 'JK03A', 'JK03B'):
        view = atlas['architectures'][sources[rom]]
        nodes = {node['meta']['binding']['meaning']: node for node in view['nodes']}
        assert ('bfs_mode_flags/tbl' in nodes) == (rom == 'JK08A')
        if rom == 'JK08A':
            assert nodes['bfs_mode_flags/tbl']['meta']['binding']['images'] == ['JK08A']
        assert 'bfs_upper_limit_raw/ram' in nodes
        objects = next(item['objects'] for item in atlas['roms'] if item['id'] == rom)
        for item in objects:
            binding = item.get('binding')
            if binding:
                assert binding['availability'] == 'bound'
                assert not binding['images'] or rom in binding['images']


def test_manifest_architecture_table_is_validated():
    valid = {'layout': '7mfk'}
    model._check_architecture_table("manifest.toml", valid)
    for table, message in (
        ([], "must be a table"),
        ({}, "fields differ"),
        ({**valid, "extra": 1}, "fields differ"),
        ({'layout': ' '}, "layout"),
        ({'layout': 7}, "layout"),
        ({'source': 'defs/registries/JK08A.architecture.toml', 'mode': 'exact'}, "fields differ"),
    ):
        with pytest.raises(model.ModelError, match=message):
            model._check_architecture_table("manifest.toml", table)


@pytest.mark.slow
@pytest.mark.graph
def test_a_manifest_cannot_borrow_another_layout(tmp_path):
    manifest = model.ROOT / "tools" / "romviz" / "roms" / "JK00A.toml"
    text = manifest.read_text(encoding="utf-8")
    broken = tmp_path / manifest.name
    broken.write_text(
        text.replace('layout = "7mfk"', 'layout = "jk78c"'),
        encoding="utf-8",
    )
    with pytest.raises(model.ModelError, match="belongs to 7mfk, not to jk78c"):
        model.build_rom_model(broken)


def test_an_unavailable_graph_refuses_the_atlas_without_a_legacy_fallback(monkeypatch):
    def unavailable(*args, **kwargs):
        raise KbError('no graph answers', code=6)

    monkeypatch.setattr(graph_atlas, 'snapshot', unavailable)
    with pytest.raises(model.ModelError, match='no graph answers'):
        model.build_rom_model(model.resolve_manifest('JK78C'))


@pytest.mark.slow
def test_command_line_reports_the_model(capsys, tracked):
    assert architecture.main(["check"]) == 0
    printed = capsys.readouterr().out
    assert "architecture JK08A" in printed
    assert "functions placed" in printed
    assert "chain steps" in printed
    pending = {
        block.id
        for block in tracked.blocks
        if block.stage == architecture.UNATTRIBUTED_STAGE
    }
    open_maps = [
        node
        for node in tracked.nodes.values()
        if node.kind == "map" and node.block in pending
    ]
    assert (
        f"maps without a functional role: {len(open_maps)} in stage unattributed"
        in printed
    )


@pytest.mark.slow
def test_command_line_states_the_effect_of_a_table(capsys):
    assert architecture.main(["impact", "0x991a"]) == 0
    printed = capsys.readouterr().out
    assert "chain ignition-advance" in printed
    assert "positive" in printed


@pytest.mark.slow
def test_command_line_walks_a_relation_path(capsys):
    assert architecture.main(["path", "0003de4c", "ffff1702"]) == 0
    printed = capsys.readouterr().out
    assert "-data/writes-> signal ffff1702" in printed


@pytest.mark.slow
def test_command_line_ranks_blocks_for_a_function(capsys):
    assert architecture.main(["suggest", "0003de4c"]) == 0
    printed = capsys.readouterr().out
    assert "engine-speed" in printed


@pytest.mark.slow
def test_command_line_exports_the_model(tmp_path, capsys):
    target = tmp_path / "architecture.json"
    assert architecture.main(["json", "--output", str(target)]) == 0
    exported = json.loads(target.read_text(encoding="utf-8"))
    assert exported["id"] == "JK08A"
    assert exported["blocks"] and exported["chains"] and exported["nodes"]
