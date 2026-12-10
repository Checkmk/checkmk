# Credentials

`cmk-components`, `update-gerrit-changes` and `cmk-cockpit` talk to Gerrit, `ci-build-metrics` talks
to Jenkins. All of them find a username/token pair the same way (`cmk_dev_lib/credentials/credentials.py`).

## Lookup order

1. Environment variables. Only if you pass _both_ `--gerrit-username-var NAME` and
   `--gerrit-api-token-var NAME` (or the `--jenkins-*` twins). The flags take the _names_ of the
   variables, not the values. If one of the variables is unset the tool exits 1 right there and
   doesn't try the other sources.
2. `~/.netrc`, entry for the hostname of the URL (e.g. `review.lan.tribe29.com`).
3. The desktop keyring (any freedesktop Secret Service, GNOME keyring included). Items are found
   by the attribute `server=<hostname>`. A locked keyring pops up an unlock dialog.
4. Interactive prompt. Only if stdout is a terminal, otherwise exit 1. The prompt asks whether to
   store the pair in the keyring.

## Where the tokens come from

- Gerrit: `<gerrit-url>/settings/#HTTPCredentials`
- Jenkins: `<jenkins-url>/me/configure`

## `--store-credentials`

Takes a value (`--store-credentials yes`), not a bare flag. Any non-empty value makes the tool
store the prompted pair without asking. Only matters when the prompt is reached.

## Gotchas

- A wrong netrc password means no prompt. The tool takes what it finds and fails on the first
  request.
- The keyring lookup doesn't catch a missing Secret Service. On a headless box without D-Bus you
  get a traceback instead of falling through to the prompt.
