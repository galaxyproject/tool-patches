"""Galaxy's tool patch package, galaxy.tool_util.patches: the installed one when galaxy-tool-util has it, else the copy
vendored in tools/_vendor/galaxy_tool_patches/ (tools/_vendor/VENDORED.md).

Galaxy is the source of truth for the tool patch format: the patch file model and its validation, the op engine, check
evaluation, selector rules, keys and collection loading. Our code reaches the package only through this module:

    import galaxy_patches

    galaxy_patches.model.PatchFile.model_validate(data)
    galaxy_patches.engine.evaluate_unit(tree, bodies)

SOURCE says which copy was imported. Only a galaxy-tool-util without the package falls back to the vendored copy; an
import error of galaxy-tool-util itself, or of the installed package, is raised.
"""

import importlib
import importlib.util
import os
import sys
from types import ModuleType

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

INSTALLED = "galaxy.tool_util.patches"
VENDORED = "_vendor.galaxy_tool_patches"
# The package's submodules, as attributes of this module.
SUBMODULES = ("checks", "codes", "collection", "database", "engine", "hg", "keys", "model", "xmlutil")


def _import_package() -> tuple[str, ModuleType]:
    importlib.import_module("galaxy.tool_util")  # galaxy-tool-util itself, which the vendored copy needs as well
    if importlib.util.find_spec(INSTALLED) is None:
        return VENDORED, importlib.import_module(VENDORED)
    return INSTALLED, importlib.import_module(INSTALLED)


NAME, package = _import_package()
SOURCE = "galaxy-tool-util" if NAME == INSTALLED else "vendored"

checks = importlib.import_module(f"{NAME}.checks")
codes = importlib.import_module(f"{NAME}.codes")
collection = importlib.import_module(f"{NAME}.collection")
database = importlib.import_module(f"{NAME}.database")
engine = importlib.import_module(f"{NAME}.engine")
hg = importlib.import_module(f"{NAME}.hg")
keys = importlib.import_module(f"{NAME}.keys")
model = importlib.import_module(f"{NAME}.model")
xmlutil = importlib.import_module(f"{NAME}.xmlutil")
