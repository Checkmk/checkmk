# Testing rules

The testing guidelines live in the developer documentation. Before you write,
change or debug tests, read
[doc/documentation/dev-testing.rst](doc/documentation/dev-testing.rst) and the
guides below that apply to your change.

| Guide                                                                   | Read when you                                                       |
| ----------------------------------------------------------------------- | ------------------------------------------------------------------- |
| [Test classification](doc/documentation/dev-testing-classification.rst) | add a test file, pick a directory, run tests, or deal with editions |
| [Flaky tests](doc/documentation/dev-testing-flaky.rst)                  | write a site test or investigate an intermittent failure            |
| [Python / pytest](doc/documentation/dev-testing-python.rst)             | write or change a Python test                                       |
| [Vue / vitest](doc/documentation/dev-testing-vue.rst)                   | write or change a test of Vue code                                  |
| [BAZEL.md](BAZEL.md#running-tests)                                      | run tests: one file, one test, an edition, or what CI runs          |

The core rules: test behavior through the public surface, inject dependencies
instead of patching Checkmk code, and cover one behavior per test.

## Self-check before finishing

**Every test**

- The test name states the behavior, not the function under test.
- The test uses only the public surface; it calls no private functions.
- No Checkmk code is patched; collaborators are injected.
- No check on how a mock was called where a result or state could be
  checked instead.
- No test-mode flag, and no Protocol or factory that only the test uses, in
  new production code. A parameter for time, randomness or I/O with the
  production value as default is fine, even if only the test changes it.
  Legacy code may need such seams to get under test before it is
  restructured.
- Each test covers one behavior, and no behavior is tested at two levels.
- Arrange, Act and Assert are separated by blank lines, not comments.
- Every bug fix has a regression test that fails without the fix.

**Placement and editions**

- The test module mirrors its source module's path.
- No new suite in
  `tests/system/{singlesite,multisite,gui,gui_crawl,update,plugins}/`.
- No package or integration test is skipped by edition.
- No doctest is the only coverage of some logic.

**Site tests and flakes**

- No assertion right after a site action (REST call, activate changes, UI
  click) without waiting for the effect.
- No skip, xfail, retry or loosened assertion added to get past an
  intermittent failure without a confirmed ticket.
- A site test of a gated feature switches its flag with `feature_flag`,
  and both states are tested: the feature with the flag on, its absence
  with the flag off. No site test writes the flag file or relies on a
  flag's default.

**Python**

- Every `Mock()` has `spec=`.
- No `if` on a parametrized argument; split into one test per behavior.
- No test with several `pytest.raises` blocks; parametrize.
- No bare `assert` in `tests/testlib`; raise `AssertionError` or
  `RuntimeError` with a message.

**Vue**

- No `@vue/test-utils`, and no assertions on emitted events, mock calls, CSS
  classes or input values; use `@testing-library/vue` against roles and
  rendered text.
