"""Tests of tools/galaxy_patches.py, which imports Galaxy's tool patch package: the installed galaxy.tool_util.patches
when galaxy-tool-util has it, else the vendored copy in tools/_vendor/galaxy_tool_patches/.

Each branch runs in a fresh interpreter, so the modules it imports don't leak into this one.

    python -I -B -m unittest discover -s tests     (or: make test)
"""

import importlib.util
import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
VENDORED = os.path.join(TOOLS, "_vendor", "galaxy_tool_patches")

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
REPORT = f"""
import json, sys
sys.path.insert(0, {TOOLS!r})
import galaxy_patches as g
print(json.dumps({{
    "source": g.SOURCE,
    "package": g.package.__name__,
    "submodules": {{name: getattr(g, name).__name__ for name in g.SUBMODULES}},
    "patch_file": g.model.PatchFile.__module__,
}}))
"""


def run(setup):
    """The shim's report in a fresh interpreter after setup, or the CompletedProcess when it fails."""
    out = subprocess.run([sys.executable, "-I", "-B", "-c", setup + REPORT], capture_output=True, text=True)
    return json.loads(out.stdout) if out.returncode == 0 else out


class GalaxyPatchesShimTest(unittest.TestCase):
    def assertFrom(self, report, name, source):
        self.assertIsInstance(report, dict, getattr(report, "stderr", ""))
        self.assertEqual(report["source"], source)
        self.assertEqual(report["package"], name)
        names = ("checks", "codes", "collection", "database", "engine", "hg", "keys", "model", "xmlutil")
        self.assertEqual(report["submodules"], {n: f"{name}.{n}" for n in names})
        self.assertEqual(report["patch_file"], f"{name}.model")

    def test_vendored_when_galaxy_tool_util_lacks_the_package(self):
        self.assertFrom(
            run('import sys\nsys.modules["galaxy.tool_util.patches"] = None\n'),
            "_vendor.galaxy_tool_patches",
            "vendored",
        )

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

    def test_other_import_errors_are_raised(self):
        # without galaxy-tool-util (no site-packages) the vendored copy can't import either: the shim doesn't hide that
        out = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", REPORT], capture_output=True, text=True)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("ModuleNotFoundError: No module named 'galaxy'", out.stderr)
        self.assertNotIn("_vendor", out.stderr)


if __name__ == "__main__":
    unittest.main()
