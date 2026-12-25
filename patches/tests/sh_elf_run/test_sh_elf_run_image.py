"""The firmware-gate image resolves from frozen inputs and carries their identity."""

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from tools.sh_elf_run import image_inputs as image_inputs_mod

ROOT = Path(__file__).resolve().parents[3]
TOOL = ROOT / "tools/sh_elf_run"
SNAPSHOT = re.compile(r"\d{8}T\d{6}Z")
EXACT = re.compile(r"[0-9][0-9A-Za-z.+:~-]*")


@pytest.fixture
def image_inputs():
    return image_inputs_mod


def instructions():
    """Join continued Dockerfile lines into (keyword, arguments) pairs."""
    rows, current = [], ""
    for line in (TOOL / "Dockerfile").read_text().splitlines():
        if not current and (not line.strip() or line.lstrip().startswith("#")):
            continue
        current += line.rstrip("\\").strip() + " "
        if not line.endswith("\\"):
            keyword, _, arguments = current.strip().partition(" ")
            rows.append((keyword.upper(), arguments))
            current = ""
    return rows


def arguments():
    return dict(value.split("=", 1) for keyword, value in instructions() if keyword == "ARG")


def expand(text):
    values = arguments()
    return re.sub(r"\$\{(\w+)\}", lambda match: values[match.group(1)], text)


def test_every_external_base_is_bound_to_a_digest():
    stages, external = set(), []
    for keyword, value in instructions():
        if keyword == "FROM":
            words = value.split()
            if words[0] not in stages:
                external.append(words[0])
            if len(words) == 3 and words[1].upper() == "AS":
                stages.add(words[2])
    assert len(external) == 1
    assert re.fullmatch(r"debian:trixie-\d{8}-slim@sha256:[0-9a-f]{64}", external[0])


def test_packages_resolve_only_from_fixed_snapshots():
    rows = instructions()
    runs = [value for keyword, value in rows if keyword == "RUN"]
    (sources,) = [
        index
        for index, value in enumerate(runs)
        if "/etc/apt/sources.list.d/debian.sources" in value
    ]
    updates = [index for index, value in enumerate(runs) if "apt-get update" in value]
    assert updates and sources < min(updates)
    uris = re.findall(r'URIs: (\S+?)["\']', runs[sources])
    assert [expand(uri).rsplit("/", 2)[1:] for uri in uris] == [
        ["debian", arguments()["DEBIAN_SNAPSHOT"]],
        ["debian-security", arguments()["DEBIAN_SECURITY_SNAPSHOT"]],
    ]
    assert all(uri.startswith("http://snapshot.debian.org/archive/") for uri in uris)
    assert all(
        SNAPSHOT.fullmatch(arguments()[name])
        for name in ("DEBIAN_SNAPSHOT", "DEBIAN_SECURITY_SNAPSHOT")
    )
    assert "deb.debian.org" not in (TOOL / "Dockerfile").read_text()
    # Later stages inherit these sources only by deriving from the first stage.
    froms = [value.split()[0] for keyword, value in rows if keyword == "FROM"]
    assert all(base == "toolchain" for base in froms[1:])


def test_toolchain_and_python_install_exact_versions():
    install = next(
        value
        for keyword, value in instructions()
        if keyword == "RUN" and "apt-get install" in value
    )
    words = shlex.split(install.split("--no-install-recommends", 1)[1].split("&&", 1)[0])
    pins = dict(expand(word).split("=", 1) for word in words)
    assert set(pins) == {
        "binutils-sh-elf",
        "gcc-sh-elf",
        "libnewlib-sh-elf-dev",
        "python3",
        "python3.13",
    }
    assert all(EXACT.fullmatch(version) for version in pins.values())


def test_dockerfile_sets_module_pythonpath_and_entrypoint():
    rows = instructions()
    assert ("ENV", 'PYTHONPATH="/workspace:/workspace/tools/romcore/src"') in rows
    assert (
        "ENTRYPOINT",
        '["python3", "-m", "tools.sh_elf_run.verify_map_switching"]',
    ) in rows


def test_image_inputs_cover_every_local_build_source(image_inputs):
    local = []
    for keyword, value in instructions():
        if keyword not in ("COPY", "ADD"):
            continue
        words = value.split()
        flags = [word for word in words if word.startswith("--")]
        if any(flag.startswith("--from=") for flag in flags):
            continue
        sources = [word for word in words if not word.startswith("--")][:-1]
        for source in sources:
            if re.match(r"https?://", source):
                assert any(flag.startswith("--checksum=sha256:") for flag in flags)
            else:
                local.append(source)
    assert set(image_inputs.INPUTS) == {"Dockerfile", *local}
    assert len(image_inputs.INPUTS) == len(set(image_inputs.INPUTS))


def generate(tmp_path, label, skip_build=False):
    """Run generate-targets.sh against a Docker stand-in whose image has `label`."""
    directory = tmp_path / "bin"
    directory.mkdir()
    calls = tmp_path / "docker-calls.jsonl"
    fake = directory / "docker"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import json,os,sys\n"
        "with open(os.environ['VQ_GENERATE_TEST_CALLS'],'a') as out:\n"
        " out.write(json.dumps(dict(args=sys.argv[1:],context=os.environ.get('DOCKER_CONTEXT'),"
        "host=os.environ.get('DOCKER_HOST')))+'\\n')\n"
        "args=sys.argv[1:]\nif args[:2]==['--context','default']: args=args[2:]\n"
        "label=os.environ.get('VQ_GENERATE_TEST_LABEL')\n"
        "if args[0]=='image': print(json.dumps(dict(id='sha256:'+'d'*64,"
        "config=dict(Labels=dict([label.split('=',1)]) if label else None))))\n"
    )
    fake.chmod(0o755)
    environment = dict(
        os.environ,
        PATH=str(directory) + os.pathsep + os.environ["PATH"],
        VQ_GENERATE_TEST_CALLS=str(calls),
        VQ_SH_ELF_IMAGE="controlled-image",
        DOCKER_CONTEXT="unrelated-context",
        DOCKER_HOST="unrelated-host",
        VQ_SH_ELF_SKIP_BUILD="1" if skip_build else "0",
    )
    environment.pop("VQ_GENERATE_TEST_LABEL", None)
    if label is not None:
        environment["VQ_GENERATE_TEST_LABEL"] = label
    result = subprocess.run(
        [str(TOOL / "generate-targets.sh"), "--check"],
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    rows = [json.loads(line) for line in calls.read_text().splitlines()]
    assert all(row["context"] == "default" and row["host"] is None for row in rows)
    return result, [row["args"] for row in rows]


IMAGE_INSPECTION = [
    "--context",
    "default",
    "image",
    "inspect",
    "--format",
    '{"id":{{json .Id}},"config":{{json .Config}}}',
    "controlled-image",
]


def test_runtime_generation_runs_the_verified_image_as_the_invoking_user(tmp_path, image_inputs):
    result, (build, inspect, run) = generate(tmp_path, image_inputs.label())
    assert result.returncode == 0, result.stderr
    assert build == [
        "build",
        "--tag",
        "controlled-image",
        "--label",
        image_inputs.label(),
        str(TOOL),
    ]
    assert inspect == IMAGE_INSPECTION
    assert run[:2] == ["run", "--rm"]
    assert run[run.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"
    assert f"type=bind,src={ROOT},dst=/workspace" in run
    assert run[-4:] == [
        "sha256:" + "d" * 64,
        "-m",
        "tools.sh_elf_run.generate_runtime_targets",
        "--check",
    ]


@pytest.mark.parametrize("label", [None, "vhrev.sh-elf-run.inputs=sha256:" + "e" * 64])
def test_runtime_generation_refuses_a_stale_or_unlabeled_image(tmp_path, label):
    result, commands = generate(tmp_path, label)
    assert result.returncode == 3
    assert "VQ_SH_ELF_LIFECYCLE status=REFUSE kind=stale" in result.stderr
    assert [command[0] for command in commands] == ["build", "--context"]
    assert commands[1] == IMAGE_INSPECTION


def test_runtime_generation_without_a_build_runs_the_verified_existing_image(
    tmp_path, image_inputs
):
    result, (inspect, run) = generate(tmp_path, image_inputs.label(), skip_build=True)
    assert result.returncode == 0, result.stderr
    assert inspect == IMAGE_INSPECTION
    assert run[:2] == ["run", "--rm"]
    assert run[-4:] == [
        "sha256:" + "d" * 64,
        "-m",
        "tools.sh_elf_run.generate_runtime_targets",
        "--check",
    ]


@pytest.mark.parametrize("label", [None, "vhrev.sh-elf-run.inputs=sha256:" + "e" * 64])
def test_runtime_generation_without_a_build_refuses_a_stale_or_unlabeled_image(tmp_path, label):
    result, commands = generate(tmp_path, label, skip_build=True)
    assert result.returncode == 3
    assert "VQ_SH_ELF_LIFECYCLE status=REFUSE kind=stale" in result.stderr
    assert commands == [IMAGE_INSPECTION]
