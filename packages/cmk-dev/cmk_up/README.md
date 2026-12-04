# cmk-up

cmk-up reads a YAML **playbook** and builds what it describes on local OMD
sites: it installs Checkmk versions (through cmk-dev-install), creates sites
(through cmk-dev-site) and fills them with hosts, faked or real services, users,
rules, BI configuration and global settings. When the run is over it takes
everything it created back again, unless told to keep it.

A playbook is the thing you attach to a ticket: a colleague runs it and gets the
same setup, down to the service summaries.

## Install

    pipx install cmk-up          # or: uv tool install cmk-up
    uvx cmk-up --help            # run it without installing

`--demo` drives a browser through Playwright: `pipx install 'cmk-up[demo]'`.

From a Checkmk checkout: `uv tool install [--editable] packages/cmk-dev/cmk_up`
(`--editable` runs the checkout's code), or `.venv/bin/cmk-up` after
`bazel run //:create_venv`.

## Use

    cmk-up --help                # lists the shipped example playbooks
    cmk-up 01-minimal --dry-run  # an example by name: the plan only
    cmk-up my-setup.yaml --keep  # build it and leave it standing

A playbook can carry `#!/usr/bin/env -S uvx cmk-up` as its first line and be
run directly.

## Documentation

See
[cmk-up.md](https://github.com/Checkmk/checkmk/blob/master/packages/cmk-dev/docs/cmk-up.md).
cmk-up is developed in the Checkmk repository under `packages/cmk-dev/cmk_up`;
it is a developer tool and not part of Checkmk itself.
