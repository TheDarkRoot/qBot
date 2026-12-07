import compileall
import unittest

from tests.helpers import ROOT


class ImportTests(unittest.TestCase):
    def test_compile_all(self):
        self.assertTrue(compileall.compile_dir(str(ROOT), quiet=1, maxlevels=4))

    def test_import_main(self):
        import main

        self.assertRegex(main.APP_VERSION, r"^\d+\.\d+\.\d+$")


if __name__ == "__main__":
    unittest.main()
