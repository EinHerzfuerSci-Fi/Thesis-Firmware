import importlib.util
import json
import re
import subprocess
import sys

import pytest
from conftest import REPO_ROOT

TOOLS = REPO_ROOT / "tools"


def _load(name):
    # The tools import each other as top-level modules, like when run as
    # scripts, so their directory has to be importable.
    if str(TOOLS) not in sys.path:
        sys.path.insert(0, str(TOOLS))
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prepare = _load("prepare")
flash = _load("flash")
build_fw = _load("build_fw")


# ---------------------------------------------------------------------
# prepare.py
# ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "described, version",
    [
        ("f33c1c4", "0.0.0+f33c1c4"),
        ("f33c1c4-dirty", "0.0.0+f33c1c4.dirty"),
        ("v1.0.0-0-gf33c1c4", "1.0.0+f33c1c4"),
        ("v1.0.0-3-gf33c1c4", "1.0.0+3.f33c1c4"),
        ("v1.0.0-3-gf33c1c4-dirty", "1.0.0+3.f33c1c4.dirty"),
        ("v1.0.0-rc.1-0-gf33c1c4", "1.0.0-rc.1+f33c1c4"),
        ("v1.2.10-12-gabcdef0", "1.2.10+12.abcdef0"),
    ],
)
def test_to_semver(described, version):
    assert prepare.to_semver(described) == version


def test_versions_match_datenspec_pattern():
    schema = REPO_ROOT / "Thesis-Datenspec" / "schemas" / "info.schema.json"
    regex = json.loads(schema.read_text())["properties"]["fw"]["pattern"]
    for described in ("f33c1c4-dirty", "v1.0.0-3-gf33c1c4-dirty", "v1.0.0-rc.1-0-gab"):
        assert re.fullmatch(regex, prepare.to_semver(described))


def test_describe_runs_on_this_repo():
    version = prepare.to_semver(prepare.describe())
    assert "+" in version


def test_write_version_only_on_change(tmp_path):
    path = tmp_path / "version.py"
    assert prepare.write_version("1.0.0+abc", path) is True
    assert prepare.write_version("1.0.0+abc", path) is False
    assert prepare.write_version("1.0.0+def", path) is True
    namespace = {}
    exec(path.read_text(), namespace)  # noqa: S102
    assert namespace["FW_VERSION"] == "1.0.0+def"


def test_datenspec_in_sync():
    assert prepare.datenspec_in_sync()


# ---------------------------------------------------------------------
# flash.py
# ---------------------------------------------------------------------


def _tree(root, files):
    for rel in files:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")


def _run_clean(root, **kwargs):
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", flash.clean_script(str(root), **kwargs)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return sorted(p[len(str(root)) :] for p in eval(out))  # noqa: S307


DEVICE_FILES = [
    "main.py",
    "devices.py",
    "secrets.json",
    "storage.py",
    "drivers/__init__.py",
    "drivers/sd.mpy",
    "lib/umqtt/simple.py",
    "buf_a.jsonl",
    "boot_count",
    "sd/log/00001.jsonl",
    "sd/notes.py",
]


def test_clean_removes_code_only(tmp_path):
    _tree(tmp_path, DEVICE_FILES)
    (tmp_path / "empty").mkdir()
    removed = _run_clean(tmp_path)
    assert removed == [
        "/drivers/__init__.py",
        "/drivers/sd.mpy",
        "/lib/umqtt/simple.py",
        "/main.py",
        "/storage.py",
    ]
    left = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    assert left == [
        "boot_count",
        "buf_a.jsonl",
        "devices.py",
        "empty",
        "sd",
        "sd/log",
        "sd/log/00001.jsonl",
        "sd/notes.py",
        "secrets.json",
    ]


def test_clean_dry_run_removes_nothing(tmp_path):
    _tree(tmp_path, DEVICE_FILES)
    before = sorted(tmp_path.rglob("*"))
    assert "/storage.py" in _run_clean(tmp_path, dry=True)
    assert sorted(tmp_path.rglob("*")) == before


def _image(tmp_path, content=b"uf2"):
    uf2 = tmp_path / "firmware-1.0.0+abc.uf2"
    uf2.write_bytes(content)
    record = {"version": "1.0.0+abc", "sha256": build_fw.sha256(uf2)}
    uf2.with_name(uf2.name + ".json").write_text(json.dumps(record))
    return uf2


def test_load_record_accepts_matching_image(tmp_path):
    assert flash.load_record(_image(tmp_path))["version"] == "1.0.0+abc"


def test_load_record_rejects_changed_image(tmp_path):
    uf2 = _image(tmp_path)
    uf2.write_bytes(b"tampered")
    with pytest.raises(SystemExit, match="SHA256"):
        flash.load_record(uf2)


def test_load_record_needs_record(tmp_path):
    uf2 = tmp_path / "firmware-x.uf2"
    uf2.write_bytes(b"uf2")
    with pytest.raises(SystemExit, match="missing"):
        flash.load_record(uf2)


def test_append_log_writes_header_once(tmp_path):
    log = tmp_path / "log.csv"
    row = {"utc": "t", "device": "a", "dev": "d", "fw": "1", "sha256": "", "fresh": 0}
    flash.append_log(row, log)
    flash.append_log(row, log)
    lines = log.read_text().splitlines()
    assert lines[0] == "utc,device,dev,fw,sha256,fresh"
    assert len(lines) == 3


# ---------------------------------------------------------------------
# build_fw.py
# ---------------------------------------------------------------------


def test_notices_cover_every_component():
    record = {
        "version": "1.0.0+abc",
        "board": "B",
        "commit": "c0ffee",
        "micropython": "v1",
    }
    text = build_fw.notices(record)
    assert "Firmware 1.0.0+abc for B, built from commit c0ffee" in text
    assert "GNU GENERAL PUBLIC LICENSE\n                       Version 3" in text
    assert "Copyright (c) 2012 - 2025 RTrobot Inc." in text
    assert "micropython-lib contributors" in text
    assert "# Third-party notices" in text


def test_notices_skip_missing_files(tmp_path):
    record = {"version": "v", "board": "b", "commit": "c", "micropython": "m"}
    text = build_fw.notices(record, files=(REPO_ROOT / "LICENSE", tmp_path / "gone"))
    assert "gone" not in text
    assert text.count("=" * 78) == 2


# ---------------------------------------------------------------------
# manifest.py
# ---------------------------------------------------------------------


def test_manifest_freezes_every_module_app_imports():
    """Every firmware module under pico/ is in the manifest, main.py is not."""
    calls = []

    def record(kind):
        return lambda path, base_path=".", **_: calls.append((kind, base_path, path))

    namespace = {
        "include": lambda *a, **k: None,
        "module": record("module"),
        "package": record("package"),
    }
    exec((REPO_ROOT / "manifest.py").read_text(), namespace)  # noqa: S102
    frozen = {path for kind, base, path in calls if base == "pico"}
    pico = REPO_ROOT / "pico"
    expected = {p.name for p in pico.glob("*.py")} - {"main.py", "devices.py"}
    expected |= {p.name for p in pico.iterdir() if (p / "__init__.py").exists()}
    assert frozen == expected | {"version.py"}
