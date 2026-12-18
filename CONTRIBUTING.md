# Contributing

1. Create a disposable Windows test directory; never use a personal package cache in tests.
2. Run `python -m unittest discover -s tests -v` on Python 3.12, 3.13, and 3.14.
3. For filesystem changes, add an interruption, path-tampering, or rollback test before changing implementation.
4. Keep the no-dependency runtime and preserve the fail-closed safety model.
5. Use clear commit messages and update both `README.md` and `README.zh-CN.md` for user-visible behavior.

Pull requests should explain the invariant being protected and include literal test output.
