"""Galaxy's tool patch package, galaxy.tool_util.patches: the installed one when galaxy-tool-util has it, else the copy
vendored in tools/_vendor/galaxy_tool_patches/ (tools/_vendor/VENDORED.md).

Galaxy is the source of truth for the tool patch format: the patch file model and its validation, the op engine, check
evaluation, selector rules, keys and collection loading. Our code reaches the package only through this module:

    import galaxy_patches

    galaxy_patches.PatchFile.model_validate(data)
    galaxy_patches.engine.evaluate_unit(tree, bodies)
    galaxy_patches.evaluate_check(root, check)

It exposes the package's submodules (SUBMODULES) and the names of the package root's __all__, in that order. Use a
name from the root when the root exports it (galaxy_patches.PatchFile, galaxy_patches.op_touches_dependencies), and a
submodule only for what the root doesn't export (galaxy_patches.engine.APPLIED, galaxy_patches.xmlutil.parse_fragment).

Which copy wins: the installed package whenever the galaxy-tool-util this interpreter imports has it, whatever its
version (even one older than the vendored commit); the vendored copy only when that galaxy-tool-util lacks the package.
SOURCE says which copy was imported. An import error of galaxy-tool-util itself, or of an installed package that is
there but broken, is raised, never hidden by the fallback.

That galaxy-tool-util is the `galaxy` package importable when this module is first imported (the vendored copy needs
it as well). Where a tool puts a Galaxy checkout's lib/ on sys.path instead (the private collection's
TOOL_PATCHES_GALAXY_LIB, which tools/checker.py applies), that has to happen before anything imports Galaxy, this module
included; checker.py refuses to start when Galaxy was already imported from elsewhere.

The vendored copy is loaded by file location as the package `_vendor` (tools/_vendor/__init__.py), never looked up on
sys.path, so no other `_vendor` can stand in for it; a different `_vendor` already imported is an error.
"""

import importlib
import importlib.util
import os
import sys
from types import ModuleType
from typing import TYPE_CHECKING

HERE = os.path.dirname(os.path.abspath(__file__))
VENDOR_DIR = os.path.join(HERE, "_vendor")

INSTALLED = "galaxy.tool_util.patches"
VENDORED = "_vendor.galaxy_tool_patches"
# The package's submodules, as attributes of this module.
SUBMODULES = ("checks", "codes", "collection", "database", "engine", "hg", "keys", "model", "xmlutil")


def _vendor_package() -> ModuleType:
    """tools/_vendor as the package `_vendor`, loaded by file location."""
    init = os.path.join(VENDOR_DIR, "__init__.py")
    module = sys.modules.get("_vendor")
    if module is not None:
        if os.path.realpath(getattr(module, "__file__", None) or "") != os.path.realpath(init):
            raise ImportError(f"another _vendor module is already imported ({module!r}), not {VENDOR_DIR}")
        return module
    spec = importlib.util.spec_from_file_location("_vendor", init, submodule_search_locations=[VENDOR_DIR])
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["_vendor"] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules["_vendor"]
        raise
    return module


def _import_package() -> tuple[str, ModuleType]:
    importlib.import_module("galaxy.tool_util")  # galaxy-tool-util itself, which the vendored copy needs as well
    if importlib.util.find_spec(INSTALLED) is None:
        _vendor_package()
        return VENDORED, importlib.import_module(VENDORED)
    return INSTALLED, importlib.import_module(INSTALLED)


NAME, package = _import_package()
SOURCE = "galaxy-tool-util" if NAME == INSTALLED else "vendored"

if TYPE_CHECKING:
    # mypy reads Galaxy's types from the vendored copy (pyproject.toml leaves the copy's own errors to Galaxy).
    from _vendor.galaxy_tool_patches import checks, codes, collection, database, engine, hg, keys, model, xmlutil
else:
    checks = importlib.import_module(f"{NAME}.checks")
    codes = importlib.import_module(f"{NAME}.codes")
    collection = importlib.import_module(f"{NAME}.collection")
    database = importlib.import_module(f"{NAME}.database")
    engine = importlib.import_module(f"{NAME}.engine")
    hg = importlib.import_module(f"{NAME}.hg")
    keys = importlib.import_module(f"{NAME}.keys")
    model = importlib.import_module(f"{NAME}.model")
    xmlutil = importlib.import_module(f"{NAME}.xmlutil")

# The package root's public names (its __all__, in that order).
if TYPE_CHECKING:
    import _vendor.galaxy_tool_patches as _root
else:
    _root = package
AdvisoryInfo = _root.AdvisoryInfo
BUILTIN = _root.BUILTIN
check_passes = _root.check_passes
check_script_guard = _root.check_script_guard
CheckEvaluation = _root.CheckEvaluation
CheckHit = _root.CheckHit
ChecksOutcome = _root.ChecksOutcome
classify_and_apply = _root.classify_and_apply
CodeEntry = _root.CodeEntry
collection_digest = _root.collection_digest
collection_files_digest = _root.collection_files_digest
CollectionError = _root.CollectionError
CollectionRef = _root.CollectionRef
compare_parameter_models = _root.compare_parameter_models
evaluate_check = _root.evaluate_check
evaluate_ops = _root.evaluate_ops
evaluate_patch_file = _root.evaluate_patch_file
expanded_sha256_problem = _root.expanded_sha256_problem
failed_checks = _root.failed_checks
FileEvaluation = _root.FileEvaluation
key_for_path = _root.key_for_path
key_from_ids = _root.key_from_ids
key_info_for_path = _root.key_info_for_path
load_tool_patch_database = _root.load_tool_patch_database
MismatchReason = _root.MismatchReason
NotAKeyReason = _root.NotAKeyReason
NULL_ENTRY_MESSAGE = _root.NULL_ENTRY_MESSAGE
NULL_MESSAGE = _root.NULL_MESSAGE
NULL_REQUIRED_MESSAGE = _root.NULL_REQUIRED_MESSAGE
NULL_VALUE = _root.NULL_VALUE
op_touches_dependencies = _root.op_touches_dependencies
OpApplication = _root.OpApplication
OpsApplication = _root.OpsApplication
OpsEvaluation = _root.OpsEvaluation
parameter_model_changed = _root.parameter_model_changed
ParameterModelComparison = _root.ParameterModelComparison
parse_patch_yaml = _root.parse_patch_yaml
patch_key = _root.patch_key
PatchCollection = _root.PatchCollection
PatchFile = _root.PatchFile
PatchKey = _root.PatchKey
patches_as_dicts = _root.patches_as_dicts
PatchPolicy = _root.PatchPolicy
PatchProblem = _root.PatchProblem
PatchState = _root.PatchState
PatchValidation = _root.PatchValidation
PathKeyInfo = _root.PathKeyInfo
script_sha256_problem = _root.script_sha256_problem
ScriptGuard = _root.ScriptGuard
ScriptGuardOutcome = _root.ScriptGuardOutcome
ScriptGuardResult = _root.ScriptGuardResult
selector_problems = _root.selector_problems
selector_reaches_dependencies = _root.selector_reaches_dependencies
SkippedPath = _root.SkippedPath
ToolPatchCollectionsSummary = _root.ToolPatchCollectionsSummary
ToolPatchDatabase = _root.ToolPatchDatabase
ToolPatchInfo = _root.ToolPatchInfo
UnitEvaluation = _root.UnitEvaluation
UnitMismatch = _root.UnitMismatch
UnitResult = _root.UnitResult
UnmatchedElement = _root.UnmatchedElement
UpstreamInfo = _root.UpstreamInfo
validate_patch_bytes = _root.validate_patch_bytes
validate_patch_data = _root.validate_patch_data
