# cmk-repo-checks

First-party checkers that enforce conventions of this repository itself.
The tools in this package analyze the repo's source and `BUILD` files rather than shipping as part of the product.

New checks of single targets should be added as modules under `cmk/repo_checks/` that `repo_checks.py` runs, with tests under `cmk_repo_checks_tests/`.
Checks of the whole repository, such as bazel-lint-coverage, get their own targets.

## How the per-target checks run

deballast, license-header and python-extension share one Bazel aspect, `repo_checks.bzl`.
It runs `cmk/repo_checks/repo_checks.py` once per target with the checks that apply to it, so the startup of the Python tool, which dominates their run time, is paid once per target instead of once per check.
Results are cached per target and re-checked incrementally.
`cmk_repo_checks_tests/` runs the aspect on fixture targets and tests which checks each of them gets.
`bazel lint` skips the fixtures tagged `repo-checks-fixture`, whose findings are deliberate; the test checks them with an instance of the aspect made with `visit_fixtures = True`.

The aspect is registered as a linter in `.aspect/cli/config.yaml`, so interactive use is plain `bazel lint`, which prints the findings alongside the other linters:

```console
bazel lint //cmk/gui/wato:wato
bazel lint //cmk/gui/...
```

For CI and scripted consumption, `--config=repo-checks` materializes the report files per target in `bazel-bin`:

```console
bazel build --config=repo-checks //cmk/gui/...
# quick check - human reports are empty when clean:
find bazel-bin -name "*.AspectRulesLintRepoChecks.out" -size +0c -exec cat {} +
# SARIF for tooling, one run per check:
find bazel-bin -name "*.AspectRulesLintRepoChecks.report" -size +0c -exec jq -r '.runs[].results[].message.text' {} +
```

## deballast

Reports over-declared Bazel `py_*` `deps` via AST-level src-vs-dep analysis.
Applied to a `py_library`/`py_binary`/`py_test` target, it parses the target's own `srcs` for imports and flags declared deps whose direct `srcs` provide no imported module.
Only targets whose own `srcs` or whose deps' interfaces changed are re-analyzed.
It only inspects direct `srcs` of deps (not the transitive closure) and does not detect missing deps.
See the module docstring of `cmk/repo_checks/deballast.py` for the full list of heuristics and implicit-use exemptions.

Deps confirmed unused should be removed from the corresponding `BUILD` file; verify with `bazel build`, `bazel lint`, and `bazel build --config=mypy`.

### Exemptions

A dep that is loaded at runtime (plugin discovery, fixtures) rather than imported by name is exempted per edge with a tag on the consuming target; the reason stays next to it as a comment:

```starlark
tags = ["deballast-keep=//packages/cmk-notification-plugins:notification_scripts_lib"],  # run via runpy
```

A target whose deps are all runtime-loaded (e.g. sphinx autodoc builds) opts out entirely with `tags = ["no-deballast"]`; the generic `no-lint` tag is honored, too.
A `deballast-keep` tag that names no declared dep is reported as stale, so exemptions cannot outlive the dep they exempt.

## license-header

Checks that every `.py` file carries the correct copyright/license header for its location (GPL, Checkmk Enterprise, OMD, and the notification/alert-handler variants).
`cmk/repo_checks/license_header_checker.py` selects the expected header from the file path (enterprise editions, notification dirs, and specific OMD files get their own patterns) and reports mismatches.
It checks the `.py` files of `py_*` targets and of filegroups tagged `python` or `lint-with-license-header`.

## python-extension

Flags Python source files that lack a `.py` extension, so they get picked up by formatters, linters, and type checking.
`cmk/repo_checks/python_extension_checker.py` parses each declared src and reports extension-less files whose content is Python.
It covers the `srcs` of every rule but the `pytest_paths` helpers of `py_test`, which repeat the test's `srcs`; a target opts out with `tags = ["no-python-extension-checker"]`.
Unlike the other two checks, it ignores the generic `no-lint` tag.
`tests/code_quality/test_python_extensions.py` runs the same check on every tracked file except `KNOWN_VIOLATIONS`, so it also covers files in no Bazel target.

## bazel-lint-coverage

Checks that every tracked source file is in a Bazel rule that its lint aspect visits.
The aspect above, and the language linters in `bazel/tools/aspects.bzl`, only see files declared in specific rule kinds.
A file outside those rules is never linted, and no aspect can report it.
This checker therefore works from the other side: it compares `git ls-files` with `bazel query`.

| Files                                        | Must be in                                               |
| -------------------------------------------- | -------------------------------------------------------- |
| `*.sh`, and other files with a shell shebang | `srcs` of `sh_binary`, `sh_library` or `sh_test`         |
| `*.ps1`                                      | a `filegroup` tagged `lint-with-psscriptanalyzer`        |
| `*.rs`                                       | `srcs` of `rust_binary`, `rust_library`, `rust_test`, …  |
| `*.c`, `*.cc`, `*.h`                         | `srcs` or `hdrs` of `cc_binary`, `cc_library`, `cc_test` |
| `*.js`, `*.cjs`                              | any target                                               |

A file whose extension belongs to none of the other classes counts as shell when its shebang names `sh`, `bash`, `dash` or `ksh`.
The rule kinds must match exactly. The transitioned rules from `bazel/rules/private/xcomp/`, such as `_rust_binary_transitioned`, do not count, because no aspect visits them. The exception is `_cc_binary_transitioned` of the cross-compiling `cc_binary`, which the `clang_tidy` aspect visits.
A target tagged `no-lint` (or `noclippy` for Rust) does not count either.
A `filegroup` in `srcs` counts with its own `srcs`.
`bazel query` follows every `select()` branch, so the result covers all editions.
`doc/treasures/` is excluded. For C and C++ files, `agents/wnx/` (MSBuild) is excluded as well.
Files with the attribute `rules-lint-ignored=true` in a `.gitattributes` file are excluded, for example vendored files that are kept identical to upstream.
For Rust, build scripts (`build.rs`) and the `packages/*/src/version.rs` files are excluded.
Clippy never lints build scripts, whether Cargo or `cargo_build_script` runs them.
The `version.rs` files exist only for Cargo, because Bazel sets the version with a build flag.

For C and C++, the check guarantees less than for the other classes.
A source file in `cc_test` and a header in `hdrs` count as covered, but clang-tidy lints neither of them today.
The `clang_tidy` aspect in `bazel/tools/aspects.bzl` uses the default rule kinds of `aspect_rules_lint` (`cc_binary`, `cc_library`) plus `_cc_binary_transitioned`, and an empty `header_filter`.
The check still keeps these files in a `cc_*` target, so a later change of the aspect configuration (CMK-40386) covers all of them at once.

Files that were uncovered when the check was introduced are listed in `bazel_lint_coverage_known_offenders.txt`.
The list may only shrink. The check fails on an uncovered file that is not listed, and on a listed file that is covered by now or no longer exists.

### Usage

The checker runs `bazel query` itself, so start it with `bazel run`:

```console
bazel run //packages/cmk-repo-checks:bazel_lint_coverage
# all current offenders, in the format of the known-offenders file:
bazel run //packages/cmk-repo-checks:bazel_lint_coverage -- --print-offenders
```

The "Bazel sanity check" stage of the change validation runs it on every change.
Exit code 1 means new or stale offenders, exit code 2 means that a `bazel query` failed or returned no files.

To fix a new offender, add the file to a matching target, for example an `sh_library` next to the script, and check it with `bazel lint` on that target.
To fix a listed offender, do the same and remove its line from the list in the same commit.

## mypy-module-names

Checks that one mypy run over all code could tell each module by its name.
mypy names a file after its path below the nearest import root: an entry of `MYPYPATH` or of the `mypy_path` in `mypy.ini`, or the current directory.
A per-target run sees the import roots of its target and its deps, one run over all code sees all of them.
There, two files with the same module name collide, and so do a module and a package of the same name, such as `tests/utils.py` and `tests/utils/`.
The `tests/` directories of the packages all give names below a top-level `tests`, so a package's tests go into `<package>_tests/` (see `doc/documentation/dev-testing-classification.rst`).
A test folder that is an import root, by the `imports` of its target, gives bare names such as `conftest`.

One run can also give a file another name than the runs of its own targets do.
The name is shorter if another target makes a directory of the file an import root.
It is longer if the file's own targets lack the import root of its package, so that their runs stop at a directory that is not a valid package name, such as `cmk-repo-checks`, and name the file only from the packages with an `__init__.py` right above it, often by its bare file name.
In one run, an import by the other name would find the file twice, and relative imports and the sections of `mypy.ini` would see the other name.

The checker takes the files and the import roots from `bazel query`: the `.py` and `.pyi` files in `srcs` of the `py_library`, `py_binary` and `py_test` targets that are not tagged `no-mypy`, and the `imports` of all of them.
A `filegroup` in `srcs` counts with its own `srcs` and an `alias` with its `actual` target, also nested, and a `select()` with all its branches.
It names the files with the code and the version of mypy that the type checks use, in a tree of empty files that holds only these files, as a Bazel action sees only its inputs.
It names the files of each target a second time, with the `imports` of the target and of all its transitive `deps`, also behind `alias` rules, as the target's own run does.
A generated file counts at its path in the source tree, which gives it the same name, as the mypy aspect adds the output directory of each import root.
Files whose names only the analysis of their rule knows, such as the outputs of `_python_types`, stay unseen.

The collisions at the time the check was introduced are listed in `mypy_module_names_known_offenders.txt`, a module name and a path per line, a package without an `__init__.py` as its directory with a trailing slash.
A file with another name in one run is listed after `renamed`, with its name there, so that a listed collision doesn't hide a renaming of the same file, nor the other way round.
The list may only shrink.
The check fails on a pair that is not listed, so also on a new file with a listed name, on a listed pair that is gone, and on a file that mypy refuses to name.

### Usage

```console
bazel run //packages/cmk-repo-checks:mypy_module_names
# all current offenders, in the format of the known-offenders file
# (files that mypy can't name as comments, with exit code 1):
bazel run //packages/cmk-repo-checks:mypy_module_names -- --print-offenders
```

The "Bazel sanity check" stage of the change validation runs it on every change, with the exit codes of bazel-lint-coverage.

## Development

```console
# Run the tests
bazel test //packages/cmk-repo-checks/...

# Format, lint, type-check
bazel run //:format packages/cmk-repo-checks
bazel lint //packages/cmk-repo-checks/...
bazel build --config=mypy //packages/cmk-repo-checks/...
```

[BAZEL.md](../../BAZEL.md) describes the general Bazel workflows.
