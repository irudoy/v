"""Write-command handlers for `kb.cli`."""

from pathlib import Path
import sys

from kb import repo
from kb.repo import KbError


def _write(args, ops, root=repo.ROOT):
    """Apply write operations as one change and print the files it writes and
    one line per operation; a dry run prints the diff instead of writing."""
    from kb import cli

    change, texts = cli.write.apply(ops, root, dry_run=args.dry_run, log=cli._stderr)
    for path, text in texts.items():
        done = "written" if text is not None else "removed"
        print(f"{path.as_posix()}: {'would be ' + done if args.dry_run else done}")
    for line in change.lines:
        print(line)
    if args.dry_run:
        sys.stdout.write(change.diff(texts))
    return 0


def command_new(args, root=repo.ROOT):
    from kb import cli

    place = "symbol" if cli.refs.LOCATION.fullmatch(args.ref.strip()) else "slug"
    return cli._write(
        args,
        [
            {
                "cmd": "new",
                "kind": args.kind,
                place: args.ref,
                "name": args.name,
                "evidence": [cli.write.parse_evidence(text) for text in args.evidence or ()],
                "level": args.level,
                "note": args.note,
            }
        ],
        root,
    )


def command_set(args, root=repo.ROOT):
    from kb import cli

    keys, unset = cli.write.parse_assignments(args.assignments)
    return cli._write(
        args,
        [{"cmd": "set", "ref": args.ref, "layout": args.layout, "keys": keys, "unset": unset}],
        root,
    )


def command_retire(args, root=repo.ROOT):
    from kb import cli

    operation = {"cmd": "retire", "ref": args.ref}
    if getattr(args, "withdraw_ledger", None):
        operation["withdraw_ledger"] = args.withdraw_ledger
    return cli._write(args, [operation], root)


def command_rebase_reviews(args, root=repo.ROOT):
    from kb import cli

    return cli._write(
        args,
        [
            {
                "cmd": "rebase-reviews",
                "layout": args.layout,
                "from_l0": args.from_l0,
                "reasons_reviewed": args.reasons_reviewed,
            }
        ],
        root,
    )


def command_family(args, root=repo.ROOT):
    from kb import cli

    metadata = None
    if args.operation == "new":
        metadata = dict(
            kind=args.kind, mcu=args.mcu, flash_size=args.flash_size, software_ids=args.software_id
        )
        if args.kind == "exact-code":
            if not args.calibration_region or not args.exact_range:
                raise KbError(
                    "an exact-code family needs calibration region and exact ranges", code=2
                )
            metadata.update(
                calibration_region=args.calibration_region, exact_ranges=args.exact_range
            )
        if args.draft:
            if args.dry_run or args.batch is not None:
                raise KbError("a draft takes neither --dry-run nor an initial batch", code=2)
            print(cli.family.draft(args.family, args.image, args.layout, metadata, root), end="")
            return 0
    print(
        cli.family.apply(
            args.operation,
            args.family,
            args.image,
            args.layout,
            args.census,
            metadata,
            root=root,
            dry_run=args.dry_run,
            batch=getattr(args, "batch", None),
            log=cli._stderr,
        )
    )
    return 0


def command_bind(args, root=repo.ROOT):
    from kb import cli

    return cli._write(
        args,
        [
            {
                "cmd": "bind",
                "meaning": args.meaning,
                "symbol": args.symbol,
                "evidence": [cli.write.parse_evidence(text) for text in args.evidence or ()],
                "from": args.source,
                "level": args.level,
                "note": args.note,
            }
        ],
        root,
    )


def command_absent(args, root=repo.ROOT):
    from kb import cli

    return cli._write(
        args,
        [
            {
                "cmd": "absent",
                "meaning": args.meaning,
                "layout": args.layout,
                "evidence": [cli.write.parse_evidence(text) for text in args.evidence],
                "note": args.note,
            }
        ],
        root,
    )


def command_unresolved(args, root=repo.ROOT):
    from kb import cli

    return cli._write(
        args,
        [
            {
                "cmd": "unresolved",
                "meaning": args.meaning,
                "layout": args.layout,
                "from": args.source,
                "method": args.method,
                "target": args.target,
                "count": args.count,
                "candidate": args.candidate,
                "note": args.note,
            }
        ],
        root,
    )


def _link_keys(args):
    from kb import cli

    keys, unset = cli.write.parse_assignments(args.assignments)
    if unset:
        raise repo.KbError(f"a link key takes a value: {', '.join(unset)}", code=2)
    return keys


def command_link(args, root=repo.ROOT):
    from kb import cli

    return cli._write(
        args,
        [
            {
                "cmd": "link",
                "meaning": args.meaning,
                "type": args.type,
                "to": args.to,
                "keys": cli._link_keys(args),
                "evidence": [cli.write.parse_evidence(text) for text in args.evidence or ()],
            }
        ],
        root,
    )


def command_unlink(args, root=repo.ROOT):
    from kb import cli

    return cli._write(
        args,
        [
            {
                "cmd": "unlink",
                "meaning": args.meaning,
                "type": args.type,
                "to": args.to,
                "keys": cli._link_keys(args),
            }
        ],
        root,
    )


def command_set_link(args, root=repo.ROOT):
    from kb import cli

    keys, unset = cli.write.parse_assignments(args.assignments)
    selector = {
        name: getattr(args, name) for name in ("slot", "offset") if getattr(args, name) is not None
    }
    return cli._write(
        args,
        [
            {
                "cmd": "set-link",
                "meaning": args.meaning,
                "type": args.type,
                "to": args.to,
                "selector": selector,
                "keys": keys,
                "unset": unset,
            }
        ],
        root,
    )


def command_select(args, root=repo.ROOT):
    from kb import cli

    keys, unset = cli.write.parse_assignments(args.assignments)
    if unset:
        raise repo.KbError(f"a dependency key takes a value: {', '.join(unset)}", code=2)
    return cli._write(
        args,
        [
            {
                "cmd": "select",
                "meaning": args.meaning,
                "registry": args.registry,
                "order": args.order,
                "dependency": keys,
            }
        ],
        root,
    )


def command_merge(args, root=repo.ROOT):
    from kb import cli

    return cli._write(
        args,
        [
            {
                "cmd": "merge",
                "meaning": args.meaning,
                "other": args.other,
                "evidence": [cli.write.parse_evidence(text) for text in args.evidence or ()],
                "from": args.source,
            }
        ],
        root,
    )


def command_rename(args, root=repo.ROOT):
    from kb import cli

    return cli._write(args, [{"cmd": "rename", "meaning": args.meaning, "name": args.name}], root)


def command_move(args, root=repo.ROOT):
    from kb import cli

    if args.legacy_reservation:
        if args.evidence or args.source or args.level or args.note:
            raise KbError("--legacy-reservation takes no evidence, from, level or note", code=2)
        from kb import legacy_reservation

        change, texts = legacy_reservation.apply(
            args.symbol, args.to, root, dry_run=args.dry_run, log=cli._stderr
        )
        for path in texts:
            print(f"{path.as_posix()}: {'would be written' if args.dry_run else 'written'}")
        for line in change.lines:
            print(line)
        if args.dry_run:
            sys.stdout.write(change.diff(texts))
        return 0
    return cli._write(
        args,
        [
            {
                "cmd": "move",
                "symbol": args.symbol,
                "to": args.to,
                "evidence": [cli.write.parse_evidence(text) for text in args.evidence or ()],
                "from": args.source,
                "level": args.level,
                "note": args.note,
            }
        ],
        root,
    )


def command_apply(args, root=repo.ROOT):
    from kb import cli

    return cli._write(args, cli.write.read_batch(Path(args.batch)), root)
