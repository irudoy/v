"""Filesystem operand contracts through complete Guard decisions."""

from contextlib import ExitStack
from pathlib import Path
import os
import shlex
import tempfile
from unittest import mock

from kb import project
from tools.kb.tests.test_guard import GuardCase


class FilesystemOperandTest(GuardCase):
    READERS = (
        "cat",
        "head",
        "tail",
        "cut -f1",
        "sort",
        "wc",
        "ls",
        "find",
        "less",
        "more",
        "od",
        "xxd",
        "strings",
        "cmp",
        "diff",
    )
    WRITERS = (
        "cp -- open.txt {path}",
        "mv -- open.txt {path}",
        "rm -- {path}",
        "tee -- {path}",
        "touch -- {path}",
        "truncate -s 0 -- {path}",
        "install -- open.txt {path}",
    )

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
            baseline.update(GREP_OPTIONS="", RIPGREP_CONFIG_PATH="")
            baseline.update(environment or {})
            stack.enter_context(mock.patch.dict(os.environ, baseline))
            stack.enter_context(
                mock.patch("subprocess.run", side_effect=AssertionError("inspection only"))
            )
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
                        self.assertFalse(
                            any(
                                name.startswith(option) and name != option
                                for name in profile["files"]
                            )
                        )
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
            "cat -bn open.txt",
            "head -n2 open.txt",
            "head --lines=2 open.txt",
            "tail -qn2 open.txt",
            "cut -d 'kb/names.csv' -f1 open.txt",
            "cut -d 'kb/*' -f1 open.txt",
            "sort -uk1 -t 'kb/names.csv' open.txt",
            "wc -lm open.txt",
            "ls -la open.txt",
            "less -NS open.txt",
            "more open.txt",
            "od -A x -N16 -t x1 open.txt",
            "xxd -c 8 -l 16 open.txt",
            "strings -n4 -t x open.txt",
            "strings -4 open.txt",
            "cp -np open.txt other.txt",
            "cp -R open.txt other.txt",
            "mv -n open.txt other.txt",
            "rm -f open.txt",
            "rm -r other.txt",
            "rm -df other.txt",
            "tee -a other.txt",
            "touch -t 202601010000 other.txt",
            "truncate -s0 other.txt",
            "install -m644 -g staff open.txt other.txt",
            "install -d new-dir",
        )
        for command in allowed:
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))
        denied = (
            "cat --unsupported open.txt",
            "head --line=2 open.txt",
            "tail --follow open.txt",
            "cut --delimiter=x open.txt",
            "sort --out=other.txt open.txt",
            "sort --files0-from=open.txt",
            "sort --compress-program=other open.txt",
            "wc --files0-from=open.txt",
            "ls -R .",
            "ls -L .",
            "ls -D format .",
            "less -oother.txt open.txt",
            "less -kopen.txt other.txt",
            "less -Topen.txt",
            "more +!cat",
            "xxd -cols 8 open.txt",
            "xxd -c8 open.txt",
            "xxd -rp open.txt",
            "strings @open.txt",
            "strings 'open.txt(member)'",
            "cp -r open.txt other.txt",
            "cp -RL open.txt other.txt",
            "cp -aL open.txt other.txt",
            "cp -S suffix open.txt other.txt",
            "mv --backup open.txt other.txt",
            "rm --recursive other.txt",
            "tee --output-error=warn other.txt",
            "touch --reference=open.txt other.txt",
            "truncate --size=0 other.txt",
            "install -D open.txt other.txt",
            "install -S open.txt other.txt",
            "install -Mmetalog open.txt other.txt",
            "cut -d kb/* -f1 open.txt",
        )
        for command in denied:
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))

    def test_file_options_and_mixed_output_roles_remain_mutations(self):
        for command in (
            "sort -oGUIDE.md open.txt",
            "sort -uoGUIDE.md open.txt",
            "sort --output=GUIDE.md open.txt",
            "sort -Tkb open.txt",
            "sort -uTkb open.txt",
            "sort --temporary-directory=kb open.txt",
            "touch -rkb/names.csv other.txt",
            "truncate -rkb/names.csv other.txt",
            "xxd open.txt GUIDE.md",
            "xxd -r open.txt GUIDE.md",
            "xxd open.txt defs/JK08A.xml",
            "xxd -r open.txt kb/names.csv",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))
        for command in (
            "sort -oother.txt open.txt",
            "sort -T/tmp open.txt",
            "touch -ropen.txt other.txt",
            "truncate -ropen.txt other.txt",
            "xxd GUIDE.md other.txt",
            "xxd -r open.txt other.txt",
        ):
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
            for args in (
                "input/GUIDE.md .",
                "input/JK08A.xml defs/",
                "input/GUIDE.md output/",
                "input/open.txt input/JK08A.xml defs/",
            ):
                with self.subTest(program=program, args=args):
                    self.assertIsNotNone(self.decision(f"{program} -- {args}"))
            with self.subTest(program=program):
                self.assertIsNone(self.decision(f"{program} -- input/open.txt output/"))
                if program == "mv":
                    self.assertIsNone(self.decision(f"{program} -- input output/"))
                else:
                    self.assertIsNotNone(self.decision(f"{program} -- input output/"))
                self.assertIsNotNone(self.decision(f"{program} -- input/* output/"))
                self.assertIsNotNone(
                    self.decision(f"{program} -- input/{{open.txt,GUIDE.md}} output/")
                )

    def test_directory_mutations_allow_non_protected_scopes_and_refuse_protected_ones(self):
        source_dir = self.root / "input"
        source_dir.mkdir()
        for name in ("GUIDE.md", "JK08A.xml", "open.txt"):
            (source_dir / name).write_text("synthetic\n", encoding="utf-8")
        (self.root / "output").mkdir()
        (self.root / "output/GUIDE.md").symlink_to(self.root / "GUIDE.md")
        (self.root / "merge").mkdir()
        (self.root / "merge/input").mkdir()
        (self.root / "merge/input/GUIDE.md").symlink_to(self.root / "GUIDE.md")
        (self.root / "tmp/app.bundle").mkdir(parents=True)
        (self.root / "tmp/app.bundle/info.txt").write_text("bundle\n", encoding="utf-8")
        (self.root / "tmp/clean_target").mkdir(parents=True)
        self.alias("defs-link", "defs")
        self.alias("root-link", ".")
        self.alias("kb-link", "kb")
        outside_dir = tempfile.TemporaryDirectory()
        self.addCleanup(outside_dir.cleanup)
        outside = Path(outside_dir.name).resolve()
        outside_src = outside / "App.app"
        outside_dst = outside / "App v12.13.app"
        outside_src.mkdir(parents=True, exist_ok=True)
        for command in (
            f"mv {shlex.quote(str(outside_src))} {shlex.quote(str(outside_dst))}",
            f"cp -R {shlex.quote(str(outside_src))} {shlex.quote(str(outside_dst))}",
            f"cp -a {shlex.quote(str(outside_src))} {shlex.quote(str(outside_dst))}",
            f"rm -rf {shlex.quote(str(outside_dst))}",
            f"rm -R {shlex.quote(str(outside_src))}",
            f"cp -R tmp/app.bundle {shlex.quote(str(outside_dst))}",
            "mv tmp/app.bundle tmp/app-moved.bundle",
            "mv tmp/app.bundle .",
            "cp -R tmp/app.bundle tmp/clean_target/",
            "cp -a tmp/app.bundle tmp/app-copy.bundle",
            "cp -R input output/",
            "rm -rf tmp/app.bundle",
            "rm -rf tmp/*",
            f"rm -rf {shlex.quote(str(outside))}/*",
        ):
            with self.subTest(allowed=command):
                self.assertIsNone(self.decision(command))
        for command in (
            "rm -rf .",
            "rm -rf ..",
            f"rm -rf ../{self.root.name}",
            "rm -rf defs",
            "rm -rf defs/",
            "rm -rf defs/*",
            "rm -rf *",
            "rm -rf kb",
            "rm -rf l0",
            "rm -rf l0/7mfk",
            "rm -rf GUIDE.md",
            "rm -rf defs-link",
            "rm -rf root-link",
            "rm -rf kb-link",
            "rm -d defs",
            "rm -d kb",
            "rm -d .",
            "mv defs tmp/defs_bak",
            "mv kb tmp/kb_bak",
            "mv l0 tmp/l0_bak",
            "mv . /outside/repo",
            "mv defs-link tmp/x",
            "mv root-link tmp/x",
            "mv tmp/defs .",
            "mv tmp/kb .",
            "mv -h tmp/app.bundle defs-link",
            "cp -R defs /outside/defs",
            "cp -R kb /outside/kb",
            "cp -R l0 /outside/l0",
            "cp -R . /outside/repo",
            "cp -R defs-link /outside/defs",
            "cp -R input/ .",
            "cp -R input/. .",
            "cp -R input/ defs/",
            "cp -R input/ output/",
            "cp -R input/. output/",
            "cp -R input merge/",
            "cp -RL tmp/app.bundle /outside/app",
            "cp -r tmp/app.bundle /outside/app",
            "cp tmp/app.bundle /outside/app",
            "install tmp/app.bundle /outside/app",
        ):
            with self.subTest(denied=command):
                self.assertIsNotNone(self.decision(command))

    def test_option_order_stream_markers_and_indirection_are_conservative(self):
        self.alias("-", "kb/names.csv")
        self.alias("--", "kb/names.csv")
        for command in (
            "cat open.txt -- other.txt",
            "head open.txt -n2",
            "sort open.txt -o other.txt",
            "ls -- -",
            "tee -- -",
            "touch -- -",
            "cp -- open.txt -",
            "truncate -r - other.txt",
            "sort -o - open.txt",
            "sort -o -- open.txt",
            "touch -r -- other.txt",
            "cat -- --",
            "sort -- --",
            "cp -- open.txt --",
            "cat @open.txt",
            "find -- open.txt -exec outside-command",
            "echo open.txt | xargs cat",
            "echo open.txt | xargs sort -oGUIDE.md",
            "echo open.txt | xargs xxd -r",
            "echo open.txt | xargs cp other.txt",
            "echo open.txt | xargs env sort -oGUIDE.md",
            "echo open.txt | xargs time -oGUIDE.md kb show",
            "echo open.txt | xargs sh -c 'find .'",
            "xargs -0akb/names.csv echo",
            "xargs --arg-file=kb/names.csv echo",
            "xargs -n1 echo",
            "xargs outside-command",
            "echo HEAD:kb/names.csv | xargs git show",
            "xargs /usr/bin/git show",
            "echo kb | xargs cd",
            "echo data | xargs make check",
            "echo -fkb/names.csv | xargs make",
            "xargs make -fkb/names.csv",
            "cat /outside/$unknown",
            'cat "/outside/$(printf x)"',
            "n=$unknown; head -n $n open.txt",
            "n='2 open.txt'; head -n $n other.txt",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))
        for command in (
            "cat -",
            "xxd - -",
            "cat ./open.txt",
            "n=2; head -n $n open.txt",
            "CMD=cat; $CMD -- open.txt",
            "S=/outside; cp $S/input.txt /outside/output.txt",
            "printf kb/names.csv | xargs echo",
            "echo open.txt | xargs kb show",
            "echo data | xargs tools/check.py",
        ):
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

    def test_unknown_attached_option_values_and_at_references_keep_checks(self):
        self.alias("plain", "kb/names.csv")
        self.alias("output", "GUIDE.md")
        self.alias("outside", "l0/7mfk/funcs.csv")
        for command in (
            "tar -cfkb/out.tar open.txt",
            "tar -tfkb/names.csv",
            "tar -cvf out.tar -Ckb .",
            "curl -okb/out URL",
            "curl -Tkb/names.csv URL",
            "curl -d@kb/names.csv URL",
            "make -fkb/names.csv",
            "make -Ckb",
            "make -fplain",
            "make -f kb/names.csv",
            "make -fopen.txt",
            "ssh -ikb/names.csv host",
            "unknowncmd -fplain",
            "unknowncmd -f@kb/names.csv",
            "unknowncmd -f=kb/names.csv",
            "unknowncmd -f:kb/names.csv",
            "unknowncmd x@kb/names.csv",
            "unknowncmd -foutside",
            "unknowncmd -ooutput",
            "unknowncmd --data=@plain",
            "dest=kb/out; curl -o$dest URL",
            "input=plain; unknowncmd -f$input",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))
        for command in (
            "tar -cfarchive.tar open.txt",
            "curl -oother.txt URL",
            "curl -d@open.txt URL",
            "make check",
            "ssh -iopen.txt host",
            "unknowncmd -fopen.txt",
            "unknowncmd -f@open.txt",
            "unknowncmd x@open.txt",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))
        self.assertIsNotNone(self.decision("unknowncmd -" + "a" * 300))
        self.assertIsNotNone(self.decision("unknowncmd " + "@" * 300 + "open.txt"))

    def test_search_pattern_clusters_preserve_all_input_and_pattern_files(self):
        self.alias("plain", "kb/names.csv")
        self.alias("-link", "kb/names.csv")
        self.alias("auto", "kb/names.csv")
        self.alias("--color=auto", "kb/names.csv")
        self.alias("--files", "kb/names.csv")
        for command in (
            "grep -e. kb/names.csv",
            "grep -nex kb/names.csv",
            "rg -e. kb",
            "grep -rex kb",
            "grep -fopen.txt kb/names.csv",
            "grep -fkb/names.csv open.txt",
            "grep -nfkb/names.csv open.txt",
            "grep -fplain open.txt",
            "rg -fplain open.txt",
            "rg -nfkb/names.csv open.txt",
            "rg -fopen.txt kb/names.csv",
            "grep -fopen.txt -e. kb/names.csv",
            "rg -fopen.txt -e. kb/names.csv",
            "rg kb/names.csv -e x",
            "rg kb/names.csv -fopen.txt",
            "rg --ignore-file=kb/names.csv -e x open.txt",
            "grep --color -e x auto",
            "grep --color=auto -e x -- -link",
            "grep -f --color=auto open.txt",
            "rg -f --files open.txt",
            "grep -e x -- --color=auto",
            "rg -e x -- --files",
            "grep x -link",
            "grep x open.txt -fplain",
            "grep x --files kb/names.csv",
            "git grep -e. kb/names.csv",
            "git grep -nfplain open.txt",
            "cd kb; rg -f../open.txt",
            "cd kb; rg --ignore-file=../open.txt -e x",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))
        for command in (
            "grep -e. open.txt",
            "grep -nex open.txt",
            "grep -fopen.txt GUIDE.md",
            "grep -nfopen.txt GUIDE.md",
            "grep -e kb/names.csv open.txt",
            "grep -ne'l0/7mfk' open.txt",
            "grep --color=auto -e x open.txt",
            "rg -e. open.txt",
            "rg -nex open.txt",
            "rg -nfopen.txt GUIDE.md",
            "rg -e kb/names.csv open.txt",
            "rg open.txt -e kb/names.csv",
            "rg -g '*.py' -e 'kb/*' open.txt",
            "rg --files open.txt",
            "rg --ignore-file=open.txt -e x GUIDE.md",
            "git grep -e kb/names.csv -- open.txt",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))

    def test_search_unknown_options_missing_values_and_hidden_configuration_refuse(self):
        for command in (
            "grep -e",
            "grep -nf",
            "rg -e",
            "rg -f",
            "rg --ignore-file",
            "grep --unsupported x open.txt",
            "rg --pre=outside-command x open.txt",
            "rg --hostname-bin=outside-command x open.txt",
            "rg --follow x open.txt",
            "GREP_OPTIONS='-fkb/names.csv' grep x open.txt",
            "RIPGREP_CONFIG_PATH=kb/names.csv rg x open.txt",
            "opt=-e.; grep $opt kb/names.csv",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))
        self.assertIsNotNone(self.decision("grep x open.txt", {"GREP_OPTIONS": "-fplain"}))
        self.assertIsNotNone(self.decision("rg x open.txt", {"RIPGREP_CONFIG_PATH": "plain"}))

    def test_search_long_file_option_prefixes_have_no_data_exemption(self):
        for program in ("grep", "egrep", "fgrep", "rg"):
            profile = project.hook.search_profile(program)
            accepted = (
                profile["flags"] | profile["data"] | profile["files"] | set(profile["optional"])
            )
            for option in profile["files"]:
                if not option.startswith("--"):
                    continue
                for length in range(3, len(option) + 1):
                    prefix = option[:length]
                    self.assertNotIn(
                        prefix, profile["flags"] | profile["data"] | set(profile["optional"])
                    )
                    for separator in (" ", "="):
                        with self.subTest(program=program, option=prefix, separator=separator):
                            self.assertIsNotNone(
                                self.decision(f"{program} {prefix}{separator}kb/names.csv open.txt")
                            )
                    if prefix in accepted:
                        self.assertIn(prefix, profile["files"])

    def test_comparators_read_projections_and_check_option_files(self):
        for command in (
            "cmp open.txt GUIDE.md",
            "cmp -sn4 open.txt GUIDE.md",
            "cmp --bytes=4 --ignore-initial=1:2 open.txt GUIDE.md",
            "diff open.txt GUIDE.md",
            "diff -u open.txt GUIDE.md",
            "diff -U3 -L kb/names.csv open.txt GUIDE.md",
            "diff -I 'l0/7mfk' -Xopen.txt open.txt GUIDE.md",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))
        for command in (
            "cmp open.txt kb/names.csv",
            "diff kb/names.csv open.txt",
            "diff -Xkb/names.csv open.txt other.txt",
            "diff --exclude-from=kb/names.csv open.txt other.txt",
            "diff -r open.txt other.txt",
            "diff --recursive open.txt other.txt",
            "diff -l open.txt other.txt",
            "diff --paginate open.txt other.txt",
            "diff --from-file=kb/names.csv open.txt",
            "diff open.txt defs",
            "diff --unified kb/names.csv open.txt",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))

    def test_recursive_grep_checks_the_whole_declared_search_scope(self):
        (self.root / "ordinary").mkdir()
        (self.root / "ordinary/file.txt").write_text("synthetic\n", encoding="utf-8")
        self.alias("scope-link", ".")
        for option in ("-r", "-R", "--recursive", "-d recurse", "--directories=recurse"):
            for scope in (
                "kb",
                "kb/",
                "l0",
                "l0/",
                "l0/7mfk",
                ".",
                "defs",
                "scope-link",
                "'defs/*'",
                "../" + self.root.name,
            ):
                command = f"grep {option} foo {scope}"
                with self.subTest(command=command):
                    self.assertIn("uv run kb find", self.decision(command) or "")
            with self.subTest(option=option):
                self.assertIsNone(self.decision(f"grep {option} foo ordinary"))
        for command in (
            "grep -rn foo .",
            "egrep -r foo defs",
            "fgrep -R foo .",
            "grep -drecurse foo .",
            "grep -e foo -fopen.txt -r .",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))
        for command in (
            "grep -rl foo tools",
            "grep foo open.txt",
            "grep -d skip foo .",
            "rg foo .",
            "rg -l foo defs",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))
        self.guard.projections.append({"path": "tools/generated.csv", "read": "guarded"})
        for command in ("grep -rl foo tools", "git grep foo -- tools"):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))
        for command in ("grep -rl foo tools/kb", "git grep foo -- tools/kb"):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))

    def test_git_grep_has_its_own_pattern_revision_and_pathspec_grammar(self):
        self.alias("pattern-file", "kb/names.csv")
        for command in (
            "git grep foo",
            "git grep --cached foo",
            "git grep --untracked foo",
            "git grep foo HEAD",
            "git grep foo HEAD -- defs",
            "git -C defs grep foo",
            "git grep foo -- 'defs/*'",
            "git grep -W -e foo --and -e bar -- .",
            "git grep -fpattern-file -- tools",
            "git grep -nfkb/names.csv -- tools",
            "git grep foo -- ':(top)kb'",
            "git grep --textconv foo -- tools",
            "git grep -Ooutside-pager foo -- tools",
            "git grep --recurse-submodules foo -- tools",
            "git grep -e",
            "git grep -f",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))
        for command in (
            "git grep foo -- tools",
            "git grep foo HEAD -- tools",
            "git grep --cached foo -- tools",
            "git grep --untracked foo -- tools",
            "git grep -W foo -- tools",
            "git grep -e foo --and -e bar -- tools",
            "git grep -e foo --or --not -e bar -- tools",
            "git grep '(' -e foo --and -e bar ')' -- tools",
            "git grep -nefoo -fopen.txt HEAD~1 -- tools",
            "git grep --no-index foo -- tools",
            "git grep --color=auto -e 'kb/names.csv' -- open.txt",
            "git grep foo -- GUIDE.md",
            "git grep foo -- 'tools/*.py'",
            "git -C tools grep foo",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))

    def test_git_grep_protected_scopes_name_the_search_command(self):
        for scope in ("kb", "kb/", "l0", "l0/", "l0/7mfk", ".", "defs"):
            with self.subTest(scope=scope):
                self.assertIn("uv run kb find", self.decision(f"git grep foo -- {scope}") or "")

    def test_grep_pattern_files_keep_their_read_denial(self):
        for command in (
            "grep -r -f l0/7mfk/funcs.csv tools",
            "git grep -f l0/7mfk/funcs.csv -- tools",
        ):
            with self.subTest(command=command):
                self.assertIn("uv run kb at 7mfk:<address>", self.decision(command) or "")

    def test_make_correspondence_exports_keep_the_native_recipe_input_contract(self):
        exports = "CORRESPONDENCE_SOURCE_EXPORT=l0/7mfk CORRESPONDENCE_TARGET_EXPORT=l0/jk78c"
        for target in ("rom-correspondence", "census-homology"):
            for args in (exports, exports + " CORRESPONDENCE_OUTPUT=tmp/correspondence.csv"):
                with self.subTest(target=target, args=args):
                    self.assertIsNone(self.decision(f"make {target} {args}"))
            for suffix in (
                " CORRESPONDENCE_OUTPUT=kb/out.csv",
                " CORRESPONDENCE_OUTPUT=GUIDE.md",
                " PYTHON='cat kb/names.csv;'",
                " CORRESPONDENCE_ARGS='--output=kb/out.csv'",
                " -fopen.txt",
                " --file=kb/names.csv",
            ):
                with self.subTest(target=target, suffix=suffix):
                    self.assertIsNotNone(self.decision(f"make {target} {exports}{suffix}"))
        for command in (
            "make check CORRESPONDENCE_SOURCE_EXPORT=l0/7mfk",
            "make rom-correspondence check CORRESPONDENCE_SOURCE_EXPORT=l0/7mfk",
            "cd tools; make rom-correspondence CORRESPONDENCE_SOURCE_EXPORT=../l0/7mfk",
            "make census-homology CORRESPONDENCE_SOURCE_EXPORT='l0/7mfk; cat open.txt'",
            "make census-homology CORRESPONDENCE_SOURCE_EXPORT='$(shell cat kb/names.csv)'",
            "make -C . census-homology CORRESPONDENCE_SOURCE_EXPORT=l0/7mfk",
            "make check PYTHON='cat kb/names.csv;'",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))
        for command in (
            "make check",
            "make test",
            "make test-changed",
            "make test-full",
            "make verify",
            "make verify-firmware",
            "make preflash INPUT=tmp/image.bin ROM=JK08A",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))

    def test_make_correspondence_exports_refuse_option_shaped_values(self):
        for target in ("rom-correspondence", "census-homology"):
            for key in ("CORRESPONDENCE_SOURCE_EXPORT", "CORRESPONDENCE_TARGET_EXPORT"):
                for value in ("-", "-export", "--output=out.csv"):
                    command = f"make {target} {key}={value}"
                    with self.subTest(command=command):
                        self.assertIn("must not start with '-'", self.decision(command) or "")
                command = f"make {target} {key}=./-export"
                with self.subTest(command=command):
                    self.assertIsNone(self.decision(command))

    def test_trusted_command_names_keep_executable_path_checks(self):
        for command in (
            "kb/kb brief",
            "uv run kb/kb brief",
            "kb/uv run kb brief",
            "/usr/bin/uv run kb/kb brief",
            "kb/make check",
            "kb/git status",
            "kb/echo data",
            "kb/env kb brief",
            "if kb/kb brief; then true; fi",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))
        for command in (
            "/outside/kb brief",
            "/outside/uv run kb brief",
            "uv run /outside/kb brief",
            "/bin/echo data",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))

    def test_editor_and_unknown_command_dash_names_keep_path_checks(self):
        self.alias("-link", "kb/names.csv")
        self.alias("--x=kb", "kb")
        for command in (
            "sed -n p -- -link",
            "sed -n p -link",
            "sed -e p -- -link",
            "sed -i '' -e s/a/b/ -- -link",
            "sed -n p -- --x=kb/names.csv",
            "awk '{print}' -link",
            "awk '{print}' -- -link",
            "awk -f open.txt -- -link",
            "gawk -f open.txt -- -link",
            "sed -f -link open.txt",
            "sed -f-link open.txt",
            "awk -f -link open.txt",
            "awk -f-link open.txt",
            "sed -n p open.txt -fkb/names.csv",
            "awk '{print}' open.txt -fkb/names.csv",
            "cmp open.txt -link",
            "paste open.txt -link",
            "comm open.txt -link",
            "join open.txt -link",
            "base64 -i -link",
            "base64 -o -link",
            "uniq open.txt -link",
            "cmp -- open.txt -link",
            "diff open.txt -link",
            "diff -- open.txt -link",
            "nl -- -link",
            "md5 -- -link",
            "shasum -- -link",
            "file -- -link",
            "stat -- -link",
            "rev -- -link",
            "fold -- -link",
            "expand -- -link",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))
        ordinary = self.alias("-ordinary", "open.txt")
        for command in (
            f"sed -n p -- {ordinary}",
            f"awk '{{print}}' -- {ordinary}",
            f"cmp -- open.txt {ordinary}",
            f"base64 -i {ordinary}",
            f"base64 -o {ordinary}",
            f"uniq open.txt {ordinary}",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))
        projection = self.alias("-projection", "GUIDE.md")
        for command in (f"sed -n p -- {projection}", f"awk '{{print}}' -- {projection}"):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))
        self.assertIsNotNone(self.decision(f"sed -i '' -e s/a/b/ -- {projection}"))
        self.assertIsNotNone(self.decision(f"uniq open.txt {projection}"))

    def test_editor_option_contracts_do_not_hide_file_values(self):
        for command in (
            "sed -En p open.txt",
            "sed -n -e p -f open.txt other.txt",
            "sed -i '' -e s/a/b/ other.txt",
            "awk -F, -v x=1 '{print x}' open.txt",
            "awk -fopen.txt other.txt",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))
        for command in (
            "sed --unknown open.txt",
            "sed -f",
            "awk -f",
            "awk -i kb/names.csv",
            "sed -i.bak s/a/b/ open.txt",
            "sed -I .bak -e p open.txt",
            "sed -e p open.txt -- other.txt",
            "awk -f open.txt other.txt -v x=1",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))
        self.alias("--", "kb/names.csv")
        self.assertIsNotNone(self.decision("sed -e p -- open.txt"))

    def test_inline_python_arguments_preserve_dash_prefixed_paths(self):
        self.alias("-python-protected", "kb/names.csv")
        self.alias("-python-open", "open.txt")
        for operation in ("read_text()", "write_text('x')"):
            source = f"import sys; from pathlib import Path; Path(sys.argv[1]).{operation}"
            for option in ("-c", "-"):
                for path, denied in (("-python-protected", True), ("-python-open", False)):
                    command = (
                        f"python3 -c {shlex.quote(source)} {path}"
                        if option == "-c"
                        else f"python3 - {path} <<'PY'\n{source}\nPY"
                    )
                    with self.subTest(command=command):
                        self.assertEqual(self.decision(command) is not None, denied)
            source = f"import os; from pathlib import Path; Path(os.getenv('SRC')).{operation}"
            for path, denied in (("-python-protected", True), ("-python-open", False)):
                command = f"SRC={path} python3 -c {shlex.quote(source)}"
                with self.subTest(command=command):
                    self.assertEqual(self.decision(command) is not None, denied)

    def test_legacy_line_counts_and_find_metadata_predicates(self):
        for command in (
            "head -5 open.txt",
            "tail -20 open.txt",
            "head -0 -- open.txt",
            "find .",
            "find tools -name '*.py'",
            "find . -iname '*test*' -type f -print",
            "find . -path kb/names.csv -maxdepth 2 -mindepth 0 -print",
            "find -- open.txt -name '-exec'",
            "find open.txt -print",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))
        self.alias("-5", "kb/names.csv")
        self.alias("-root", "kb")
        for command in (
            "head -5 -- kb/names.csv",
            "tail -5 -- -5",
            "head -- -5",
            "head open.txt -5",
            "find kb -print",
            "find ./-root -name '*.py'",
            "find . -exec outside-command",
            "find . -fprint other.txt",
            "find . -newer open.txt",
            "find . -delete",
            "find -L .",
            "find . -name",
            "find . -na pattern",
            "find . -type wrong",
            "find . -maxdepth -1",
            "find . -name kb/*",
            "find open.txt -- other.txt",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))

    def test_utility_environment_cannot_add_unchecked_files_or_options(self):
        for key, value in (
            ("LESS", "-oGUIDE.md"),
            ("MORE", "+!outside-command"),
            ("LESSOPEN", "outside-filter %s"),
            ("LESSKEY_CONTENT", "q outside-command"),
            ("LESSHISTFILE", "GUIDE.md"),
        ):
            for program in ("less", "more"):
                with self.subTest(program=program, key=key):
                    self.assertIsNotNone(self.decision(f"{program} open.txt", {key: value}))
                    self.assertIsNotNone(
                        self.decision(f"{key}={shlex.quote(value)} {program} open.txt")
                    )
        self.assertIsNotNone(self.decision("sort open.txt", {"TMPDIR": str(self.root / "kb")}))
        self.assertIsNotNone(self.decision("TMPDIR=kb sort open.txt"))
        self.assertIsNone(self.decision("sort open.txt", {"TMPDIR": "/outside"}))
