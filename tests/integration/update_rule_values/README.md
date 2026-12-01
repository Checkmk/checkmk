# Rule values across the update

Every value a ruleset of a supported base version can store has to survive
`cmk-update-config`. This package holds one dataset of such values per base
version and edition, produced on a checkout of that version and hosted on
Nexus, and runs each through the update's stages in process, after every
merge.

## What it checks

A rule's value on disk is whatever the form of the release that wrote it
produced: every cascading choice, every alternative, every optional key
present and absent. The migrations in `cmk-update-config` (the form spec's
`migrate`, the valuespec's `Migrate`, the ruleset tables in
`cmk/update_config/plugins/lib/rulesets.py`) have to take each of those
shapes to the current definition. A shape they miss is a rule the user
loses, usually silently (a value changed silently is another matter, see
"What the in-process run does not cover").

- A dataset (`common/dataset.py`, `pins.bzl`) is what
  `dataset/make_dataset.py` enumerated on a checkout of the base version,
  with that release's plug-ins and forms, through
  `tests/testlib/integration/value_enumeration.py`: every candidate
  migrated and validated by the base release's own definition, so the
  values are exactly what that release writes, with two exceptions the
  generator makes:
  enforced services with an empty item get a real one (the update rejects
  an empty item by design, werk 22507) and enforced service rulesets that
  mirror a check parameter ruleset keep one value;
  `with_enforced_service_items` and `without_mirrored_enforced_services` in
  `common/dataset.py` say why.
- Every dataset stands alone: the newest of a branch holds everything, so
  the dataset of a release no longer supported can go, and a published file
  is never redeployed. The test merges the pinned datasets of the edition
  (`merge` in `common/dataset.py`) before it writes a rule: a value once,
  with the base versions that wrote it. Consecutive patch releases differ in
  a handful of forms, so the work grows with what a release changed, not
  with the number of releases.
- `common/check.py` writes one rule per value into the folder
  `rule_values` of a fake site, and one bogus rule into a sentinel folder.
  Then it runs the stages of the update on them, in process, in the
  update's order: the pre-flight's validation, the update actions that
  rewrite rules before the rulesets action (`RULE_REWRITING_ACTIONS`; a
  guard in `common/test_rule_values.py` fails when a new action loads the
  rulesets and is in neither list), the transformation, the validation of
  what came out (`cmk.update_config` yields one outcome per rule and stage
  for this).
  The transformed values go through once more, since the migrations must be
  idempotent. It then asks where every rule went: kept, moved to a
  replacement ruleset, left behind as unknown ruleset, or vanished. The
  sentinel must be reported by every stage, so a stage that yields nothing
  fails the test instead of blinding it.
- `common/gaps.py` records what the update is known not to handle, with the
  reason and the editions and base versions it applies to. The tables are
  applied per value: an entry covers a report if it applies to every base
  version that wrote the value (a `fixed_in` set too early is a finding),
  and is stale if it applies to a version that wrote values of the ruleset
  and the update trips over none of them. So the tables cannot go stale.
  The failure message (`RATIONALE` in `check.py`) says which table fits
  which finding.
- `test_every_supported_base_version_has_a_dataset` fails once a release of
  the 3.0 branch or later is out
  (`tests/testlib/common/supported_base_versions.json` lists it) and no
  dataset for it is pinned yet, and for a pinned dataset of a release the
  file no longer lists. `dataset/README.md` says how to make one; a
  commented-out skip marker above the guard bridges the time until then,
  with a release-blocking ticket. The 2.5 branch is not guarded
  (`UNGUARDED_BRANCH` in `common/test_rule_values.py`): its two datasets are
  the only ones there will be.

One target per edition: `//tests/integration/update_rule_values/community:community`
and `nonfree/<edition>:<edition>`, built by `rule_values_test.bzl` from the
datasets of that edition. They need the internal network: the datasets are
on Nexus only (`bazel/extensions/rule_values_repositories.bzl`). The merged
datasets of 2.5.0 and 2.5.0p17 (37k to 44k rules, three percent more than
2.5.0p17 alone) take some five minutes in one piece on a developer
machine, nearly all of it in the form walks: six per rule (the three
stages, run twice), each building the visitors of the rule's form. So each
target is sharded (`PARTS` in `rule_values_test.bzl`): the test cuts the
merged datasets into `PARTS` parts, one item each, and every shard pays the
quarter of a minute of plug-in registration once. Every check judges a
ruleset on its own, so a part is checked like the whole. Two more shards
carry the guard and the dataset tool's enumeration test
(`dataset/test_generation.py`, two minutes: every ruleset of this checkout
through the enumeration, without leaf variants). A target then takes
about two minutes. That is still too slow
for every change: the targets carry the tag `too-slow-for-cv`, which the
change validation's unit test stage filters out
(`buildscripts/scripts/stages.yml`) and the post merge test-unit-all job
runs. A change to `cmk/update_config` or to a ruleset's migration runs the
edition's target by name before it is pushed.

## Making a new dataset

Every release of the 3.0 branch and later needs its datasets, one per
edition, made on a checkout of that release with its own copy of this
package, and pinned here. The guard fails until they are, so the pins land
in the commit that adds the release to `supported_base_versions.json`. The
release process makes them; `dataset/README.md` has the steps: generate
(unattended: the tool writes the datasets or fails), upload, pin, run the
five targets. `dataset/test_generation.py`, run by every edition's target,
proves on each branch that the tool handles every ruleset of the checkout,
so the generation on the release does not fail. The datasets of 2.5.0 and
2.5.0p17 were made once with a derivative of the tool that is not in the
repository (`dataset/README.md`); no further 2.5 datasets are made.

A red target after a merge belongs to the author of the merged change (the
post merge test-unit-all job runs the targets). A report a new dataset
brings is judged by the owners of `cmk/update_config`: a product bug, a
known gap (`common/gaps.py`) or intended behaviour.

## Why in process, with hosted data

The first version was a system test: the update tests' base site generated
the values, injected them as rules, the real `omd update` ran, and
the test parsed `update.log`. It covered the update as the user runs it, but
only nightly, and a finding came back a day after the change. Post merge,
a finding is hours away, and the target runs locally in a few minutes.

A unit test that bootstraps the previous release inside the test process was
rejected before that: more than two minutes per edition and change, and the
bootstrap leaked shapes of the nonfree editions into the community run. Data
checked into the repository was rejected as large and unreviewable. Both
objections fell once a checkout of the base version is the producer and
Nexus the store: a dataset is a quarter of a megabyte, and the test runs the
current `cmk-update-config` code on it in a few minutes per change.

What the in-process run does not cover: the `omd update` hook, the
`--conflict` handling, the prose the update prints, and the update actions
that do not touch rules (the ones that do run, as in the real update, under
the superuser context the update uses; `use_new_descriptions_for` is the
default a site that never changed the setting loads). And it compares no
migrated value with its input: a `migrate` that drops a key, or falls back
to the default for a shape it does not know, passes. The check sees what
raises, vanishes, is left as unknown ruleset, or changes again on a second
run; a value changed silently is not a finding here. It covers more of the
rest: the exact exception per rule and stage, idempotency, where each rule
ended up. The one patch it needs is the check information the forms of
the enforced services ask an automation for;
`tests/testlib/integration/site_stand_in.py` feeds it from the loaded
check plug-ins, for the test and the generator alike.

## Where this can go

- The value enumeration (`tests/testlib/integration/value_enumeration.py`)
  has nothing in it about the update. The same values can be fed to
  whatever consumes rule values: the bakery does it already (every
  `agent_config` value through its bakelet, in the same stand-in,
  `tests/integration/plugin_invariants/nonfree/bakery_rule_values/`), the
  special agent command builders, notification plug-ins.
- The enumeration covers structure, and of content a fixed list of shapes
  users store: macros, empty, padded and non-ASCII strings, IPv6, Windows
  paths, regex syntax, zero and out-of-range numbers, stored passwords
  (`_STRING_VARIANTS` and its siblings in `value_enumeration.py`), each
  only as far as the base release's own validator takes it. Logic that
  depends on other values than these is not exercised; a shape worth
  covering goes into those tables, never into a dataset by hand.
- Rulesets the base release's own definition rejects a value of
  (`REJECTED_BY_THE_BASE_RELEASE`) are bugs of that release. They are
  recorded here because the base release cannot be changed from master; a
  fix there removes the entry.
- Datasets of older patch releases of a guarded branch can be added any
  time; the guard insists on every supported release of such a branch, and
  reports a pin of a release no longer supported.
