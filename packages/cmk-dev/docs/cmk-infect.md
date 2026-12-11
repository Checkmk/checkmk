# cmk-infect

Hardlinks the files you changed in your `check_mk` checkout into an installed OMD version (or,
with `--mkp`, into a site's `local/`). Deployment takes zero seconds and stays in sync, because
the site now reads your working copy.

Pro: instant. Con: no code generation, no frontend, rough edges.

Works with Checkmk 2.4.0, 2.5.0 and 3.0.0 (master) checkouts: where a file goes is worked out
from the checkout's layout and the installed version, not from a list per branch.

## What you need

- To run it inside a `check_mk` checkout. Its branch comes from `defines.make`
  (`BRANCH_VERSION`).
- An installed version of **the same branch** under `/omd/versions/...`. A 2.5.0 checkout and a
  3.0.0 version are refused.
- The version's commit (`share/doc/COMMIT`) in your local history: your changes are
  measured against it. If not:

      git fetch origin $(cat <target_dir>/share/doc/COMMIT)

- sudo, if the ACLs on the target aren't set yet.
- A site name, but only with `--mkp`.

## Usage

    cmk-infect [options] <target_dir> [site]

- `target_dir` - the version root, e.g. `/omd/versions/default`.
- `site` (`--mkp` only) - a name or a path; falls back to `$SITE`, then a `.site` file in the
  current directory.

"Changed" means what your checkout adds to the installed version's commit: your local
commits on top of it, staged, unstaged and untracked (not ignored) files - measured from the
merge base of HEAD and that commit, so neither a stale nor a newer `origin/<branch>` counts.
Renames count as a deletion plus an addition. When the installed version has commits your
checkout does not, a yellow line says how many: files you did not touch stay as installed.

Options (the tool has no help texts):

- `--mkp` - deploy into `/omd/sites/<site>/local/...` instead of the version. For each changed
  file it also takes the whole package (every tracked file below the nearest `__init__.py`
  directory).
- `--copy` - copy instead of hardlink.
- `--info` - print what would be deployed, write nothing. Without read access it warns instead
  of fixing the ACLs.
- `--test` - check that every deployable tracked file maps to an existing file in the target.
  Lists all misses and the packages the target does not ship; exits 1 on a miss.
- `--check-paths` - deploy nothing; print a table of every tracked and untracked file (outside
  the excluded top-level directories): the checkout path, the path in the version, the path in
  the site's `local/`. Where a file doesn't go, the column says why (italic grey on a
  terminal). Columns are a third of the terminal wide; long paths are cut in the middle
  (`lib/.../agent_based/foo.py`). Needs a site for the third column.
- `--include PATH [...]` - only these files, relative to the checkout's toplevel. `--mkp`
  package companions bypass this.
- `--exclude REGEX` - skip matching paths. `re.match`, so anchored at the start.

## Where files go

- A `cmk/` module of a package (`packages/<x>/` or `non-free/packages/<x>/` with a `cmk/`
  directory) goes to the version's `lib/python3.*/site-packages`.
- The checkout's own `cmk/` goes to `lib/python3/cmk` where the version has it (2.4, 2.5),
  otherwise to site-packages (3.0).
- A few special cases: `cmk/base/legacy_checks/*.py` to `share/check_mk/checks/` without the
  `.py` (2.4, 2.5); notification scripts (`notifications/`, or
  `packages/cmk-notification-plugins/notifications/*.py` without the `.py`) to
  `share/check_mk/notifications/`; `agents/plugins/` and the agent updater to
  `share/check_mk/agents/plugins/`. See `SPECIAL_PATHS` in `incubator/cmk_infect.py`.
- `--mkp`: the same path below the site's `local/`, with site-packages as `lib/python3`.
  Python goes anywhere below `local/lib/python3`: the site puts it first on `sys.path` and
  `cmk` is a namespace package, so a package copied there whole (which `--mkp` does) hides
  the installed one - e.g. `cmk/bi`. Other files only where the directory already exists in
  `local/` or is one of the parts the mkp tool knows (checks, notifications, agents, web,
  ...; `MKP_PARTS`).

## What gets skipped

- Anything not `.py`, unless the path contains `libexec` or is one of the special cases.
- Files whose target directory the installed version doesn't have ("not in target"): packages
  your edition doesn't ship, dev tools, a brand-new plugin family (use `--mkp` for that).
- Top-level directories like `bazel`, `omd`, `scripts`, `tests`, and a short list of names and
  paths installed elsewhere (`EXCLUDE_TOPLEVEL`, `EXCLUDE_NAMES`, `EXCLUDE_MATCHES`).
- Files with no mapping at all (top-level files, non-module files in packages).

## Files it writes

- Version mode: the original is renamed to `<name>.uninfected.py`, the hardlink takes its place.
- `--mkp` mode: no backups.
- ACLs: `sudo setfacl -R -m u:$USER:rwX` (plus `-d`) on the deploy root, same again for the
  directory owner. Runs without asking (not with `--info`).

## Gotchas

- Deleted files: `RuntimeError("d not supported")` if the target still exists.
- A file you stop changing stays infected: there is no "uninfect" yet. Restore from
  `<name>.uninfected.py`.
- The `.site` file is only looked up in the current directory, not upwards.
- Interferes with `cmk-dev-deploy`, `f12` and friends. Pick one.
- Not implemented: watching for changes, an "uninfect".
