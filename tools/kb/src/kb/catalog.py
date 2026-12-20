"""Source-bound parity features, with explicit unresolved ECU requirements."""

from collections import defaultdict
import csv
import hashlib
import json
from pathlib import Path
import re

from kb import repo, store, write
from kb.answer import Answer, DETAIL, FACTS, IDENTITY
from kb.model import Issue
from kb.repo import KbError

PATH = Path('refs/vendor/catalog.csv')
COLUMNS = ('vendor', 'doc', 'section', 'group', 'name', 'dims', 'axis_x', 'axis_y',
           'output', 'origin', 'level', 'concept', 'source', 'note')
IDENTITY_KEYS = ('vendor', 'doc', 'section', 'group', 'name')
DEFAULT_TARGET_NOTE = 'ECU requirements and behavior evidence are unresolved.'


def is_default_planned(entry):
    """Whether a stored target table repeats the implicit L0 planned default."""
    if not isinstance(entry, dict) or entry.get('status') != 'planned':
        return False
    if not set(entry) <= {'layout', 'status', 'note'}:
        return False
    note = entry.get('note', DEFAULT_TARGET_NOTE)
    return note in ('', DEFAULT_TARGET_NOTE)


def _is_default_planned_target(target):
    """Whether a compiled Target repeats the implicit L0 planned default."""
    if target.status != 'planned':
        return False
    if not set(target.props) <= {'note'}:
        return False
    note = target.props.get('note')
    return note is None or note in ('', DEFAULT_TARGET_NOTE, [], [DEFAULT_TARGET_NOTE])


def exact(row):
    return json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def rows(root=repo.ROOT):
    with (root / PATH).open(newline='', encoding='utf-8') as source:
        reader = csv.DictReader(source)
        if tuple(reader.fieldnames or ()) != COLUMNS:
            raise KbError(f'{PATH}: unexpected catalog columns', code=3)
        found = list(reader)
    if any(set(row) != set(COLUMNS) or any(not isinstance(value, str)
                                         for value in row.values()) for row in found):
        raise KbError(f'{PATH}: malformed catalog row', code=3)
    return found


def documents(inventory, layouts=()):
    """Group only declared concepts; unrelated rows retain separate identities."""
    del layouts
    groups = defaultdict(list)
    identities = set()
    for order, row in enumerate(inventory):
        identity = exact({key: row[key] for key in IDENTITY_KEYS})
        if identity in identities:
            raise KbError('catalog contains duplicate entry identities', code=3)
        identities.add(identity)
        concept = row['concept']
        slug = 'parity_' + (concept.replace('-', '_') if concept else digest(identity)[:16])
        if not re.fullmatch(r'[a-z][a-z0-9]*(_[a-z0-9]+)*', slug) or len(slug) > 48:
            raise KbError(f'catalog concept has no valid feature slug: {concept!r}', code=3)
        if groups[slug] and groups[slug][0][0]['concept'] != concept:
            raise KbError(f'distinct catalog concepts collide at {slug}', code=3)
        original = exact(row)
        groups[slug].append((row, {'order': order, 'source': PATH.as_posix(),
                                   'sha256': digest(original), 'original': original}))
    output = {}
    for slug, entries in sorted(groups.items()):
        row = entries[0][0]
        title = row['concept'].replace('-', ' ').capitalize() if row['concept'] else row['name']
        output[slug] = {
            'title': title,
            'summary': 'Competitor inventory: ' + '; '.join(entry['name'] for entry, _ in entries) + '.',
            'acceptance': (
                'Every listed catalog item has explicit ECU meaning bindings and a reviewed '
                'mechanism. Bench or vehicle observations reproduce its documented behavior, '
                'including the named input axes and output quantities where the source states them.'),
            'requirements_state': 'unresolved',
            'vendor': sorted({entry['vendor'] for entry, _ in entries}),
            'catalog': [marker for _, marker in entries],
        }
    return output


def plan(model, root=repo.ROOT, *, layout=None):
    """Prepare catalog features; L0 layouts are planned by default."""
    if layout is not None:
        return {}
    change = write.Change(model, None, root)
    for slug, expected in documents(rows(root)).items():
        path, document = change.designed('feature', slug)
        if document:
            if document.get('catalog') != expected['catalog']:
                raise KbError(f'{path}: catalog identity changes need an explicit owner edit', code=3)
        else:
            document.update(expected)
    return change.texts()


def prune_default_targets(root=repo.ROOT, *, dry_run=False):
    """Strip default-planned target boilerplate from catalog feature files."""
    changes = {}
    removed = 0
    kept_total = 0
    for kind, _, path in store.files(root):
        if kind != 'feature':
            continue
        document = store.load(root, path)
        if not document.get('catalog') or 'target' not in document:
            continue
        targets = document['target']
        kept = [entry for entry in targets if not is_default_planned(entry)]
        stripped = len(targets) - len(kept)
        kept_total += len(kept)
        if not stripped:
            continue
        removed += stripped
        if kept:
            document['target'] = kept
        else:
            document.pop('target', None)
        changes[path] = store.render('feature', document)
    if changes and not dry_run:
        store.write(root, changes)
    return {'files': len(changes), 'removed': removed, 'kept': kept_total}


def check(model, inventory=None):
    """Every exact source row belongs to one feature; L0 targets default to planned."""
    inventory = rows(model.root) if inventory is None else inventory
    l0_layouts = {name for name, info in model.layouts.items() if repo.has_l0(info)}
    selected, issues = {}, []
    for (kind, slug), feature in model.entities.items():
        markers = feature.props.get('catalog') if kind == 'feature' else None
        if markers is None:
            continue
        path, subject = store.path_of('feature', slug).as_posix(), feature.key
        def refuse(message):
            issues.append(Issue('catalog', path, subject, message))
        if not feature.props.get('acceptance') or not feature.props.get('vendor'):
            refuse('catalog feature lacks acceptance or vendor products')
        state = feature.props.get('requirements_state')
        if state not in ('unresolved', 'bound'):
            refuse('catalog requirements_state must be unresolved or bound')
        if state == 'bound' and not feature.refs.get('requires'):
            refuse('bound catalog requirements need explicit ECU references')
        for (owner, target_layout), target in sorted(model.targets.items()):
            if owner == slug and target_layout in l0_layouts and _is_default_planned_target(target):
                refuse(f'omit default planned target on L0 layout {target_layout}')
        if not isinstance(markers, list) or any(not isinstance(marker, dict) for marker in markers):
            refuse('catalog must be an array of source selectors')
            continue
        for marker in markers:
            order = marker.get('order')
            if (type(order) is not int or not 0 <= order < len(inventory)
                    or order in selected):
                refuse('catalog row selector is invalid or duplicated')
                continue
            selected[order] = subject
            original = marker.get('original', '')
            if (marker.get('source') != PATH.as_posix()
                    or not isinstance(original, str)
                    or original != exact(inventory[order])
                    or marker.get('sha256') != digest(original)):
                refuse(f'catalog row {order} differs from its exact source')
    missing = sorted(set(range(len(inventory))) - set(selected))
    if missing:
        issues.append(Issue('catalog', PATH.as_posix(), 'parity catalog',
                            f'{len(missing)} source entries have no feature owner'))
    return issues


def _target_status(model, slug, is_catalog, name):
    target = model.targets.get((slug, name))
    if target is not None:
        return target.status
    if is_catalog and repo.has_l0(model.layouts.get(name)):
        return 'planned'
    return 'no target'


def report(model, layout=None):
    """Catalog and project features, acceptance and explicit status on every layout."""
    if layout is not None and layout not in model.layouts:
        raise KbError(f'no layout {layout}', code=2)
    answer = Answer('kb gaps --catalog --json')
    features = []
    for (kind, slug), entity in sorted(model.entities.items()):
        if kind != 'feature':
            continue
        props = entity.props
        is_catalog = bool(props.get('catalog'))
        selected_layouts = [name for name in model.layouts if layout is None or layout == name]
        features.append(dict(feature=entity.key, title=props.get('title', slug),
                             acceptance=props.get('acceptance', ''), specs=props.get('specs', []),
                             vendor=props.get('vendor', []), entries=len(props.get('catalog', [])),
                             requirements_state=props.get('requirements_state', 'project'),
                             requires=sorted(str(ref) for ref in entity.refs.get('requires', [])),
                             targets={name: _target_status(model, slug, is_catalog, name)
                                      for name in selected_layouts}))
    answer.section(None, IDENTITY, [f'Parity catalog: {len(features)} features; '
                                    f'{sum(item["entries"] for item in features)} competitor entries'])
    for feature in features:
        targets = ', '.join(f'{name} {state}' for name, state in feature['targets'].items())
        answer.section(None, FACTS, [f'{feature["feature"]}: {targets}; '
                                     f'requirements {feature["requirements_state"]}'])
        answer.section(None, DETAIL, [f'  acceptance: {feature["acceptance"] or ", ".join(feature["specs"])}'])
    answer.data = {'features': features,
                   'unresolved_requirements': sum(item['requirements_state'] == 'unresolved'
                                                  for item in features)}
    return answer


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='Maintain parity catalog features.')
    parser.add_argument('--prune-default-targets', action='store_true',
                        help='strip default-planned target boilerplate from catalog features')
    parser.add_argument('--dry-run', action='store_true',
                        help='report counts without modifying files')
    args = parser.parse_args(argv)
    if args.prune_default_targets:
        summary = prune_default_targets(dry_run=args.dry_run)
        print(json.dumps(summary, sort_keys=True))
        return 0
    parser.print_help()
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
