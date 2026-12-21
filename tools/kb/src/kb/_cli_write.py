"""Write-command handlers for `kb.cli`."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from kb import legacy_reservation, repo
from kb.repo import KbError

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence


def _write(
    args: argparse.Namespace,
    ops: Sequence[dict[str, object]],
    root: Path = repo.ROOT,
) -> int:
    """Apply write operations as one change and print the files it writes and
    one line per operation; a dry run prints the diff instead of writing."""
    from kb import cli  # noqa: PLC0415

    change, texts = cli.write.apply(ops, root, dry_run=args.dry_run, log=cli.stderr)
    for path, text in texts.items():
        done = "written" if text is not None else "removed"
        print(f"{path.as_posix()}: {'would be ' + done if args.dry_run else done}")
    for line in change.lines:
        print(line)
    if args.dry_run:
        sys.stdout.write(change.diff(texts))
    return 0


def command_new(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    from kb import cli  # noqa: PLC0415

    place = "symbol" if cli.refs.LOCATION.fullmatch(args.ref.strip()) else "slug"
    return _write(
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


def command_set(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    from kb import cli  # noqa: PLC0415

    keys, unset = cli.write.parse_assignments(args.assignments)
    return _write(
        args,
        [{"cmd": "set", "ref": args.ref, "layout": args.layout, "keys": keys, "unset": unset}],
        root,
    )


def command_retire(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    operation: dict[str, object] = {"cmd": "retire", "ref": args.ref}
    if getattr(args, "withdraw_ledger", None):
        operation["withdraw_ledger"] = args.withdraw_ledger
    return _write(args, [operation], root)


def command_rebase_reviews(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    return _write(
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


def command_family(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    from kb import cli  # noqa: PLC0415

    metadata: dict[str, object] | None = None
    if args.operation == "new":
        metadata = {
            "kind": args.kind,
            "mcu": args.mcu,
            "flash_size": args.flash_size,
            "software_ids": args.software_id,
        }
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
            log=cli.stderr,
        )
    )
    return 0


def command_bind(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    from kb import cli  # noqa: PLC0415

    return _write(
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


def command_absent(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    from kb import cli  # noqa: PLC0415

    return _write(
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


def command_unresolved(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    return _write(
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


def _link_keys(args: argparse.Namespace) -> dict[str, object]:
    from kb import cli  # noqa: PLC0415

    keys, unset = cli.write.parse_assignments(args.assignments)
    if unset:
        raise repo.KbError(f"a link key takes a value: {', '.join(unset)}", code=2)
    return {str(key): value for key, value in keys.items()}


def command_link(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    from kb import cli  # noqa: PLC0415

    return _write(
        args,
        [
            {
                "cmd": "link",
                "meaning": args.meaning,
                "type": args.type,
                "to": args.to,
                "keys": _link_keys(args),
                "evidence": [cli.write.parse_evidence(text) for text in args.evidence or ()],
            }
        ],
        root,
    )


def command_unlink(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    return _write(
        args,
        [
            {
                "cmd": "unlink",
                "meaning": args.meaning,
                "type": args.type,
                "to": args.to,
                "keys": _link_keys(args),
            }
        ],
        root,
    )


def command_set_link(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    from kb import cli  # noqa: PLC0415

    keys, unset = cli.write.parse_assignments(args.assignments)
    selector = {
        name: getattr(args, name) for name in ("slot", "offset") if getattr(args, name) is not None
    }
    return cli._write(  # noqa: SLF001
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


def command_select(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    from kb import cli  # noqa: PLC0415

    keys, unset = cli.write.parse_assignments(args.assignments)
    if unset:
        raise repo.KbError(f"a dependency key takes a value: {', '.join(unset)}", code=2)
    return _write(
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


def command_merge(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    from kb import cli  # noqa: PLC0415

    return _write(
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


def command_rename(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    return _write(args, [{"cmd": "rename", "meaning": args.meaning, "name": args.name}], root)


def command_move(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    from kb import cli  # noqa: PLC0415

    if args.legacy_reservation:
        if args.evidence or args.source or args.level or args.note:
            raise KbError("--legacy-reservation takes no evidence, from, level or note", code=2)
        change, texts = legacy_reservation.apply(
            args.symbol, args.to, root, dry_run=args.dry_run, log=cli.stderr
        )
        for path in texts:
            print(f"{path.as_posix()}: {'would be written' if args.dry_run else 'written'}")
        for line in change.lines:
            print(line)
        if args.dry_run:
            sys.stdout.write(change.diff(texts))
        return 0
    return _write(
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


def command_apply(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    from kb import cli  # noqa: PLC0415

    return _write(args, cli.write.read_batch(Path(args.batch)), root)
