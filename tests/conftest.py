import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
# Parallel workers share this machine's /tmp; real tasks have a container each.
os.environ["PLE_WORK"] = f"/tmp/ple-{os.environ.get('PYTEST_XDIST_WORKER', 'main')}"
