"""Runtime discovery of the in-repo sandbox/harness plugins."""
import importlib
import pkgutil

from agtbox import harnesses as harnesses_pkg
from agtbox import sandboxes as sandboxes_pkg
from agtbox.harnesses.base import Harness
from agtbox.sandboxes.base import Sandbox


def _discover(package, base):
    found = {}
    for info in pkgutil.iter_modules(package.__path__):
        if info.name == "base":
            continue
        mod = importlib.import_module(f"{package.__name__}.{info.name}")
        for obj in vars(mod).values():
            # Only classes defined in this module, not ones it imports.
            if (isinstance(obj, type) and issubclass(obj, base) and obj is not base
                    and obj.__module__ == mod.__name__):
                found[obj.name] = obj
    return dict(sorted(found.items()))


def discover_harnesses():
    return _discover(harnesses_pkg, Harness)


def discover_sandboxes():
    return _discover(sandboxes_pkg, Sandbox)
