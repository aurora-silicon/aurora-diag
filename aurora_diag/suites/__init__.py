# SPDX-License-Identifier: MIT
"""Discovery registry for `aurora-diag suite` verification modules."""

import importlib
import pkgutil


def discover():
    """Return all registered suite modules sorted by (ORDER, NAME)."""
    found = []
    for modinfo in pkgutil.iter_modules(__path__):
        if modinfo.name.startswith("_"):
            continue
        mod = importlib.import_module("%s.%s" % (__name__, modinfo.name))
        if all(hasattr(mod, attr) for attr in ("NAME", "ORDER", "TITLE", "DESCRIPTION", "CELLS", "run")):
            found.append(mod)
    found.sort(key=lambda m: (m.ORDER, m.NAME))
    return found


def by_name():
    return {m.NAME: m for m in discover()}
