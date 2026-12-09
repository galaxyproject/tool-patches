"""Tests of the vendored Galaxy tool patch package: tools/galaxy_patches.py, which imports the installed
galaxy.tool_util.patches when galaxy-tool-util has it, else the vendored copy in tools/_vendor/galaxy_tool_patches/; and
tools/vendor_sync.py, which replaces that copy.

Each shim case runs in a fresh interpreter, so the modules it imports don't leak into this one. The sync cases run on a
temporary directory, without the network.

    make test     (or: python -I -B tests/test_galaxy_patches.py)
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
VENDOR = os.path.join(TOOLS, "_vendor")
VENDORED = os.path.join(VENDOR, "galaxy_tool_patches")
sys.path.insert(0, TOOLS)

import vendor_sync  # noqa: E402

# Load the vendored copy under Galaxy's name, as an installed galaxy-tool-util with the package would provide it.
INSTALL_VENDORED_AS_GALAXY = f"""
import importlib.util, sys
import galaxy.tool_util
spec = importlib.util.spec_from_file_location(
    "galaxy.tool_util.patches", {os.path.join(VENDORED, "__init__.py")!r}, submodule_search_locations=[{VENDORED!r}]
)
module = importlib.util.module_from_spec(spec)
sys.modules["galaxy.tool_util.patches"] = module
spec.loader.exec_module(module)
galaxy.tool_util.patches = module
"""
# An installed galaxy.tool_util.patches that is there but fails to import.
INSTALL_BROKEN_PACKAGE = """
import importlib.abc, importlib.machinery, sys
class Broken(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path, target=None):
        return importlib.machinery.ModuleSpec(name, self, is_package=True) if name == "galaxy.tool_util.patches" else None
    def create_module(self, spec):
        return None
    def exec_module(self, module):
        raise ImportError("the installed package is broken")
sys.meta_path.insert(0, Broken())
"""
WITHOUT_THE_PACKAGE = 'import sys\nsys.modules["galaxy.tool_util.patches"] = None\n'
REPORT = f"""
import json, sys
sys.path.insert(0, {TOOLS!r})
import galaxy_patches as g
print(json.dumps({{
    "source": g.SOURCE,
    "package": g.package.__name__,
    "file": g.package.__file__,
    "submodules": {{name: getattr(g, name).__name__ for name in g.SUBMODULES}},
    "patch_file": g.model.PatchFile.__module__,
    "root_names": [name for name in g.package.__all__ if getattr(g, name, None) is not getattr(g.package, name)],
}}))
"""
# The vendored copy at work: a file validated by its model and applied by its engine.
SMOKE = f"""
import sys
from lxml import etree
sys.path.insert(0, {TOOLS!r})
import galaxy_patches as g
patch = g.model.PatchFile.model_validate({{
    "format_version": 1,
    "kind": "security",
    "reproducibility": "unusual_inputs",
    "reproducibility_doc": "Quotes x.",
    "ops": [{{"replace_text": {{"path": "command", "old": "$x", "new": "'$x'", "occurrences": 1}}}}],
    "checks": [{{"absent": {{"path": "command", "pattern": "(?<!')\\\\$x", "reason": "x reaches the shell."}}}}],
}})
tree = etree.ElementTree(etree.fromstring('<tool id="t" name="t" version="1"><command>echo $x</command></tool>'))
(unit,) = g.engine.plan_units(patch, None)
result = g.engine.evaluate_unit(tree, [op.body for op in unit.ops])
assert result.state == g.engine.APPLIED, result
assert result.tree.getroot().findtext("command") == "echo '$x'"
assert not g.checks.check_passes(tree.getroot(), patch.checks[0])
assert g.checks.check_passes(result.tree.getroot(), patch.checks[0])
print(g.SOURCE)
"""


def python(code, *flags):
    return subprocess.run([sys.executable, "-I", "-B", *flags, "-c", code], capture_output=True, text=True)


def run(setup):
    """The shim's report in a fresh interpreter after setup, or the CompletedProcess when it fails."""
    out = python(setup + REPORT)
    return json.loads(out.stdout) if out.returncode == 0 else out


class GalaxyPatchesShimTest(unittest.TestCase):
    def assertFrom(self, report, name, source):
        self.assertIsInstance(report, dict, getattr(report, "stderr", ""))
        self.assertEqual(report["source"], source)
        self.assertEqual(report["package"], name)
        names = ("checks", "codes", "collection", "database", "engine", "hg", "keys", "model", "xmlutil")
        self.assertEqual(report["submodules"], {n: f"{name}.{n}" for n in names})
        self.assertEqual(report["patch_file"], f"{name}.model")
        self.assertEqual(report["root_names"], [], "the package root's __all__ names the shim doesn't export")
        if source == "vendored":
            self.assertEqual(report["file"], os.path.join(VENDORED, "__init__.py"))

    def test_vendored_when_galaxy_tool_util_lacks_the_package(self):
        self.assertFrom(run(WITHOUT_THE_PACKAGE), "_vendor.galaxy_tool_patches", "vendored")

    def test_installed_when_galaxy_tool_util_has_the_package(self):
        self.assertFrom(run(INSTALL_VENDORED_AS_GALAXY), "galaxy.tool_util.patches", "galaxy-tool-util")

    def test_this_environment(self):
        installed = importlib.util.find_spec("galaxy.tool_util.patches") is not None
        expected = (
            ("galaxy.tool_util.patches", "galaxy-tool-util")
            if installed
            else ("_vendor.galaxy_tool_patches", "vendored")
        )
        self.assertFrom(run(""), *expected)

    def test_the_vendored_copy_validates_applies_and_checks(self):
        out = python(WITHOUT_THE_PACKAGE + SMOKE)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "vendored")

    def test_another_vendor_on_sys_path_doesnt_stand_in_for_the_copy(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "_vendor", "galaxy_tool_patches"))
            for rel in ("_vendor/__init__.py", "_vendor/galaxy_tool_patches/__init__.py"):
                with open(os.path.join(d, rel), "w") as f:
                    f.write("raise ImportError('not the vendored copy')\n")
            setup = WITHOUT_THE_PACKAGE + f"sys.path[:0] = [{d!r}, {TOOLS!r}]\n"
            self.assertFrom(run(setup), "_vendor.galaxy_tool_patches", "vendored")

    def test_another_vendor_already_imported_is_an_error(self):
        out = run(WITHOUT_THE_PACKAGE + "import types\nsys.modules['_vendor'] = types.ModuleType('_vendor')\n")
        self.assertNotIsInstance(out, dict)
        self.assertIn("ImportError: another _vendor module is already imported", out.stderr)

    def test_an_installed_package_that_fails_to_import_raises(self):
        out = run(INSTALL_BROKEN_PACKAGE)
        self.assertNotIsInstance(out, dict)
        self.assertIn("ImportError: the installed package is broken", out.stderr)
        self.assertNotIn("_vendor", out.stderr)

    def test_other_import_errors_are_raised(self):
        # without galaxy-tool-util (no site-packages) the vendored copy can't import either: the shim doesn't hide that
        out = python(REPORT, "-S")
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("ModuleNotFoundError: No module named 'galaxy'", out.stderr)
        self.assertNotIn("_vendor", out.stderr)


SHA = "0123456789abcdef0123456789abcdef01234567"
DATE = "2026-12-09T00:00:00Z"
PREFIX = vendor_sync.SOURCE_DIR + "/"
FILES = {
    PREFIX + "__init__.py": b"new init\n",
    PREFIX + "builtin/collection.yml": b"new collection\n",
    vendor_sync.SOURCE_LICENSE: b"new license\n",
}


class VendorSyncTest(unittest.TestCase):
    """vendor_sync.install on a copy of tools/_vendor/'s layout: an old tree with a file the new one doesn't have."""

    def setUp(self):
        self.vendor = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.vendor)
        shutil.copy(os.path.join(VENDOR, "VENDORED.md"), self.vendor)
        self.write("galaxy_tool_patches/__init__.py", b"old init\n")
        self.write("galaxy_tool_patches/stale.py", b"old stale\n")
        self.write("LICENSE.txt", b"old license\n")
        self.before = self.snapshot()

    def write(self, rel, data):
        path = os.path.join(self.vendor, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def snapshot(self):
        """{relative path: bytes} of every file under the vendor directory."""
        out = {}
        for d, _, files in os.walk(self.vendor):
            for name in files:
                path = os.path.join(d, name)
                with open(path, "rb") as f:
                    out[os.path.relpath(path, self.vendor)] = f.read()
        return out

    def assertUnchanged(self):
        self.assertEqual(self.snapshot(), self.before)

    def test_install_replaces_the_tree_and_the_commit(self):
        self.assertEqual(vendor_sync.install(SHA, DATE, FILES, self.vendor), 2)
        after = self.snapshot()
        md = after.pop("VENDORED.md").decode()
        self.assertEqual(
            after,
            {
                os.path.join("galaxy_tool_patches", "__init__.py"): b"new init\n",
                os.path.join("galaxy_tool_patches", "builtin", "collection.yml"): b"new collection\n",
                "LICENSE.txt": b"new license\n",
            },
        )
        self.assertIn(f"- Commit: `{SHA}`\n", md)
        self.assertIn(f"- Commit date: {DATE}\n", md)

    def test_a_vendored_md_without_the_commit_line_changes_nothing(self):
        md = self.before["VENDORED.md"].decode()
        self.write("VENDORED.md", md.replace("- Commit: `", "- Commit `").encode())
        self.before = self.snapshot()
        with self.assertRaisesRegex(SystemExit, "expected one '- Commit: `SHA`' line"):
            vendor_sync.install(SHA, DATE, FILES, self.vendor)
        self.assertUnchanged()

    def test_a_package_without_init_changes_nothing(self):
        files = {k: v for k, v in FILES.items() if not k.endswith("__init__.py")}
        with self.assertRaisesRegex(SystemExit, "is missing"):
            vendor_sync.install(SHA, DATE, files, self.vendor)
        self.assertUnchanged()

    def test_an_unexpected_archive_path_changes_nothing(self):
        with self.assertRaisesRegex(SystemExit, "refusing an unexpected path"):
            vendor_sync.install(SHA, DATE, {**FILES, PREFIX + "../escape.py": b"x"}, self.vendor)
        self.assertUnchanged()

    def test_a_failure_to_rename_the_new_tree_restores_the_old_one(self):
        rename = os.rename

        def failing(src, dst):
            if os.path.basename(src) == "new":
                raise OSError("rename failed")
            rename(src, dst)

        with mock.patch.object(vendor_sync.os, "rename", failing), self.assertRaisesRegex(OSError, "rename failed"):
            vendor_sync.install(SHA, DATE, FILES, self.vendor)
        self.assertUnchanged()


if __name__ == "__main__":
    unittest.main()
