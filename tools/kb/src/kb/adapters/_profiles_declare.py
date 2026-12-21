"""Declaration and relation passes for `kb.adapters.profiles`."""

from collections import defaultdict

from kb.adapters import layouts


def key_kind(b, entries, words=frozenset()):
    """The kind of a symbol-table key: `tbl` for a map family, `hook` when a
    feature redirects the word at every address of the key, as the hook
    symbols or the (layout, address) `words` state, else the kind of the
    symbols registered at its addresses, else the kind its addresses admit."""
    from kb.adapters import profiles

    if any(table == "map_families" for _, _, table, _ in entries):
        return "tbl"
    kinds = [
        {key.kind for key in b.at(layout, address)}
        | ({"hook"} if (layout, address) in words else set())
        for layout, address, _, _ in entries
    ]
    if all("hook" in found for found in kinds):
        return "hook"
    registered = set().union(*kinds) - {"hook"}
    for kind in profiles.KIND_ORDER:
        if kind in registered:
            return kind
    if any(b.is_function(layout, address) for layout, address, _, _ in entries):
        return "fn"
    spaces = {b.space(layout, address) for layout, address, _, _ in entries}
    if spaces == {"ram"}:
        return "ram"
    if spaces == {"io"}:
        return "reg"
    if spaces == {"rom"}:
        inside = any(b.rom_data_kind(layout, address) == "tbl" for layout, address, _, _ in entries)
        return "tbl" if inside else "const"
    return None


def declare(b, root):
    from kb.adapters import profiles

    facts = profiles.Profiles(b, root)
    b.stash[profiles.__name__] = facts
    targets = defaultdict(dict)
    layouts.declare_words(b, facts.words, targets, facts.canonical_map_keys)
    _declare_dids(b, facts, targets)
    keys = _declare_keys(b, facts, targets)
    _declare_telemetry(b, facts, targets)
    unavailable = _declare_profiles(b, facts, targets)
    _declare_rows(b, facts, keys, targets)
    _declare_unavailable(b, unavailable)
    for (feature, layout), props in sorted(targets.items()):
        b.entity("feature", feature, profiles.PROFILES.as_posix())
        status = props.pop("status", "supported")
        srcs = props.pop("src", None) or {profiles.PROFILES.as_posix()}
        target = b.target(feature, layout, sorted(srcs)[0], status=status, props=props)
        target.sources.update(srcs)


def _declare_dids(b, facts, targets):
    from kb.adapters import profiles

    src = profiles.PROFILES.as_posix()
    layouts.declare_dids(
        b,
        [
            (layout, name, did, pointer, target, width, src)
            for layout, (rom, profile) in facts.profiles.items()
            for name, (did, pointer, target, width) in profile.get(
                "rolling_diagnostics", {}
            ).items()
        ],
        targets,
    )


def _entry(targets, feature, layout, src):
    """The keys of the target of a feature on a layout, which `src` states."""
    entry = targets[(feature, layout)]
    entry.setdefault("src", set()).add(src)
    return entry


def _declare_keys(b, facts, targets):
    """Symbols of the symbol-table keys, and the keys of the symbol tables of
    the targets; returns {(layout, key): symbol key}."""
    from kb.adapters import profiles

    entries, values = facts.key_entries()
    found = {}
    for name, rows in sorted(entries.items()):
        kind = key_kind(b, rows, facts.all_words)
        if kind is None:
            b.issue("symbols", rows[0][3], name, "the addresses of the key lie in different spaces")
            continue
        group = (kind, "key", name)
        if name in profiles.RECORDS:
            b.props(group, {"storage": profiles.RECORD_STORAGE}, rows[0][3])
        home = {address for layout, address, _, _ in rows if layout == profiles.CANONICAL}
        for layout, address, table, src in rows:
            role = facts.roles.get((layout, name))
            if role is None and kind == "reg" and home and address not in home:
                found[(layout, name)] = key = b.symbol(
                    layout, kind, address, src, group=(kind, "register", address)
                )
                targets[(profiles.TABLE_FEATURE[table], layout)].setdefault("roles", {}).setdefault(
                    name, {}
                )["symbol"] = key
                continue
            if role is None:
                found[(layout, name)] = key = b.symbol(layout, kind, address, src, group=group)
                if table in profiles.KEY_TABLE:
                    _entry(targets, profiles.TABLE_FEATURE[table], layout, src).setdefault(
                        profiles.KEY_TABLE[table], {}
                    )[name] = key
                continue
            if address != role[0]:
                b.issue(
                    "audit",
                    src,
                    f"{name}@{layout}",
                    f"address {address:08x} disagrees with the role row {role[0]:08x}",
                )
            found[(layout, name)] = key = b.symbol(layout, kind, address, src)
            targets[(profiles.TABLE_FEATURE[table], layout)].setdefault("roles", {}).setdefault(
                name, {}
            )["symbol"] = key
        # A key of the canonical layout names a meaning that several keys join.
        canonical = any(layout == profiles.CANONICAL for layout, _, _, _ in rows)
        b.name(group, name, "symbol_key", rows[0][3], rank=0 if canonical else 1)
    for layout, items in values.items():
        for name, (value, src) in items.items():
            if name in profiles.CAN_KEYS:
                _entry(targets, "can_telemetry", layout, src)[name] = value
                continue
            key = found.get((layout, profiles.ROM_BYTES[name]))
            if key is None:
                b.issue(
                    "references",
                    src,
                    f"{name}@{layout}",
                    f"no {profiles.ROM_BYTES[name]} symbol for its image bytes",
                )
                continue
            b.symbol(
                layout,
                key.kind,
                key.address,
                src,
                evidence=[
                    {
                        "kind": "rom-bytes",
                        "supports": "identity",
                        "at": key.location,
                        "value": f"{value:08x}",
                        "note": name,
                    }
                ],
            )
    return found


def _declare_telemetry(b, facts, targets):
    """Symbols of the telemetry sources: the source meaning of the field, or
    the symbol that fills the role of the field on the layout."""
    from kb.adapters import profiles

    src = profiles.PROFILES.as_posix()
    for layout, (rom, profile) in sorted(facts.profiles.items()):
        for field, address in profile.get("telemetry_sources", {}).items():
            kind = b.data_kind(layout, address)
            if kind is None:
                b.issue(
                    "symbols",
                    src,
                    f"{field}@{layout}",
                    "a telemetry source outside RAM and the peripherals",
                )
                continue
            role = facts.roles.get((layout, field))
            if role is not None:
                if address != role[0]:
                    b.issue(
                        "audit",
                        src,
                        f"{field}@{layout}",
                        f"address {address:08x} disagrees with the role row {role[0]:08x}",
                    )
                targets[("can_telemetry", layout)].setdefault("roles", {}).setdefault(field, {})[
                    "symbol"
                ] = b.symbol(layout, kind, address, src)
                continue
            group = (kind, "field", field)
            b.symbol(layout, kind, address, src, group=group, strength="field")
            b.name(group, field.removesuffix("_raw"), "field", src)


def _declare_unavailable(b, pending):
    """Statuses of the source meanings of the fields that a profile lists as
    unavailable and no correspondence row states."""
    from kb.adapters import profiles

    for layout, field, text, path, key in pending:
        kind = "reg" if ("reg", "field", field) in b.group_kind else "ram"
        b.status(
            (kind, "field", field),
            layout,
            profiles._state(text),
            path,
            props={"note": text},
            evidence=[
                {"kind": "registry", "supports": "identity", "path": path, "key": key, "note": text}
            ],
        )


def _declare_profiles(b, facts, targets):
    """Keys of the feature targets; returns the unavailable fields that no
    correspondence row states."""
    from kb.adapters import profiles

    src = profiles.PROFILES.as_posix()
    pending = []
    for layout, (rom, profile) in sorted(facts.profiles.items()):
        runtime = _entry(targets, profiles.RUNTIME, layout, src)
        runtime.update(
            {
                key: profiles._value(key, profile[key])
                for key in profiles.RUNTIME_KEYS
                if key in profile
            }
        )
        for key in profiles.MAP_KEYS:
            if key in profile:
                _entry(targets, "map_switching", layout, src)[key] = profiles._value(
                    key, profile[key]
                )
        for feature, supported in profile.get("capabilities", {}).items():
            _entry(targets, feature, layout, src)["status"] = (
                "supported" if supported else "unsupported"
            )
        unavailable = profile.get("telemetry_unavailable", [])
        evidence = profile.get("evidence", {})
        for topic, text in evidence.items():
            feature = profiles.EVIDENCE.get(topic)
            if feature is None:
                b.issue("schema", src, f"profile.{rom}.evidence", f"unknown topic {topic}")
                continue
            _entry(targets, feature, layout, src).setdefault("basis", {})[topic] = text
        rows = {
            row["key"]: row
            for row in facts.rows.get(layout, ("", []))[1]
            if row["domain"] == "telemetry"
        }
        for field in unavailable:
            row = rows.get(field)
            if row is not None and row["status"] == "unsupported":
                continue
            pending.append(
                (
                    layout,
                    field,
                    evidence.get("telemetry", ""),
                    src,
                    f"profile.{rom}.telemetry_unavailable",
                )
            )
    return pending


def _declare_rows(b, facts, keys, targets):
    from kb.adapters import profiles

    for layout, (path, rows) in sorted(facts.rows.items()):
        if layout not in b.layouts:
            b.issue("schema", path, layout, "a correspondence file of an unknown layout")
            continue
        rom, profile = facts.profiles.get(layout, (None, {}))
        for number, row in enumerate(rows, start=2):
            subject = f"{row['domain']}:{row['key']}"
            where = f"{path}:{number}"
            domain, status, text = row["domain"], row["status"], row["evidence"]
            source, target = profiles._hex(row["source"]), profiles._hex(row["target"])
            feature = profiles.DOMAIN_FEATURE.get(domain)
            if domain == "capability":
                _entry(targets, row["key"], layout, path)["note"] = text
                continue
            if feature is None:
                b.issue("schema", where, subject, f"unknown domain {domain}")
                continue
            entry = _entry(targets, feature, layout, path)
            if domain == "allocation":
                _allocation(b, targets, layout, profile, row, path, where, subject, source, target)
                continue
            if domain in profiles.HOOK_DOMAINS:
                _hook_row(b, facts, targets, layout, row, path, where, subject, source, target)
                continue
            if row["key"] in profiles.CAN_KEYS:
                _can_key(b, facts, targets, layout, row, path, where, subject, source, target)
                continue
            known = keys.get((layout, row["key"])) or keys.get((profiles.CANONICAL, row["key"]))
            kind = known.kind if known else _row_kind(b, domain, layout, source, target)
            if kind is None:
                b.issue("symbols", where, subject, "no kind for the row's addresses")
                continue
            if facts.roles.get((layout, row["key"]), (None, None))[1] is row:
                role = entry.setdefault("roles", {}).setdefault(row["key"], {})
                right = b.symbol(layout, kind, target, path)
                role.update({"symbol": right, "note": text})
                left = None
                if source is not None and domain == "telemetry":
                    left = b.symbol(
                        profiles.CANONICAL,
                        kind,
                        source,
                        path,
                        group=(kind, "field", row["key"]),
                        strength="field",
                    )
                elif source is not None:
                    left = b.symbol(
                        profiles.CANONICAL, kind, source, path, group=(kind, "key", row["key"])
                    )
                facts.resolved.append(profiles.Row(layout, path, row, left, right, role=True))
                continue
            if domain == "telemetry":
                group, strength = (kind, "field", row["key"]), "field"
                b.name(group, row["key"].removesuffix("_raw"), "field", path)
            else:
                group, strength = (kind, "key", row["key"]), "key"
                b.name(group, row["key"], "symbol_key", path, rank=1)
            left = right = None
            if source is not None:
                left = b.symbol(
                    profiles.CANONICAL, kind, source, path, group=group, strength=strength
                )
            if target is not None:
                right = b.symbol(
                    layout, kind, target, path, group=group, strength=strength, props={"note": text}
                )
                if row["stock"]:
                    b.symbol(
                        layout,
                        kind,
                        target,
                        path,
                        evidence=[
                            {
                                "kind": "rom-bytes",
                                "supports": "identity",
                                "at": right.location,
                                "value": row["stock"],
                                "note": row["key"],
                            }
                        ],
                    )
            facts.resolved.append(profiles.Row(layout, path, row, left, right))
            if row["variant"]:
                if right is None:
                    b.issue("schema", where, subject, "a variant without a target")
                else:
                    entry.setdefault("variants", []).append(
                        {"symbol": right, "variant": row["variant"]}
                    )
            if status == "unsupported":
                if domain in profiles.MAP_DOMAINS and left is None:
                    b.issue("schema", where, subject, "an unsupported map row without a source")
                elif domain in profiles.MAP_DOMAINS:
                    entry.setdefault("unsupported", []).append({"symbol": left, "note": text})
                b.status(
                    group,
                    layout,
                    profiles._state(text),
                    path,
                    props={"note": text},
                    evidence=[
                        {
                            "kind": "registry",
                            "supports": "identity",
                            "path": path,
                            "key": subject,
                            "note": text,
                        }
                    ],
                    yields=domain in profiles.MAP_DOMAINS,
                )
                continue
            if (
                domain in profiles.REQUIRING
                and right is not None
                and (layout, row["key"]) not in keys
            ):
                entry.setdefault("requires", []).append(right)
            if left is not None and right is not None:
                b.join(left, right, where, "homology" if status == "mapped" else "role")


def _row_kind(b, domain, layout, source, target):
    from kb.adapters import profiles

    if source is None and target is None:
        return None
    if domain == "telemetry":
        return (
            b.data_kind(layout, target)
            if target is not None
            else b.data_kind(profiles.CANONICAL, source)
        )
    if domain in profiles.MAP_DOMAINS:
        return "tbl"
    found = {key.kind for key in b.at(layout, target)} if target is not None else set()
    if source is not None:
        found |= {key.kind for key in b.at(profiles.CANONICAL, source)}
    for kind in profiles.KIND_ORDER:
        if kind in found:
            return kind
    address, where = (target, layout) if target is not None else (source, profiles.CANONICAL)
    if b.is_function(where, address):
        return "fn"
    return b.data_kind(where, address) or b.rom_data_kind(where, address)


def _allocation(b, targets, layout, profile, row, path, where, subject, source, target):
    """The text of an allocation row in `notes` of the `runtime` target, and
    its source as the `7mfk` bound of its key."""
    from kb.adapters import profiles

    name = row["key"]
    stated = profile.get(name)
    if stated is not None and stated != target:
        b.issue(
            "audit", where, subject, f"target {target:08x} disagrees with the profile {stated:08x}"
        )
    _entry(targets, profiles.RUNTIME, layout, path).setdefault("notes", {})[name] = row["evidence"]
    if source is None:
        return
    canonical = _entry(targets, profiles.RUNTIME, profiles.CANONICAL, path)
    if canonical.setdefault(name, profiles._value(name, source)) != profiles._value(name, source):
        b.issue(
            "audit",
            where,
            subject,
            f"source {source:08x} disagrees with {canonical[name]} of {profiles.CANONICAL}",
        )


def _can_key(b, facts, targets, layout, row, path, where, subject, source, target):
    """The text of a row of a `can_telemetry` number in `notes` of its target;
    the target and the source of the row agree with the numbers of the
    layout and of `7mfk`."""
    from kb.adapters import profiles

    name = row["key"]
    stated = targets[("can_telemetry", layout)].get(name)
    if stated is not None and stated != target:
        b.issue("audit", where, subject, f"target {target:x} disagrees with the profile {stated:x}")
    canonical = facts.canonical_numbers().get(name)
    if canonical is not None and source is not None and canonical != source:
        b.issue(
            "audit",
            where,
            subject,
            f"source {source:x} disagrees with {canonical:x} of {profiles.CANONICAL}",
        )
    _entry(targets, "can_telemetry", layout, path).setdefault("notes", {})[name] = row["evidence"]


def _hook_row(b, facts, targets, layout, row, path, where, subject, source, target):
    """The text of the row of the first feature that redirects a word is the
    note of its symbol, and the text of a later feature the `note` of the hook
    key in the target of that feature."""
    from kb.adapters import profiles

    hooks = facts.words.get((layout, target))
    if not hooks:
        b.issue("references", where, subject, f"no hook of the profile at {target:08x}")
        return
    stock = profiles._hex(row["stock"])
    if stock is not None and stock != facts.stock((layout, target)):
        b.issue(
            "audit",
            where,
            subject,
            f"stock {stock:08x} disagrees with the profile {facts.stock((layout, target)):08x}",
        )
    feature = profiles.DOMAIN_FEATURE[row["domain"]]
    hook = next((hook for hook in hooks if hook.feature == feature), None)
    if hook is None or hook.key != row["key"]:
        b.issue("references", where, subject, f"no {feature} hook {row['key']} at {target:08x}")
        return
    if hook is hooks[0]:
        key = b.symbol(layout, "hook", target, path, props={"note": row["evidence"]})
    else:
        key = b.symbol(layout, "hook", target, path)
        entry = _entry(targets, feature, layout, path)
        entry["hooks"][hook.key]["note"] = row["evidence"]
    other = None
    if source is not None and source in facts.canonical_words:
        other = b.symbol(profiles.CANONICAL, "hook", source, path)
        b.join(other, key, where, "homology" if row["status"] == "mapped" else "role")
    facts.resolved.append(profiles.Row(layout, path, row, other, key, hook=hook))


def relate(b, root):
    from kb.adapters import profiles

    facts = b.stash.get(profiles.__name__)
    if facts is not None:
        layouts.link_words(b, facts.words)
