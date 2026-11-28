#!/usr/bin/env python3
"""一次运行交接样本检查与编译器测试。"""

import unittest


def main() -> int:
    loader = unittest.TestLoader()
    suite = unittest.TestSuite([
        loader.discover("tests", top_level_dir="."),
        loader.loadTestsFromName("test_fixture_tool"),
    ])
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
