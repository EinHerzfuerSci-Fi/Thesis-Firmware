"""
Checks a devices.py before it goes onto a Pico.

devices.py lives on the filesystem, outside the firmware image and its hash.
The hash only describes what the device does if nothing outside it can run
code, so devices.py may hold nothing but literal assignments to names
config.py reads through _device(), each with the type of its default.

Usage: python tools/check_devices.py [path/to/devices.py ...]
Without arguments it checks configs/devices/*.py and pico/devices.py.
"""

import ast
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG = REPO_ROOT / "pico" / "config.py"
# One file per device, versioned; flashing copies one of them to /devices.py.
DEVICES_DIR = REPO_ROOT / "configs" / "devices"
# A local copy for uploads from the IDE, ignored by git like secrets.json.
LOCAL_DEVICES = REPO_ROOT / "pico" / "devices.py"


def overridable(config: Path = CONFIG) -> dict:
    """
    Collects the names config.py lets devices.py override.

    :param config: Path of config.py
    :return: Mapping of each name to the type of its default
    :rtype: dict
    """
    names = {}
    for node in ast.walk(ast.parse(config.read_text(), str(config))):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_device"
        ):
            name, default = node.args
            if not isinstance(name, ast.Constant):
                where = f"config.py:{node.lineno}"
                raise ValueError(f"{where}: _device() needs a literal name")
            names[name.value] = type(ast.literal_eval(default))
    return names


def _type_ok(value: object, expected: type) -> bool:
    # bool is a subclass of int, so isinstance alone would let True through
    # as a pin number. An int where a float is expected is fine: 42 for 42.0.
    # A None default is an optional pin, which a device may wire: int or None.
    if expected is float:
        return type(value) in (int, float)
    if expected is type(None):
        return value is None or type(value) is int
    return type(value) is expected


def check(path: Path, allowed: dict | None = None) -> list:
    """
    Lists everything in a devices.py that may not go onto a device.

    :param path: Path of the devices.py to check
    :param allowed: Result of overridable(); read from config.py if omitted
    :return: One message per problem, empty if the file is acceptable
    :rtype: list
    """
    allowed = overridable() if allowed is None else allowed
    try:
        tree = ast.parse(path.read_text(), str(path))
    except SyntaxError as e:
        return [f"{path}:{e.lineno}: syntax error: {e.msg}"]

    errors = []
    seen = set()
    for i, node in enumerate(tree.body):
        where = f"{path}:{node.lineno}"
        if i == 0 and isinstance(node, ast.Expr):
            if isinstance(node.value, ast.Constant):
                continue  # module docstring
        if not (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            errors.append(f"{where}: only NAME = <literal> is allowed")
            continue
        name = node.targets[0].id
        try:
            value = ast.literal_eval(node.value)
        except ValueError:
            errors.append(f"{where}: {name} is not a literal")
            continue
        if name not in allowed:
            errors.append(f"{where}: {name} cannot be overridden from devices.py")
        elif not _type_ok(value, allowed[name]):
            expected = allowed[name].__name__
            if allowed[name] is type(None):
                expected = "int or None"
            errors.append(
                f"{where}: {name} must be {expected}, got {type(value).__name__}"
            )
        if name in seen:
            errors.append(f"{where}: {name} is assigned twice")
        seen.add(name)
    return errors


def _default_paths() -> list:
    paths = sorted(DEVICES_DIR.glob("*.py"))
    if LOCAL_DEVICES.exists():
        paths.append(LOCAL_DEVICES)
    return paths


def main(argv: list) -> int:
    """
    Checks every path given, defaulting to every known devices file.

    :param argv: Command line arguments without the program name
    :return: Exit status, 1 if any file has a problem
    :rtype: int
    """
    paths = [Path(a) for a in argv] or _default_paths()
    allowed = overridable()
    failed = False
    for path in paths:
        if not path.exists():
            print(f"{path}: not found, the defaults from config.py apply")
            continue
        for error in check(path, allowed):
            print(error)
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
