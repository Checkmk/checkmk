# Vendored rules_mypy

This is [rules_mypy](https://github.com/bazel-contrib/rules_mypy) v0.41.0, taken
from the release archive
<https://github.com/theoremlp/rules_mypy/releases/download/v0.41.0/rules_mypy-0.41.0.tar.gz>
(its former home, as the Bazel Central Registry has it; sha256
`5212d414f744f798a6c2bd73d499ef6c89a5d3cb7caf1c90970fe32a5bb61f66`) and
licensed under the Apache License 2.0, see [LICENSE](LICENSE). Upstream has
had no release since 2026-03-31, while we needed seven patches on top of it, so
we keep our own copy. [readme.md](readme.md) is upstream's documentation: read
`@rules_mypy//mypy` there as `//bazel/tools/rules_mypy/mypy`.

The layout and file names are upstream's. Keep it that way, and list every
change here.

## Left out

`MODULE.bazel`, `WORKSPACE.bazel`, the top-level `BUILD.bazel`, `.bazelrc`,
`.bazelversion`, `.bazelignore`, `.bcr/`, `.github/`, `.vscode/`,
`.gitattributes`, `.gitignore` and `mypy/private/requirements.{in,txt}` with the
`pip_compile` and `create_venv` targets. They set up rules_mypy as a repository
and module of its own.

## Porting

- Labels `//mypy/…` and `@rules_mypy//mypy/…` are
  `//bazel/tools/rules_mypy/mypy/…`. The BUILD file that
  `mypy/private/types.bzl` generates loads
  `@@//bazel/tools/rules_mypy/mypy:py_type_library.bzl`.
- mypy comes from `@mypy_requirements` (`bazel/tools/mypy-requirements.txt`) and
  click from `@cmk_requirements`, not from upstream's `@rules_mypy_pip`. No
  `requirements.in` lists click, it comes with flask and others. Should it ever
  drop out of the lock, add it to `tests/dev-requirements.in`.
  `@mypy_requirements` leaves typing-extensions out, so the `mypy_cli` macro
  adds it from `@cmk_requirements`.
- The `mypy_cli` macro and `:py_type_library` in `mypy/private/BUILD.bazel` use
  our default Python version, the only one our pip hubs have, instead of 3.12.
- Each changed file starts with a comment pointing here.

## Fixes and additions

In `mypy/private/mypy.bzl`:

- Stub directories go into `MYPYPATH` only for import roots that hold stubs,
  after the source directories and before the generated ones, each before its
  ancestors (upstream PR #146).
- `_types_keys` and `_types_values` use `cfg = "exec"`. Otherwise, analysing
  targets for other platforms (e.g. musl-aarch64) fails on pip aliases.
- `MYPYPATH` always contains `bin_dir`, not only when a dependency brings
  generated files, so that generated modules are found (e.g. `cmc_proto`).
- `MYPYPATH` has only the import roots of the main repository below its root,
  and those of an external dependency below its generated directory. Upstream
  cut the repository name off every import root, so the roots of other
  repositories, e.g. `site-packages`, became paths of the main repository that
  don't exist, and every generated directory got all of them.
- `mypy_cli` takes `pyc_collection`, to ship mypy's bytecode.

In `mypy/private/mypy_runner.py`:

- mypy runs with `--show-column-numbers`, which
  `buildscripts/scripts/collect_type_errors.py` uses.
- Upstream caches are merged with hardlinks instead of copies (like upstream PR
  #137).
- mypy runs with `--no-sqlite-cache` when it keeps a cache directory (upstream
  PR #145).
- The docstring of `_hardlink_tree` notes why it copies locally.

Both cache fixes only matter with `cache = True`, which
`bazel/tools/aspects.bzl` currently turns off. So
`bazel/tools/tests/test_mypy_runner.py` checks them, and the column numbers: it
runs the aspect's runner on small modules, some with an upstream cache.

In `mypy/private/types.bzl`:

- Requirements with extras, e.g. `boto3-stubs[logs]`, count as stubs, too, so
  that `boto3` maps to `boto3-stubs`.

## Limits of the cache merge

Measured on the closure of `//cmk/base:all` with `cache = True`:

- `bazel/rc/performance.rc` puts the sandboxes on `/dev/shm`, while the
  upstream caches stay in `bazel-out` on disk. `os.link` fails across
  filesystems, so locally the runner copies every file. That costs disk space
  rather than time. Only CI resets `--sandbox_base`, in `bazel/rc/ci.rc`, and
  links. On tmpfs, mypy also drops the cache entries of namespace packages such
  as `cmk.ccc`: it records a directory's size, which there depends on the
  number of entries.
- mypy records each module's absolute path, sandbox directory included, in the
  module's meta file (`.meta.ff`), and rewrites that file when the path
  differs. So every action rewrites the meta files of all modules it loads from
  the merged caches. That's cheap, but no meta file stays shared.
- The path is also part of the module's data (`.data.ff`), which mypy's
  interface hash covers. Copies of one module written by different actions
  therefore have different hashes, and the merge keeps only the first copy. The
  modules that came with another copy then depend on a "changed" `builtins` or
  `typing`, and mypy checks them again: about 4,000 modules in 54 of the 62
  actions with upstream caches.
- mypy's `--bazel` option makes the paths relative and skips the comparison.
  In that mode, though, mypy writes its cache files relative to the working
  directory, unless `--cache-map` names them for every module.

Even so, the cache halved the mypy action time of that closure with CI's
sandbox setting. Over the whole repository, though, a full run took 1,826 s
instead of 1,088 s (8 jobs). The large GUI targets stage and merge the caches of
their whole closure and take three to six times as long, and the cache makes
each mypy action wait for those of its dependencies. Runs after an edit lost,
too, even when it left the module's interface alone: 1,404 s instead of 728 s
and 54% more CPU time after one in `cmk.ccc.version`, 1,139 s instead of 513 s
and 88% more after one in `cmk.gui.watolib.hosts_and_folders`.

## Bazel versions

Keep upstream's compatibility code, e.g. `PyInfo` via `bazel_features` (native
in Bazel 8, gone in Bazel 9). Upstream's CI only covers Bazel 7 and 8, so
switching to Bazel 9 needs a check of this copy, too.

## Module extension

The `types` extension (`mypy/types.bzl`) is part of the main repository now, so
any change to it or to the files it loads, even to a comment, changes its digest
in `MODULE.bazel.lock`. Update the lockfile in the same commit with
`bazel mod deps --lockfile_mode=update`.

## Checks

Our usual linters, formatters and mypy cover this directory, so the code follows
them: import order, `X | None`, `Iterator[str]`, `contextlib.suppress`, sorted
attribute dictionaries and a few renamed variables. Only the license header
checks, `license_header_checker.py` and `.pre-commit-scripts/check-licence`,
skip the two Python files, which stay under the Apache License. The pre-commit
hook `trailing-whitespace` skips `readme.md`, to keep upstream's Markdown line
break.

## Switching back to upstream

Add `bazel_dep(name = "rules_mypy", …)`, load from `@rules_mypy//mypy` in
`bazel/module/py.MODULE.bazel`, `bazel/tools/aspects.bzl` and
`bazel/tools/BUILD`, and delete this directory and its entries in
`license_header_checker.py`, `.pre-commit-scripts/check-licence` and
`.pre-commit-config.yaml`. Drop the `bazel_features` dependency from
`MODULE.bazel` if nothing else uses it, and update `MODULE.bazel.lock`. Put
`tags = ["no-mypy"]` back on `//bazel/tools:mypy_cli_original`: upstream's
`mypy_runner.py` doesn't pass our mypy settings. Keep its `mypy_requirement` and
`python_version`, since upstream defaults to Python 3.12 and its own pip hub,
and point the comment on `types` in `bazel/tools/aspects.bzl` back at upstream.
Move the notes in "Limits of the cache merge" into the comment on `cache`
there.
Fixes that upstream hasn't merged go into patches for a
`single_version_override`: diff this directory against the release archive and
leave out the porting changes and those for our tooling. The test in
`bazel/tools/tests` keeps checking those in `mypy_runner.py`.
