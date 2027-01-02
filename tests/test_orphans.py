"""Nothing unused stays behind: modules and translations."""

from __future__ import annotations

import json
import re
import unittest

from tests.helpers import ROOT


class NoOrphansTests(unittest.TestCase):
    """What a removed feature tends to leave behind."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.files = [p for p in ROOT.rglob("*.py") if p.relative_to(ROOT).parts[0] in
                     ("api", "core", "handlers", "monitor", "telegram", "main.py", "setup.py")]
        cls.code = "\n".join(p.read_text(encoding="utf-8") for p in cls.files)

    def test_every_translation_is_used(self) -> None:
        keys = json.loads((ROOT / "locales" / "en.json").read_text(encoding="utf-8"))
        # keys built at run time: t(f"role_{x}"), t('ss_mode_' + m)
        built = tuple(set(re.findall(r"""f["'](\w+_)\{""", self.code)) | set(re.findall(r"""["'](\w+_)["'] ?\+""", self.code)))
        unused = [k for k in keys if not re.search(rf"""["']{k}["']""", self.code) and not k.startswith(built)]
        self.assertEqual(unused, [])

    def test_every_module_is_imported(self) -> None:
        for p in self.files:
            rel = p.relative_to(ROOT).with_suffix("")
            if rel.name == "__init__" or len(rel.parts) == 1:
                continue
            pkg, name = ".".join(rel.parts[:-1]), rel.name
            found = re.search(rf"(from|import) {re.escape(pkg)}\.{name}\b", self.code) \
                or re.search(rf"from {re.escape(pkg)} import (\([^)]*|[^\n]*)\b{name}\b", self.code)
            self.assertTrue(found, f"{rel} is never imported")


if __name__ == "__main__":
    unittest.main()
