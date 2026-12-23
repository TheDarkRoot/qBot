"""Integrity of the split router.py structure (v2.15.0)."""

import inspect
import unittest

import handlers.router as R
from handlers.router_parts import common, updates
from tests.helpers import ROOT


class StructureTests(unittest.TestCase):
    def test_base_dir_points_to_install_root(self):
        self.assertTrue((common._BASE_DIR / "main.py").is_file(), common._BASE_DIR)
        self.assertEqual(updates._UPDATER_SCRIPT, ROOT / "deploy" / "qbot_update.sh")

    def test_no_method_defined_twice(self):
        seen = {}
        for klass in R.BotRouter.__mro__[:-1]:
            for name, val in vars(klass).items():
                fn = val.__func__ if isinstance(val, (staticmethod, classmethod)) else val
                if inspect.isfunction(fn):
                    self.assertNotIn(name, seen, f"{name}: {seen.get(name)} and {klass.__name__}")
                    seen[name] = klass.__name__
        self.assertGreater(len(seen), 100)

    def test_router_stays_small(self):
        lines = len((ROOT / "handlers" / "router.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(lines, 700, "router.py is growing again; put new screens in handlers/features/ or handlers/router_parts/")

    def test_feature_modules_are_registered(self):
        import importlib
        import pkgutil

        import handlers.features as F

        mods = {m.name for m in pkgutil.iter_modules(F.__path__) if not m.name.startswith("_")}
        registered = {cls.__module__.rsplit(".", 1)[-1] for cls in F.FEATURE_MIXINS}
        self.assertEqual(mods, registered, "every handlers/features module must be listed in FEATURE_MIXINS")
        for name in mods:
            importlib.import_module(f"handlers.features.{name}")
        for mixin in F.FEATURE_MIXINS:
            self.assertTrue(issubclass(R.BotRouter, mixin), f"{mixin.__name__} must be a base class of BotRouter")
        for kind in F.FEATURE_ROUTES:
            self.assertTrue(callable(getattr(R.BotRouter, f"_cb_{kind}", None)), f"no _cb_{kind} for the route {kind!r}")

    def test_panels_still_reach_router_methods(self):
        for name in ("_send_panel", "_update_msg", "_render_settings_security", "_render_backup_panel" if hasattr(R.BotRouter, "_render_backup_panel") else "_render_menu",
                     "_show_detail", "_render_disk_guard_panel", "_trigger_self_update", "_consume_pending_input"):
            self.assertTrue(callable(getattr(R.BotRouter, name)), name)


if __name__ == "__main__":
    unittest.main()
