"""Build the wheel from reviewed resources, including when an older build directory exists."""
import json
from pathlib import Path

from setuptools import setup
from setuptools.command.install_lib import install_lib

ROOT = Path(__file__).resolve().parent
RESOURCES = json.loads((ROOT / 'distribution-manifest.json').read_text(encoding='utf-8'))['wheel_framework']

CLI_MODULES = (
    '__init__', '__main__', '_root', '_ui', 'adapters', 'brand_art', 'check', 'cli', 'delivery', 'delivery_executor', 'delivery_native',
    'experience', 'experience_events', 'experience_journal', 'initializer', 'measurement', 'mission',
    'mission_run', 'native_git', 'native_mcp', 'preflight', 'protect', 'result_template', 'safety', 'worker', 'worker_codewhale',
)


class InstallWheelFiles(install_lib):
    def install(self):
        # setuptools normally copies the entire build/lib tree, including stale resources.
        files = {Path('kuwaken/_framework') / name: ROOT / name for name in RESOURCES}
        for module in CLI_MODULES:
            relative = Path('kuwaken') / (module + '.py')
            files[relative] = ROOT / relative
        outputs = []
        for relative, source in sorted(files.items()):
            destination = Path(self.install_dir) / relative
            self.mkpath(str(destination.parent))
            self.copy_file(str(source), str(destination))
            outputs.append(str(destination))
        return outputs


setup(package_data={'kuwaken._framework': RESOURCES}, cmdclass={'install_lib': InstallWheelFiles})
