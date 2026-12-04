# cmk-check-plugins

Runs the agent-based plugins of a Checkmk checkout against stored SNMP walks
and agent outputs: parse, discover, check, inventorize. Dumps everything to
`results.json`, so two checkouts (or two commits) can be diffed.

## What you need

The Python environment of a `check_mk` checkout: 2.4.0, 2.5.0 or master.
The tool imports `cmk.base`, `cmk.checkengine` and friends at start. Outside
of a checkout even `--help` dies with `No module named 'cmk'`.

## Usage

    cmk-check-plugins --snmp-walks ~/zeug_cmk/walks \
                      --agent-outputs ~/zeug_cmk/agent_output [options]

| Option                      | Meaning                                                |
| --------------------------- | ------------------------------------------------------ |
| `--snmp-walks PATH ...`     | walk files or directories (one level)                  |
| `--agent-outputs PATH ...`  | agent output files or directories (one level)          |
| `--filter-sections a,b`     | only section plugins whose name contains `a` or `b`    |
| `--ignore-walks a,b`        | skip files with these names (walks and agent outputs)  |
| `-a`, `--show-all`          | also list files a section plugin did not apply to      |
| `--suppress-duration`       | no timings in the output                               |
| `--raise-error [a,b]`       | abort on errors of these types, on all without a value |
| `--ignore-error a,b`        | do not report errors of these types                    |
| `--error-file [PATH]`       | write the paths of failed files (`errors.txt`)         |
| `--profile [PATH]`          | write a cProfile dump (`profile_stats.prof`)           |
| `--log-level`, `--log-file` | logging                                                |

Error types are exception class names, case-insensitive (`valueerror`).
Files named `LIESMICH` and a built-in list of broken walks are skipped.

## What it does

- A section plugin applies to an agent output containing its section, or
  to a walk its SNMP detection matches.
- Agent outputs are read like Checkmk does: options in any order, `sep(N)`,
  `nostrip`, piggybacked hosts skipped, repeated sections concatenated,
  UTF-8 with latin-1 as fallback.
- For every parsed section: every check plugin and inventory plugin
  subscribing to it runs (also plugins with several sections), with default
  parameters.
- Each check runs twice with its own value store, the clock 60 s apart, so
  counters stored in the value store yield a rate.
- `time.time()` is fixed (`MOCKED_TIME`), so two runs compare.
- An exception for one (plugin, file) pair is reported, counted, stored in
  `results.json` and the run goes on (unless `--raise-error`).
- Exit code 1 if any error was reported.

## Output

- `results.json` in the current directory, keyed `<section>:<file>`:
  `section`, per check plugin `discovery` and `results` per item,
  `inventory`, for walks the `string_table`, or `error`.

## Gotchas

- Checks computing rates from timestamps inside the agent data (e.g.
  `kernel_util`) still answer `IgnoreResults`: there is only one sample.
- Superseding sections are not resolved; every section plugin runs.
- No rule configuration: only default discovery and check parameters.
