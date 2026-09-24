# cmk-check-plugins

**Proof of concept.** Runs Checkmk check plugins against recorded SNMP walks and agent outputs
and dumps what the sections parse, discover and check. Half the flags don't do what they say.

## What you need

The Python environment of a `check_mk` checkout. The tool imports `cmk.base`, `cmk.checkengine`
and friends at import time. Outside of that even `--help` dies with `No module named 'cmk'`.

## Usage

    cmk-check-plugins --snmp-walks WALK [...] --agent-outputs OUT [...] [options]

- `--snmp-walks PATH [...]` - walk files.
- `--agent-outputs PATH [...]` - agent output files.
- `--filter-sections a,b` - substring match on SNMP section, agent section and inventory plugin
  names. Case-insensitive. Does not filter check plugins.
- `--ignore-walks name,name` - skip files with these names (walks and agent outputs alike).
- `-a` / `--show-all` - also list the walks a SNMP section did not detect.
- `--raise-error [type,...]`, `--ignore-error type,...`, `--error-file [PATH]` - error handling,
  mostly dead, see Gotchas. `--error-file` without a value means `errors.txt`.
- `--suppress-duration` - no-op.

Files are re-encoded to UTF-8 (utf-8, latin-1, cp437) into a temp dir first. Paths containing
`LIESMICH` are skipped. A built-in list of 14 broken walks is always skipped.

## Output

Into the current directory:

- `results.json` - per walk: string table, parsed section, discovery, check results. Per agent
  output: check results only.
- `profile_stats.prof` - cProfile dump. `uvx snakeviz profile_stats.prof` to look at it.
- `errors.txt` (or `--error-file PATH`) - walk paths that failed, only if the flag is given.

Timings per plugin are always printed.

## Gotchas

- In the SNMP loop every exception except `UnicodeDecodeError` is re-raised at once. The
  `--raise-error`/`--ignore-error`/`--error-file` logic never sees them.
- In the agent-output loop all exceptions are caught and printed. The flags are not consulted.
- Discovery results for agent outputs are not stored. Agent sections without a check plugin are
  skipped.
- Inventory plugins run for detected SNMP sections and print `XX inv ...`. Debug output.
- `time.time` is patched to a fixed value and all plugins share one value store. Rate
  computations retry up to 10 times on `GetRateError`.
- Exits 1 if loading the plugins reports errors.
- Not implemented: directories as input, performance measurements.
