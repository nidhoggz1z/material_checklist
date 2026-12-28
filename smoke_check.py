"""Exercise the same HTTP contract from source and an isolated source archive."""
from pathlib import Path
import unittest


if __name__ == "__main__":
    tests = Path(__file__).resolve().parent / "tests"
    suite = unittest.defaultTestLoader.discover(str(tests), pattern="test_task_packaged_http.py")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
