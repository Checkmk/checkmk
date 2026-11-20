# Windows agent Python module (`python-3.cab`)

The Windows agent ships a self-contained CPython runtime + a pinned set
of Python packages, bundled as `python-3.cab`. The MSI installer drops it
under `C:\ProgramData\checkmk\agent\modules\python-3`, and the agent runs
`postinstall.cmd` to verify the directories on the target host.

## Build

The cab is built on Linux, driven by Bazel:

```bash
bazel build //agents/modules/windows:python_3_cab
ls   bazel-bin/agents/modules/windows/python_3_cab.cab
```

The CI entry point is `buildscripts/scripts/winagt-build-modules-linux.groovy`,
which runs on a Linux build node and pushes the resulting cab to
`agents/modules/windows/artefacts/python-3.cab`.

Build prerequisites on the Linux node: only `bazel` itself. Everything else
is hermetic via bazel modules:

- the CPython of `PYTHON_VERSION_WINDOWS` from
  [python-build-standalone](https://github.com/astral-sh/python-build-standalone),
  its `x86_64-pc-windows-msvc-install_only` archive (`@python_windows_standalone`).
  Astral builds it with MSVC and PGO, like python.org, and keeps publishing
  releases for CPython versions in their source-only security phase, for which
  python.org ships no Windows binaries.
- `cabarchive` (Python, vendored via `@cabarchive`) — writes the final
  `python-3.cab` (MSZIP-compressed, fixed timestamps; bit-identical
  given the same inputs).
- the pinned `pip` wheel from the `@windows_python_wheels` hub, run
  under the hermetic CPython of the CAB's `major.minor` line
  (`pip_offline.py`, pinned by a transition in `python_cab.bzl`) —
  installs the Windows wheels offline (`--no-index --find-links`,
  `--platform win_amd64 --only-binary=:all:`). Nothing Windows runs
  during the build, and the build action needs no network.

## Pinning

- CPython version: `PYTHON_VERSION_WINDOWS` in `package_versions.bzl`, the
  single source of truth for the CAB's CPython version: `defines.make`
  `sed`-reads it out of there at make time, `python_cab.bzl` `load()`s it,
  and the archive URLs below derive from it. Only
  `MODULE.bazel` files duplicate the version — they cannot `load()` it; see
  the bump procedure below.
- The python-build-standalone archive: declared by the
  `//bazel/extensions:python_cab_repositories.bzl` module extension (wired up by
  `bazel/module/python_cab.MODULE.bazel`), which builds the download URLs from
  `PYTHON_VERSION_WINDOWS` and the release `_PBS_RELEASE`: a `.bzl` file can
  `load()` the version, whereas `MODULE.bazel` cannot, so it is not spelled out
  twice. `_PBS_RELEASE` and the archive's `_PBS_SHA256` are maintained by hand.
  Bazel unpacks the archive at fetch time, and its BUILD file
  (`python_windows_standalone.BUILD.bazel`) leaves out what neither cab ships:
  `.pdb` files, the `_test*.pyd` modules, Tcl/Tk and the stdlib packages that
  need it, `include`, `libs`, the stdlib's test suite and the archive's own
  pip. `cab_members.py` is the cab tests' check that all of it stays out.
- Python packages: edit `windows-requirements.in`, then regenerate the
  sha256-pinned `windows-requirements.txt` with
  `bazel run //agents/modules/windows:windows_requirements` (same uv flow
  as the repo's other requirements files, but resolved under the hermetic
  interpreter of `PYTHON_VERSION_WINDOWS`'s `major.minor` line — rules_uv's
  `py3_runtime` — so the lock tracks the CAB's Python, independent of the
  site toolchain). The `@windows_python_wheels` pip.parse hub
  (`bazel/module/python_cab.MODULE.bazel`) downloads the pinned wheels; stale pins
  fail `:windows_requirements_test` in CI
  (`make check_python_requirements`). The same holds for the test Python's
  `windows-test-cab-requirements.txt` (`:windows_test_cab_requirements`, checked
  by `:windows_test_cab_requirements_test`); `//:lock_python_requirements`
  refreshes both.

  PyYAML is the exception: PyPI has no `cp315` `win_amd64` wheel of it, so it
  is in neither `.in` file. `:pyyaml_wheel` builds a pure-Python wheel from its
  sdist (`@pyyaml_sdist`) instead, which both cabs install along with the hub's
  closure. Its version is spelled out in `BUILD.bazel` and in
  `//bazel/extensions:python_cab_repositories.bzl`.

  Keep `windows-requirements.in` unpinned — the resolved
  `windows-requirements.txt` is the pin. Version bounds go into
  `windows-constraints.txt`, which the resolution consumes via
  `:windows-requirements-in`. That file is deliberately separate from
  `//:constraints.txt`: the CAB resolves for `win_amd64` with
  `--only-binary=:all:`, so a bound that is satisfiable for the site can be
  unsatisfiable here, and a shared file would let a server-side hold break
  the agent build (and vice versa). Every entry needs a `CMK-<id>` ticket for
  its removal, enforced by
  `//tests/code_quality/requirements:requirements_files`.

  `windows-requirements.txt` is also a `manifest_srcs` entry of
  `//omd/dependency_management:list_of_dependencies`. The SBOM aspect already
  finds the CAB's packages in the build graph, through the `package_metadata`
  of the hub's generated whl repositories, but it carries no artifact hashes
  for them -- the manifest entry is what fills in their SHA256 hashes and a
  `path` property naming this file. Without it, the packages whose only source
  is the CAB (`chardet`, `colorama`, `pip`, `pysocks`, `pywin32`, `urllib3`)
  reach the bill of materials with an empty `hashes` list.

  Because the aspect sees them from the hub alone, a package is in the bill of
  materials from the moment the hub exists, so adding one also needs a license
  in `automatically_researched_licenses.json` (via
  `bazel run //omd/dependency_management:research_licenses`) or
  `manually_researched_licenses.json`, else
  `//omd/dependency_management:test_licenses` fails.

### Native libraries and the CAB's own BOM

`python_cab_libraries.bzl` declares the libraries python-build-standalone
builds CPython with (OpenSSL, libffi, expat, xz, zstd, zlib-ng, bzip2,
mpdecimal, HACL\*) with their version, license and CPE. The declaration is the
source of truth, not an upstream document: python-build-standalone ships no
inventory, and CPython's own SPDX document describes the upstream source
release rather than this CAB -- it names packages the build strips (sqlite,
Tcl/Tk), says `NOASSERTION` for every license, and lags behind the versions
actually compiled in.

`python_windows_standalone.BUILD.bazel` turns each entry into a
`dependency_info` and hangs them, with the interpreter's own, on the
interpreter filegroup; `pyyaml.BUILD.bazel` does the same for the PyYAML built
here. The SBOM aspect finds them from any target containing the CAB, so they
reach both the site's bill of materials and `:python_cab_bill_of_materials`,
the BOM of the CAB alone, without a `manifest_srcs` entry.

`:cab_contents_test` keeps the declaration honest. It fails when a declared
library's files are not in the CAB, when the CAB ships a DLL nothing declares,
when a version differs from the pinned `downloads.json` of `_PBS_RELEASE`, and
when it differs from the version compiled into the binary (OpenSSL, expat).

What the CAB's packages bring along is read from the built CAB instead, as it
changes with every bump of pip or a wheel: `:python_cab_embedded` lists the
packages pip vendors (`pip/_vendor/vendor.txt`) and the components of the
wheels' PEP 770 SBOMs, e.g. the Rust crates of cryptography and the OpenSSL it
links into `_rust.pyd`. Both BOMs take the list over. `:cab_contents_test`
fails when a wheel links an OpenSSL its SBOM does not name.

`:python_cab_bill_of_materials` is published next to the site's BOM as
`check-mk-windows-agent-python-<version>-bill-of-materials.json`, where the
security team's collector picks it up for Dependency-Track.

## Bumping the Python version

`PYTHON_VERSION_WINDOWS` tracks the CAB's Python independently of the site
toolchain (`PYTHON_VERSION`); everything a `BUILD`/`.bzl` file can `load()`
derives from it. `MODULE.bazel` files cannot `load()`, so a few literals
live there and are cross-checked against `PYTHON_VERSION_WINDOWS` by
`//tests/code_quality/requirements:requirements_files` — that test's failure
message is the authoritative checklist if this section and reality ever
disagree.

For a **patch bump** (same `major.minor`, e.g. 3.13.14 → 3.13.15):

- bump `PYTHON_VERSION_WINDOWS` in `package_versions.bzl`; the archive
  URLs follow automatically,
- in `bazel/extensions/python_cab_repositories.bzl`, set `_PBS_RELEASE` to a
  python-build-standalone release that has the version, and `_PBS_SHA256` to
  the sha256 of its `cpython-<version>+<release>-x86_64-pc-windows-msvc-install_only.tar.gz`
  (from the release's `SHA256SUMS`),
- regenerate the wheel closure:

  ```bash
  bazel run //agents/modules/windows:windows_requirements
  bazel run //agents/modules/windows:windows_test_cab_requirements
  ```

- update `python_cab_libraries.bzl` where the release changes a library
  version; `:cab_contents_test` names every entry that disagrees with the
  release's `downloads.json` or with the built CAB,
- regenerate `MODULE.bazel.lock` with `bazel mod deps --lockfile_mode=update`;
  the extension's URLs and hashes are recorded there, so until it is refreshed
  every build fails with "MODULE.bazel.lock is no longer up-to-date",
- upload the archive to the upstream mirror under its upstream name. The
  fallback URL is built from the same version and release, but nothing
  populates the mirror automatically, so until it is uploaded the fallback
  404s and only GitHub serves it,
- optionally bump its `x86_64-pc-windows-msvc`
  `single_version_platform_override` (version + url + sha256) in
  `bazel/module/py.MODULE.bazel`, not the one for the site's Python, which
  follows `PYTHON_VERSION`. That is the build-time toolchain, which may
  pin the same archive, and a patch-level drift between it and the shipped
  interpreter is harmless.

For a **minor bump** (e.g. 3.13.x → 3.14.x), additionally:

- update `pip.parse(python_version = ...)` for the `windows_python_wheels`
  and `windows_test_python_wheels` hubs in `bazel/module/python_cab.MODULE.bazel`,
- in `bazel/module/py.MODULE.bazel`: update its `x86_64-pc-windows-msvc`
  `single_version_platform_override` to the new minor (and add an
  `x86_64-unknown-linux-gnu` one for it, so the resolver runtime is pinned
  too), and update the `use_repo(python, "python_<X_Y>_x86_64-unknown-linux-gnu")`
  repo name,
- while the minor differs from the site toolchain's, also register it:
  `python.toolchain(python_version = "3.YY")` — and drop that registration
  again once the two re-converge; rules_python rejects a duplicate
  registration of the same version from one module. A minor unknown to the
  pinned rules_python release needs a rules_python bump first.

A stale literal fails at analysis time anyway (the hub's aliases and the
toolchain resolution hard-fail on a version mismatch), but the code-quality
test is the curated diagnostic that names every spot.

## Layout produced

```
python-3.cab
|-- postinstall.cmd          # verbatim from agents/modules/windows/postinstall.cmd
|-- LICENSE.txt              # CPython's license (PSF), kept as it asks
|-- python.exe               # base interpreter
|-- python3XX.dll            # XX = PYTHON_VERSION_WINDOWS's minor
|-- python3t.dll             # 3.15: for abi3t extension modules
|-- DLLs/
|-- Lib/                     # stdlib; strip list mirrors clean_environment.cmd history
|-- Lib/site-packages/       # only README.txt: the venv does not see it
+-- .venv/
    |-- pyvenv.cfg           # 3-liner; home points at C:\ProgramData\checkmk\agent\modules\python-3
    |-- Scripts/             # interpreter + runtime DLL copies, stdlib .pyd mirror,
    |                        # venv launchers, console-script .exe wrappers (pip,
    |                        # chardetect, ...), activation scripts
    +-- Lib/site-packages/   # pinned packages + pip, installed cross-platform from Linux
```

## Fidelity vs the historic Windows-built CAB

The Linux build reproduces the historic CAB's layout file-for-file, with
these deliberate differences:

- **python-build-standalone binaries.** All PE files come from the
  python-build-standalone archive: MSVC- and PGO-built, like python.org's,
  where the old flow compiled CPython from source without PGO. Like the old
  flow's, and unlike python.org's, they are not Authenticode-signed.
- **No UCRT.** The cab ships no `ucrtbase.dll` / `api-ms-win-crt-*.dll`:
  the interpreter uses the Windows Universal C Runtime, part of the OS on every
  Windows version the agent supports.
- **OpenSSL as `libcrypto-3-x64.dll` / `libssl-3-x64.dll`**, the names
  python-build-standalone builds them under.
- **Working wrapper/activation scripts.** The old build baked the _build
  machine's_ path (`D:\w\workspace\...`) into the `.exe` wrappers' shebangs
  and the activate scripts; we bake the production install path.
- **One extra wrapper.** `.venv/Scripts/cffi-gen-src.exe` — cffi grew the
  console entry point after the historic lock; a native Windows pip
  install of the current closure would ship it.
- **MSZIP instead of LZX:18** (~20% larger cab; no Linux tool writes LZX,
  `expand.exe` reads both) and fixed member timestamps (reproducible
  output).
- **Dropped dead weight**: the pipenv/virtualenv toolchain that leaked
  into the base `Lib/site-packages`, virtualenv bookkeeping files, and
  `.venv/Scripts` members with no function
  (`py.exe`/`pyw.exe`/`pyshellext.dll`, `_tkinter.pyd`, `xxlimited*.pyd`,
  `zlib1.dll`).
- **No pip in the base interpreter.** The historic CAB had pip in both the
  base `Lib/site-packages` and the venv. Only the venv's is of use (the venv
  does not see the base site-packages), so the base one is gone, and with it
  a second copy of pip's vendored certifi, urllib3, requests, ...

## Why not Wine

Earlier proofs of concept used `wine msiexec /a` for MSI extraction and a
Wine-side `pip` for package installation. Neither is needed:

- python-build-standalone ships the interpreter as a plain tarball.
- Wheels are zip archives, so installing one is unpacking it plus writing
  metadata — no Windows interpreter needed. `uv` resolves the closure for
  `x86_64-pc-windows-msvc` with `--only-binary=:all:`, so every pin is a
  `win_amd64` or pure-Python wheel and never an sdist that would want a
  compiler; `pip_offline.py` then installs those wheels on Linux with
  `--no-index --find-links`.

The post-install scripts that `pywin32` and friends ship are _not_ run by
this build, and the historical Windows-side build did not run them
either — the agent invokes them on the target host after CAB extraction.

## The test Python (`python_test_cab`)

`:python_test_cab` is the harness Python of the Windows agent's pytest suites
(`agents/wnx/tests/regression` and `integration`) in their QEMU tiers. It is
built from the same archive, so it is always `PYTHON_VERSION_WINDOWS`, but it is not
the product: no `.venv`, the stdlib kept (pytest needs `unittest`, which
`python-3.cab` strips) less its test suite and Tk, which no cab ships, and the closure of `windows-test-cab-requirements.in` in the
base interpreter's `site-packages`. That lock is resolved with `//:requirements.txt`
as constraints, so shared packages stay at the repo's versions;
`//:lock_python_requirements` refreshes it with the others, and
`:windows_test_cab_requirements_test` fails when the repo lock moved one of
them. The tiers unpack it with `expand.exe` into the test's own directory and
call its `python.exe` by path. It is never shipped.
