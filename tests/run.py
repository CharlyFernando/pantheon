"""Run every Pantheon test: python3 -I ~/.agents/skills/pantheon/tests/run.py"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))
sys.path.insert(0, HERE)

_killpg = os.killpg


def _guarded_killpg(pgid, sig):
    if pgid <= 1 or pgid == os.getpgrp():
        raise AssertionError(f"killpg({pgid}, {sig}) would signal the test runner's own group")
    return _killpg(pgid, sig)


os.killpg = _guarded_killpg

if __name__ == "__main__":
    pattern = sys.argv[1] if len(sys.argv) > 1 else "test_*.py"
    suite = unittest.defaultTestLoader.discover(HERE, pattern=pattern, top_level_dir=HERE)
    if len(sys.argv) > 2:
        wanted = sys.argv[2]

        def flatten(tests):
            for test in tests:
                if isinstance(test, unittest.TestSuite):
                    yield from flatten(test)
                elif wanted in test.id():
                    yield test

        suite = unittest.TestSuite(flatten(suite))
    result = unittest.TextTestRunner(verbosity=2 if len(sys.argv) > 1 else 1).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
