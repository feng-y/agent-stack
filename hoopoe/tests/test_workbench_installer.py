from pathlib import Path
import runpy
import subprocess
from tempfile import TemporaryDirectory
import unittest
import venv
import zipfile

INSTALLER = Path(__file__).resolve().parents[2] / "scripts/install-hoopoe-workbench.py"
install_python = runpy.run_path(str(INSTALLER))["install_python"]


class WorkbenchInstallerTests(unittest.TestCase):
    def test_isolated_package_keeps_scripts_metadata_and_executable_resources(self):
        with TemporaryDirectory() as tmp:
            dest = Path(tmp) / "with spaces"
            dest.mkdir()
            wheel = dest / "chief_time-1-py3-none-any.whl"
            with zipfile.ZipFile(wheel, "w") as archive:
                archive.writestr("chief_time/__init__.py", "")
                archive.writestr("chief_time/cli.py", "def main(): print('cli')\ndef legacy_main(): print('legacy')")
                archive.writestr("chief_time-1.dist-info/METADATA", "Name: chief-time\nVersion: 1\n")
                helper = zipfile.ZipInfo("chief_time/tools/hc-session")
                helper.external_attr = 0o100755 << 16
                archive.writestr(helper, "fixture")
            py = install_python(dest, wheel)
            for name, expected in (("hoopoe-cli", "cli"), ("chief-time", "legacy")):
                self.assertEqual(subprocess.check_output([py.parent / name], text=True).strip(), expected)
            subprocess.run([py, "-I", "-c", """
import chief_time, importlib.metadata, importlib.util, os
from pathlib import Path
assert importlib.metadata.version('chief-time') == '1'
assert importlib.util.find_spec('pip') is None
assert os.access(Path(chief_time.__file__).parent/'tools/hc-session', os.X_OK)
"""], check=True)

    def test_install_from_copied_interpreter_survives_removing_old_release(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            old, new = root / "old", root / "new"
            venv.EnvBuilder(symlinks=False).create(old)
            wheel = root / "chief_time-1-py3-none-any.whl"
            with zipfile.ZipFile(wheel, "w") as archive:
                archive.writestr("chief_time/__init__.py", "value = 42")
            subprocess.run([old / "bin/python", "-I", "-c", """
from pathlib import Path
import runpy, sys
runpy.run_path(sys.argv[1])['install_python'](Path(sys.argv[2]), Path(sys.argv[3]))
""", INSTALLER, new, wheel], check=True)
            old.rename(root / "retired")
            subprocess.run([new / "venv/bin/python", "-I", "-c",
                            "import chief_time; assert chief_time.value == 42"], check=True)

    def test_only_package_and_metadata_may_be_written(self):
        for name in ("chief_time/../../escape", "/absolute", "other.pth", "chief_time-1.data/scripts/bad"):
            with self.subTest(name=name), TemporaryDirectory() as tmp:
                dest = Path(tmp)
                wheel = dest / "chief_time-1-py3-none-any.whl"
                with zipfile.ZipFile(wheel, "w") as archive:
                    archive.writestr(name, "fixture")
                with self.assertRaisesRegex(ValueError, "unexpected wheel member"):
                    install_python(dest, wheel)
