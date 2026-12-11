import glob
import json
import re
import unittest
from pathlib import Path

from tests.helpers import LOCALES

PLACEHOLDER = re.compile(r"\{(\w+)\}")


class LocaleTests(unittest.TestCase):
    def setUp(self):
        self.files = sorted(glob.glob(str(LOCALES / "*.json")))
        self.en = json.loads((LOCALES / "en.json").read_text(encoding="utf-8"))

    def test_every_supported_language_has_a_file(self):
        from core.i18n import SUPPORTED_LANGUAGES

        codes = {code for code, _f, _n in SUPPORTED_LANGUAGES}
        self.assertEqual(len(codes), 13)
        self.assertEqual({Path(p).stem for p in self.files}, codes)

    def test_html_tags_balanced(self):
        tag = re.compile(r"<(/?)(b|i|code|pre|a)\b[^>]*>")
        for path in self.files:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            for key, val in data.items():
                stack = []
                for close, name in tag.findall(val):
                    if close:
                        self.assertTrue(stack and stack.pop() == name, f"{Path(path).stem}:{key}")
                    else:
                        stack.append(name)
                self.assertEqual(stack, [], f"{Path(path).stem}:{key}")
                if Path(path).stem in ("uk", "fa", "ar", "zh"):  # languages translated one-to-one from English
                    self.assertEqual(len(tag.findall(val)), len(tag.findall(self.en[key])), f"{Path(path).stem}:{key}")

    def test_same_keys_and_placeholders(self):
        for path in self.files:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            with self.subTest(locale=path):
                self.assertEqual(set(data), set(self.en), "anahtar seti farkli")
                for key, val in data.items():
                    self.assertEqual(
                        set(PLACEHOLDER.findall(val)), set(PLACEHOLDER.findall(self.en[key])), key
                    )

    def test_templates_format(self):
        from core.i18n import Translator

        for code in ("tr", "en", "ru", "uk", "fa", "ar", "zh"):
            tr = Translator(LOCALES, code)
            for key, val in self.en.items():
                names = PLACEHOLDER.findall(val)
                tr.t(key, **{n: "x" for n in names})  # no KeyError / ValueError


if __name__ == "__main__":
    unittest.main()
