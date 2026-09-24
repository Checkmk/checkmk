# cmk-infect

Hardlinks the Python files you changed in your `check_mk` checkout into an installed OMD version.
Deployment takes zero seconds and stays in sync, because the site now reads your working copy.

Pro: instant. Con: Python only, no code generation, breaks in many ways.

## What you need

- A `check_mk` checkout with `origin/master`, `origin/2.5.0`, `origin/2.4.0`, `origin/2.3.0` and
  `origin/2.2.0`.
- An installed version under `/omd/versions/...` whose `share/doc/COMMIT` is in your local
  history. If not:

      git fetch origin $(cat <target_dir>/share/doc/COMMIT)

  Rebasing onto that commit keeps the deployed diff small.
- sudo, if the ACLs on the target aren't set yet.
- A site name. Always, even without `--mkp`.

## Usage

    cmk-infect [options] <target_dir> [site]

- `target_dir` - the version root, e.g. `/omd/versions/default`.
- `site` - falls back to `$SITE`, then a `.site` file in the current directory.

"Changed" means: unstaged, staged, and everything committed since the commit in
`<target_dir>/share/doc/COMMIT`.

Options (the tool has no help texts):

- `--mkp` - deploy into `/omd/sites/<site>/local/...` instead of the version. For each changed
  file it also takes the whole package (every tracked file below the nearest `__init__.py` dir).
- `--copy` - copy instead of hardlink.
- `--info` - print what would be deployed. Still touches ACLs, see Gotchas.
- `--test` - check that every deployable tracked file maps to an existing target path. Stops at
  the first failure.
- `--include PATH [...]` - only these files. `--mkp` package companions bypass this.
- `--exclude REGEX` - skip matching paths. `re.match`, so anchored at the start.

## What gets skipped

- Anything not `.py`, unless the path contains `libexec`.
- Top-level files, `tests/`, and a built-in list of non-deployable directories and packages
  (`bazel`, `omd`, `scripts`, edition packages, `non-free/packages/cmc`, ...). See
  `EXCLUDE_TOPLEVEL`, `EXCLUDE_NAMES`, `EXCLUDE_MATCHES` in `cwz/cmk_infect.py`.

## Files it writes

- Version mode: the original is renamed to `<name>.uninfected.py`, the hardlink takes its place.
- `--mkp` mode: no backups.
- ACLs: `sudo setfacl -R -m u:$USER:rwX` (plus `-d`) on the deploy root, same again for the
  directory owner. Runs without asking.

## Gotchas

- `--info` runs the ACL fix (`sudo setfacl`) before it prints anything.
- Path mappings exist for `master`, `2.5.0` and `2.4.0` only. If the closest branch is 2.3.0 or
  2.2.0 you get a `KeyError`.
- Deleted files: `RuntimeError("d not supported")` if the target still exists. Renames fail an
  assertion.
- `cmk/base/legacy_checks/*.py` lose the `.py` suffix on the target, as the site expects.
- The `.site` file is only looked up in the current directory, not upwards.
- Interferes with `cmk-dev-deploy`, `f12` and friends. Pick one.
- Not implemented: version consistency check, watching for changes, an "uninfect".
