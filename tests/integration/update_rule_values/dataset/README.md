# Making a rule value dataset

Once per release of the 3.0 branch and later, the datasets of that release
are made, one per edition, uploaded and pinned; the release process does
it, these are the steps it follows. The guard
`test_every_supported_base_version_has_a_dataset` fails until then, so the
pins go into the commit that lists the release in
`tests/testlib/common/supported_base_versions.json`. A dataset is complete
on its own; the test merges it with the pinned ones of the edition, so a
release adds only the values it changed to the test's work. The 2.5
datasets are a different story, see the end.

The generator runs on a checkout of the release, with the release's own
copy of this package: the same stand-in for a site the test runs in
(`tests/testlib/integration/site_stand_in.py`), with that checkout's
plug-ins and forms, so the values are exactly what that release writes. No package, no site, no sudo.
Nothing in the result is edited by hand: the run writes the dataset, or it
exits non-zero.

## Steps

1. Check out the release (`git checkout v3.0.0p1`, in a worktree of its
   own).

2. Make the datasets, from that checkout:

   ```bash
   tests/integration/update_rule_values/dataset/make_datasets.sh /tmp/rule-values
   ```

   One Bazel run per edition (`--cmk_edition` picks the plug-ins the tool
   registers, so the editions cannot share a process); editions named after
   the directory limit the run, and one edition is

   ```bash
   bazel run --cmk_edition=pro //tests/integration/update_rule_values/dataset:generate -- --output /tmp/rule-values
   ```

   The version is the checkout's. A run takes some ten minutes per edition
   (the leaf variants multiply the values). Each writes
   `<output>/rule-values-<version>-<edition>-1.repr.gz` and prints its
   sha256, the `pins.bzl` entry, the `use_repo` name and the upload
   command. It fails if the enumeration cannot handle a form of the release
   (a form spec class it knows only the default value of, a crash on a
   model). That is a defect of
   `tests/testlib/integration/value_enumeration.py`, not of the release:
   `test_generation.py` runs the enumeration on every checkout's own
   rulesets in the edition's test target, so the branch is red before
   its release when this can happen. Fix it on master, backport, run again. It
   also fails for a ruleset the enumeration finds no value for, unless
   `NO_VALUES` in `make_dataset.py` names it with the reason; that one
   `test_generation.py` cannot find (without leaf variants hundreds of
   rulesets are empty), so it shows up on the release checkout only.

   The rest of what the generator logs is in the dataset and judged by the
   test, not here: values the release's own definition rejects ("the base
   release rejects N candidate(s)") are bugs of that release and go into
   `common/gaps.py` under `REJECTED_BY_THE_BASE_RELEASE` when the test
   reports them; `uncovered` and `macro_fields_without_macro` say what no
   value covers.

3. Upload the five files, with the Nexus credentials in the environment
   (the file name carries a serial, the repository refuses redeploys, so a
   dataset made again after a fix takes `--serial 2`):

   ```bash
   source buildscripts/scripts/nexus_upload.sh && nexus_init && write_netrc \
       && upload_nexus /tmp/rule-values/rule-values-2.5.0p18-pro-1.repr.gz; rm -f "$NETRC"
   ```

4. Pin, on master: add the `struct(...)` line the generator printed to
   `pins.bzl` and the repository name to the `use_repo` of
   `rule_values_repos` in `MODULE.bazel`. The datasets must be on Nexus
   before `tests/testlib/common/supported_base_versions.json` lists the
   release: the guard fails for a listed release without a dataset, and a
   pin without a file behind it fails every target of the edition at fetch
   time.

5. Run all five targets, before the pins are pushed. A new finding is for
   the owners of `cmk/update_config` to judge: a product bug, a known gap
   (`common/gaps.py`, as the failure message explains) or intended
   behaviour. Commit the pins with the gaps the run needed, push.

## How to run on local rule files

To run a target on a dataset that is not on Nexus (one just made, before
the upload, or one changed for an experiment), replace the repository Bazel
would fetch by a local directory holding the file. The pin (step 4) has to
exist for the override to apply.

```bash
mkdir -p /tmp/rule-values/repo-pro/file
cp /tmp/rule-values/rule-values-2.5.0p18-pro-1.repr.gz /tmp/rule-values/repo-pro/file/
printf 'exports_files(["rule-values-2.5.0p18-pro-1.repr.gz"])\nfilegroup(name = "file", srcs = ["rule-values-2.5.0p18-pro-1.repr.gz"], visibility = ["//visibility:public"])\n' \
    > /tmp/rule-values/repo-pro/file/BUILD
touch /tmp/rule-values/repo-pro/MODULE.bazel
bazel test --override_repository=+rule_values+rule_values_pro_2_5_0p18=/tmp/rule-values/repo-pro \
    //tests/integration/update_rule_values/nonfree/pro:pro
```

The repository name is `rule_values_<edition>_<version with dots as
underscores>`, as the generator prints it; every pinned dataset of the
edition the target runs needs a file, from Nexus or an override.

## What the dataset is

`common/dataset.py` documents the file. It is a Python literal, gzipped,
because rule values hold tuples JSON would flatten. To look at one:

```bash
python3 -c 'import ast, gzip, sys; d = ast.literal_eval(gzip.open(sys.argv[1], "rt").read()); print(d["rulesets"][sys.argv[2]])' \
    rule-values-2.5.0p18-pro-1.repr.gz checkgroup_parameters:cpu_load
```

The datasets Bazel fetched for the test targets sit under
`$(bazel info output_base)/external/+rule_values+rule_values_<edition>_<version>/file/`.

## The 2.5 datasets

The 2.5 branch predates this package: neither `v2.5.0` nor `v2.5.0p17`
holds it, and none of it is backported, so the steps above do not apply
there. The pinned datasets of 2.5.0 and 2.5.0p17 were made once, by hand,
with a derivative of this tool: master's `value_enumeration.py` and a
stand-in for a site built from 2.5's own unit test fixtures, on a checkout
of the release. The `generator_commit` of those datasets names commits of
that derivative, which is not in the repository. That is accepted: no
further 2.5 datasets will be made, the guard leaves the branch out
(`UNGUARDED_BRANCH` in `common/test_rule_values.py`), and
`test_generation.py` proves nothing for 2.5. From 3.0.0 on every release
carries the tool.
