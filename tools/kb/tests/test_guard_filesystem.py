"""Filesystem operand contracts through complete Guard decisions."""

from contextlib import ExitStack
from pathlib import Path
import os
import shlex
from unittest import mock

from kb import project
from tools.kb.tests.test_guard import GuardCase


class FilesystemOperandTest(GuardCase):
    READERS = ("cat", "head", "tail", "cut -f1", "sort", "wc", "ls", "find",
               "less", "more", "od", "xxd", "strings")
    WRITERS = ("cp -- open.txt {path}", "mv -- open.txt {path}",
               "rm -- {path}", "tee -- {path}", "touch -- {path}",
               "truncate -s 0 -- {path}", "install -- open.txt {path}")

    def decision(self, command, environment=None):
        # Fixtures contain synthetic guarded files. Decisions must not execute
        # a filesystem command or consume any of those files' contents.
        original_open = Path.open

        def checked_open(path, mode="r", *args, **kwargs):
            if mode != "r" or self.guard.guarded(self.guard.relative(str(path))):
                raise AssertionError("no guarded content access")
            # Open-read projections expose section markers to the guard.
            return original_open(path, mode, *args, **kwargs)

        with ExitStack() as stack:
            baseline = {name: "" for name in project.hook.PAGER_ENV}
            baseline.update(environment or {})
            stack.enter_context(mock.patch.dict(os.environ, baseline))
            stack.enter_context(mock.patch("subprocess.run", side_effect=AssertionError("inspection only")))
            stack.enter_context(mock.patch.object(Path, "open", checked_open))
            return self.denied("Bash", command=command)

    def alias(self, name, target):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(self.root / target)
        return shlex.quote(name)

    def reader_command(self, program, operand):
        # find still recognizes expression primaries after its option
        # terminator; an explicit relative path avoids that ambiguity.
        return f"{program} -- {'./' if program == 'find' else ''}{operand}"

    def test_terminator_preserves_every_filename_spelling_for_readers_and_writers(self):
        for index, target in enumerate(("kb/names.csv", "l0/7mfk/funcs.csv", "defs/JK08A.xml")):
            for spelling in (f"-guard-{index}", f"--lines=open-{index}.txt", f"-n{index}"):
                operand = self.alias(spelling, target)
                for program in self.READERS:
                    command = self.reader_command(program, operand)
                    with self.subTest(command=command):
                        self.assertIsNotNone(self.decision(command))
                for template in self.WRITERS:
                    command = template.format(path=operand)
                    with self.subTest(command=command):
                        self.assertIsNotNone(self.decision(command))

    def test_unguarded_dash_prefixed_names_remain_files_after_terminator(self):
        for spelling in ("-input", "-n", "--lines=kb/names.csv", "--output=kb/names.csv"):
            operand = self.alias(spelling, "open.txt")
            for program in self.READERS:
                command = self.reader_command(program, operand)
                with self.subTest(command=command):
                    self.assertIsNone(self.decision(command))
            for template in self.WRITERS:
                command = template.format(path=operand)
                with self.subTest(command=command):
                    self.assertIsNone(self.decision(command))

    def test_preterminator_data_values_keep_their_roles(self):
        operand = self.alias("-input", "kb/names.csv")
        for prefix in ("head -n 2", "tail -c 3", "cut -d kb -f1", "sort -t kb -k 1"):
            with self.subTest(prefix=prefix):
                self.assertIsNotNone(self.decision(f"{prefix} -- {operand}"))
                self.assertIsNone(self.decision(f"{prefix} -- open.txt"))

    def test_profile_inventory_and_unknown_long_prefixes_are_closed(self):
        profiles = project.hook.filesystem_profiles()
        expected = {command.split()[0] for command in (*self.READERS, *self.WRITERS)}
        self.assertEqual(set(profiles), expected)
        for program, profile in profiles.items():
            accepted = profile["flags"] | profile["data"] | profile["files"]
            for option in ("--not-registered=open.txt", "-Z"):
                with self.subTest(program=program, option=option):
                    self.assertIsNotNone(self.decision(f"{program} {option} open.txt"))
            for option in accepted:
                if option.startswith("--"):
                    if option in profile["flags"] | profile["data"]:
                        self.assertFalse(any(name.startswith(option) and name != option
                                             for name in profile["files"]))
                    for length in range(3, len(option)):
                        prefix = option[:length]
                        if prefix in accepted:
                            continue
                        for separator in ("=", " "):
                            command = f"{program} {prefix}{separator}open.txt"
                            with self.subTest(command=command):
                                self.assertIsNotNone(self.decision(command))
            for option in profile["data"] | profile["files"]:
                with self.subTest(program=program, missing_value=option):
                    self.assertIsNotNone(self.decision(f"{program} {option}"))

    def test_open_projection_is_readable_and_cannot_be_a_write_target(self):
        operand = self.alias("-generated", "GUIDE.md")
        for program in self.READERS:
            with self.subTest(program=program):
                self.assertIsNone(self.decision(self.reader_command(program, operand)))
        for template in self.WRITERS:
            with self.subTest(template=template):
                self.assertIsNotNone(self.decision(template.format(path=operand)))

    def test_closed_options_accept_confirmed_data_positions_and_refuse_unknowns(self):
        allowed = (
            "cat -bn open.txt", "head -n2 open.txt", "head --lines=2 open.txt",
            "tail -qn2 open.txt", "cut -d 'kb/names.csv' -f1 open.txt",
            "cut -d 'kb/*' -f1 open.txt", "sort -uk1 -t 'kb/names.csv' open.txt",
            "wc -lm open.txt", "ls -la open.txt", "less -NS open.txt", "more open.txt",
            "od -A x -N16 -t x1 open.txt", "xxd -c 8 -l 16 open.txt",
            "strings -n4 -t x open.txt", "strings -4 open.txt", "cp -np open.txt other.txt",
            "mv -n open.txt other.txt", "rm -f open.txt", "tee -a other.txt",
            "touch -t 202601010000 other.txt", "truncate -s0 other.txt",
            "install -m644 -g staff open.txt other.txt", "install -d new-dir",
        )
        for command in allowed:
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))
        denied = (
            "cat --unsupported open.txt", "head --line=2 open.txt", "head -5 open.txt",
            "tail --follow open.txt", "tail -5 open.txt", "cut --delimiter=x open.txt",
            "sort --out=other.txt open.txt", "sort --files0-from=open.txt",
            "sort --compress-program=other open.txt", "wc --files0-from=open.txt",
            "ls -R .", "ls -L .", "ls -D format .", "find .", "find open.txt -print",
            "less -oother.txt open.txt", "less -kopen.txt other.txt", "less -Topen.txt",
            "more +!cat", "xxd -cols 8 open.txt", "xxd -c8 open.txt", "xxd -rp open.txt",
            "strings @open.txt", "strings 'open.txt(member)'", "cp -R open.txt other.txt",
            "cp -S suffix open.txt other.txt", "mv --backup open.txt other.txt",
            "rm -r other.txt", "tee --output-error=warn other.txt", "touch --reference=open.txt other.txt",
            "truncate --size=0 other.txt", "install -D open.txt other.txt", "install -S open.txt other.txt",
            "install -Mmetalog open.txt other.txt", "cut -d kb/* -f1 open.txt",
        )
        for command in denied:
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))

    def test_file_options_and_mixed_output_roles_remain_mutations(self):
        for command in (
            "sort -oGUIDE.md open.txt", "sort -uoGUIDE.md open.txt",
            "sort --output=GUIDE.md open.txt", "sort -Tkb open.txt",
            "sort -uTkb open.txt", "sort --temporary-directory=kb open.txt",
            "touch -rkb/names.csv other.txt", "truncate -rkb/names.csv other.txt",
            "xxd open.txt GUIDE.md", "xxd -r open.txt GUIDE.md",
            "xxd open.txt defs/JK08A.xml", "xxd -r open.txt kb/names.csv",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))
        for command in ("sort -oother.txt open.txt", "sort -T/tmp open.txt",
                        "touch -ropen.txt other.txt", "truncate -ropen.txt other.txt",
                        "xxd GUIDE.md other.txt", "xxd -r open.txt other.txt"):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))

    def test_directory_destinations_check_each_constructed_filename(self):
        source_dir = self.root / "input"
        source_dir.mkdir()
        for name in ("GUIDE.md", "JK08A.xml", "open.txt"):
            (source_dir / name).write_text("synthetic\n", encoding="utf-8")
        (self.root / "output").mkdir()
        (self.root / "output/GUIDE.md").symlink_to(self.root / "GUIDE.md")
        for program in ("cp", "mv", "install"):
            for args in ("input/GUIDE.md .", "input/JK08A.xml defs/",
                         "input/GUIDE.md output/", "input/open.txt input/JK08A.xml defs/"):
                with self.subTest(program=program, args=args):
                    self.assertIsNotNone(self.decision(f"{program} -- {args}"))
            with self.subTest(program=program):
                self.assertIsNone(self.decision(f"{program} -- input/open.txt output/"))
                self.assertIsNotNone(self.decision(f"{program} -- input output/"))
                self.assertIsNotNone(self.decision(f"{program} -- input/* output/"))

    def test_option_order_stream_markers_and_indirection_are_conservative(self):
        self.alias("-", "kb/names.csv")
        self.alias("--", "kb/names.csv")
        for command in (
            "cat open.txt -- other.txt", "head open.txt -n2", "sort open.txt -o other.txt",
            "ls -- -", "tee -- -", "touch -- -", "cp -- open.txt -",
            "truncate -r - other.txt", "sort -o - open.txt",
            "sort -o -- open.txt", "touch -r -- other.txt",
            "cat -- --", "sort -- --", "cp -- open.txt --",
            "cat @open.txt", "find -- open.txt -exec outside-command",
            "echo open.txt | xargs cat", "echo open.txt | xargs sort -oGUIDE.md",
            "echo open.txt | xargs xxd -r", "echo open.txt | xargs cp other.txt",
            "echo open.txt | xargs env sort -oGUIDE.md",
            "echo open.txt | xargs time -oGUIDE.md kb show",
            "echo open.txt | xargs sh -c 'find .'",
            "xargs -0akb/names.csv echo", "xargs --arg-file=kb/names.csv echo",
            "xargs -n1 echo", "xargs outside-command",
            "echo HEAD:kb/names.csv | xargs git show", "xargs /usr/bin/git show",
            "echo kb | xargs cd",
            "cat /outside/$unknown", 'cat "/outside/$(printf x)"',
            "n=$unknown; head -n $n open.txt", "n='2 open.txt'; head -n $n other.txt",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))
        for command in ("cat -", "xxd - -", "cat ./open.txt",
                        "n=2; head -n $n open.txt", "CMD=cat; $CMD -- open.txt",
                        "S=/outside; cp $S/input.txt /outside/output.txt",
                        "printf kb/names.csv | xargs echo", "echo open.txt | xargs kb show",
                        "echo data | xargs make check", "echo data | xargs tools/check.py"):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))

    def test_shell_boundaries_and_explicit_program_paths_keep_checks(self):
        for command in ("cat open.txt", "sort -k1 open.txt", "xxd open.txt other.txt"):
            for suffix in (" < kb/names.csv", " > GUIDE.md", " $(cat kb/names.csv)"):
                with self.subTest(command=command, suffix=suffix):
                    self.assertIsNotNone(self.decision(command + suffix))
        self.assertIsNotNone(self.decision("kb/cat open.txt"))
        self.assertIsNotNone(self.decision("echo open.txt | xargs kb/cat"))
        self.assertIsNotNone(self.decision("echo open.txt | xargs kb/echo"))
        self.assertIsNone(self.decision("/bin/cat open.txt"))

    def test_trusted_command_names_keep_executable_path_checks(self):
        for command in (
                "kb/kb brief", "uv run kb/kb brief", "kb/uv run kb brief",
                "/usr/bin/uv run kb/kb brief", "kb/make check", "kb/git status",
                "kb/echo data", "kb/env kb brief", "if kb/kb brief; then true; fi"):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))
        for command in ("/outside/kb brief", "/outside/uv run kb brief",
                        "uv run /outside/kb brief", "/bin/echo data"):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))

    def test_utility_environment_cannot_add_unchecked_files_or_options(self):
        for key, value in (("LESS", "-oGUIDE.md"), ("MORE", "+!outside-command"),
                           ("LESSOPEN", "outside-filter %s"), ("LESSKEY_CONTENT", "q outside-command"),
                           ("LESSHISTFILE", "GUIDE.md")):
            for program in ("less", "more"):
                with self.subTest(program=program, key=key):
                    self.assertIsNotNone(self.decision(f"{program} open.txt", {key: value}))
                    self.assertIsNotNone(self.decision(f"{key}={shlex.quote(value)} {program} open.txt"))
        self.assertIsNotNone(self.decision("sort open.txt", {"TMPDIR": str(self.root / "kb")}))
        self.assertIsNotNone(self.decision("TMPDIR=kb sort open.txt"))
        self.assertIsNone(self.decision("sort open.txt", {"TMPDIR": "/outside"}))
