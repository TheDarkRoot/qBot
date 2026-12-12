## What does this change?

<!-- A short description and the reason for the change. Link the issue if there is one (Fixes #123). -->

## Checklist

- [ ] Tests added or updated, and `python3 -m unittest discover -s tests -t .` passes
- [ ] `ruff check .` and `mypy .` are clean
- [ ] New or changed texts exist in **all 13** `locales/*.json` files with the same `{placeholders}`
- [ ] Settings are changed only through `self._settings.save(...)` (see CONTRIBUTING.md)
- [ ] New background features are **off by default**
- [ ] No new runtime dependency (Python standard library only)
- [ ] README / CHANGELOG updated if users will notice the change
