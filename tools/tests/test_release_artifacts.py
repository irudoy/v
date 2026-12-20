import hashlib
import json
import os
from pathlib import Path
import subprocess
import zipfile

import pytest
import yaml

from tools.can_dashboard import PRODUCT_SLUG, __version__
from tools.ci import package_defs, release_notes


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def repository(tmp_path):
    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
            cwd=tmp_path, text=True,
        ).strip()

    git("init", "-q")
    return tmp_path, git


def test_definitions_package_contains_exact_committed_files(repository):
    root, git = repository
    (root / "defs").mkdir()
    definitions = {
        "defs/ZZZ.xml": b"<roms>\r\n</roms>\r\n",
        "defs/AAA.xml": b"<roms/>\n",
        "defs/vq-rom-defs.json": b'{"schema_version": 1, "roms": {}}\n',
        "defs/README.md": b"Definition documentation\n",
    }
    for name, data in definitions.items():
        (root / name).write_bytes(data)
    (root / "defs/rom-identities.toml").write_text("[rom.ZZZ]\n[rom.AAA]\n", encoding="utf-8")
    (root / "defs/unregistered.xml").write_text("<other/>", encoding="utf-8")
    git("-c", "core.autocrlf=false", "add", "defs")
    git("commit", "-qm", "test: add definitions")
    sha = git("rev-parse", "HEAD")
    (root / "defs/AAA.xml").write_text("local changes", encoding="utf-8")
    (root / "defs/local.xml").write_text("<local/>", encoding="utf-8")

    archive = package_defs.build_package(root / "out/defs.zip", root=root)
    other = package_defs.build_package(root / "other.zip", root=root)
    original = archive.read_bytes()
    assert original == other.read_bytes()
    with pytest.raises(FileExistsError):
        package_defs.build_package(archive, root=root)
    package_defs.build_package(archive, root=root, force=True)
    assert archive.read_bytes() == original

    payload = {**definitions, "VERSION.txt": f"{sha}\n".encode("ascii")}
    with zipfile.ZipFile(archive) as zipped:
        assert zipped.namelist() == sorted([*payload, "MANIFEST.json"])
        assert all(member.date_time == (1980, 1, 1, 0, 0, 0) for member in zipped.infolist())
        assert {name: zipped.read(name) for name in payload} == payload
        assert json.loads(zipped.read("MANIFEST.json")) == {
            "commit": sha,
            "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in payload.items()},
        }


def package_assets(root, sha):
    assets = root / "assets"
    assets.mkdir()
    dashboard = f"{PRODUCT_SLUG}-v{__version__}"
    plugin_ver = f"v{release_notes.nulz_plugin_version()}"
    packages = {
        f"vq-defs-{sha[:8]}.zip": b"definitions",
        f"nulz-plugin-vq-{plugin_ver}.zip": b"nulz-plugin-vq",
        f"{dashboard}-windows-x64-setup.exe": b"windows-installer",
        f"{dashboard}-macos-arm64.zip": b"macos",
    }
    for name, data in packages.items():
        (assets / name).write_bytes(data)
    return assets, {name: hashlib.sha256(data).hexdigest() for name, data in packages.items()}


def test_release_notes_group_changes_after_previous_build_and_list_checksums(repository):
    root, git = repository
    git("commit", "--allow-empty", "-qm", "feat: old feature")
    git("tag", "build-20261101-abc123")
    git("commit", "--allow-empty", "-qm", "fix: previous build fix")
    git("tag", "-am", "Previous build", "build-20261102-def456")
    for subject in (
        "feat(editor): add new [table]",
        "fix: correct axis units",
        "refactor(kb): reorganize meanings",
        "kb: review a symbol",
        "docs: document the table",
        "ci(release): package the build",
        "Unstructured change",
    ):
        git("commit", "--allow-empty", "-qm", subject)
    sha = git("rev-parse", "HEAD")
    git("tag", "build-20261103-current")
    git("commit", "--allow-empty", "-qm", "feat: future feature")
    assets, checksums = package_assets(root, sha)

    output = root / "release.md"
    release_notes.write_release_notes(assets, output, revision=sha, root=root)
    notes = output.read_text(encoding="utf-8")
    assert f"Build from commit `{sha}`." in notes
    assert "Changes since `build-20261102-def456`." in notes
    assert "old feature" not in notes
    assert "previous build fix" not in notes
    assert "future feature" not in notes
    assert "build-20261103-current" not in notes
    features, fixes, refactoring, other, artifacts = notes.split("\n## ")[1:]
    assert features.startswith("Features\n\n- **editor** – add new \\[table\\]")
    assert fixes.startswith("Fixes\n\n- correct axis units")
    assert refactoring.startswith("Refactoring and KB\n")
    assert "reorganize meanings" in refactoring and "review a symbol" in refactoring
    assert other.startswith("Docs, CI, and other changes\n")
    assert "document the table" in other and "package the build" in other
    assert "Unstructured change" in other
    assert "| Artifact | File | SHA-256 |" in artifacts
    assert f"Windows x64 Dashboard Installer v{__version__}" in artifacts
    assert f"macOS arm64 Dashboard v{__version__}" in artifacts
    for name, digest in checksums.items():
        assert f"| `{name}` | `{digest}` |" in artifacts
    assert (assets / "SHA256SUMS.txt").read_text(encoding="ascii").splitlines() == [
        f"{digest}  {name}" for name, digest in checksums.items()
    ]


def test_release_notes_without_build_tag_stop_at_twenty_commits(repository):
    root, git = repository
    for number in range(24):
        git("commit", "--allow-empty", "-qm", f"fix: change {number:02}")
        if number == 20:
            git("tag", "v1.2.3")
    assets, _ = package_assets(root, git("rev-parse", "HEAD"))

    output = root / "release.md"
    release_notes.write_release_notes(assets, output, root=root)
    notes = output.read_text(encoding="utf-8")
    assert "Up to 20 recent commits." in notes
    assert notes.count("\n- ") == 20
    assert "change 04" in notes and "change 23" in notes
    assert "change 03" not in notes
    assert "v1.2.3" not in notes


@pytest.fixture
def workflow():
    path = ROOT / ".github/workflows/release-artifacts.yml"
    return yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def test_release_workflow_has_valid_yaml_and_wires_the_packages(workflow):
    assert workflow["on"]["workflow_run"] == {
        "workflows": ["Verify"], "types": ["completed"], "branches": ["master"],
    }
    assert "workflow_dispatch" in workflow["on"]
    assert workflow["permissions"] == {}
    jobs = workflow["jobs"]
    publish = jobs["publish-release"]
    assert publish["permissions"] == {"contents": "write"}
    assert "package-dashboard-windows" in publish["needs"]
    assert "smoke-dashboard-windows" not in jobs
    win_pkg = jobs["package-dashboard-windows"]
    assert win_pkg["runs-on"] == "windows-2025"
    win_runs = "\n".join(
        step["run"] for step in win_pkg["steps"] if "run" in step
    )
    assert "--skip-smoke-test" not in win_runs
    assert "/VERYSILENT" in win_runs
    assert "--expect-qpa windows" in win_runs
    macos_runs = "\n".join(
        step["run"] for step in jobs["package-dashboard-macos"]["steps"] if "run" in step
    )
    assert "--skip-smoke-test" not in macos_runs
    archives = {
        step["with"]["name"]
        for job in publish["needs"]
        for step in jobs[job]["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
    }
    downloads = {
        step["with"]["name"] for step in publish["steps"]
        if step.get("uses", "").startswith("actions/download-artifact@")
    }
    assert archives == downloads == {
        "defs-package",
        "nulz-vq-plugin",
        "dashboard-windows",
        "dashboard-macos-arm64",
    }
    for job in jobs.values():
        for step in job["steps"]:
            if "run" in step:
                subprocess.run(["bash", "-n"], input=step["run"], text=True, check=True)


def test_verify_workflow_has_unconditional_dashboard_qt_job():
    verify_path = ROOT / ".github/workflows/verify.yml"
    verify = yaml.load(verify_path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    qt_job = verify["jobs"]["dashboard-qt"]
    assert qt_job["runs-on"] == "ubuntu-24.04"
    assert "if" not in qt_job
    runs = "\n".join(step["run"] for step in qt_job["steps"] if "run" in step)
    assert "requirements-qt-test-linux.lock" in runs
    assert "tools/can_dashboard/qt_tests" in runs
    assert "--smoke-test --expect-qpa offscreen" in runs
    for step in qt_job["steps"]:
        if "run" in step:
            subprocess.run(["bash", "-n"], input=step["run"], text=True, check=True)


@pytest.mark.parametrize(
    ("release_state", "expected_commands"),
    [
        ("missing", ["view", "create", "upload", "edit"]),
        ("draft", ["view", "upload", "edit"]),
        ("published", ["view"]),
        ("wrong-tag", []),
    ],
)
def test_publish_step_recovers_drafts_and_skips_published_releases(
    repository, workflow, monkeypatch, release_state, expected_commands,
):
    root, git = repository
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-04T01:00:00+10:00")
    git("commit", "--allow-empty", "-qm", "test: release commit")
    sha = git("rev-parse", "HEAD")
    tag = f"build-20261103-150000-{sha[:8]}"
    if release_state == "wrong-tag":
        git("commit", "--allow-empty", "-qm", "test: different commit")
    if release_state in {"published", "wrong-tag"}:
        git("tag", tag)
    assets, _ = package_assets(root, sha)
    (root / "tmp").mkdir()
    assets.rename(root / "tmp/release")
    output = root / "tmp/release-notes.md"
    release_notes.write_release_notes(root / "tmp/release", output, revision=sha, root=root)
    gh = root / "gh"
    gh.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$*" >> gh.log\n'
        'if [ "$2" = view ]; then\n'
        '  case "$RELEASE_STATE" in\n'
        '    draft) echo true ;;\n'
        '    published) echo false ;;\n'
        '    *) exit 1 ;;\n'
        '  esac\n'
        'fi\n',
        encoding="utf-8",
    )
    gh.chmod(0o755)
    step = workflow["jobs"]["publish-release"]["steps"][-1]
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", step["run"]], cwd=root, capture_output=True,
        env={**os.environ, "SOURCE_SHA": sha, "RELEASE_STATE": release_state,
             "TZ": "UTC", "PATH": f"{root}{os.pathsep}{os.environ['PATH']}"},
    )
    if release_state == "wrong-tag":
        assert result.returncode == 1 and b"instead of" in result.stdout
        assert not (root / "gh.log").exists()
        return
    assert result.returncode == 0, result.stderr
    calls = [line.split() for line in (root / "gh.log").read_text(encoding="utf-8").splitlines()]
    assert [call[1] for call in calls] == expected_commands
    assert all(call[:1] == ["release"] and call[2] == tag for call in calls)
    for call in calls:
        if call[1] in {"create", "edit"}:
            assert call[call.index("--target") + 1] == sha
        if call[1] == "upload":
            assert set(call[3:-1]) == {
                path.relative_to(root).as_posix() for path in (root / "tmp/release").iterdir()
            }
            assert call[-1] == "--clobber"
