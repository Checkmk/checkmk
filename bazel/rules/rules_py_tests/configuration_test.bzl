"""Verifies that rules_py's py_test stays in the configuration of the targets around it.

Unpatched, rules_py 1.13.0's transition copies rules_python's default Python version into its
own flag, so every py_binary and py_test forks into a k8-fastbuild-ST-* tree, where CI finds
neither their test results nor their mypy results. See rules_py-no_python_version_fork.patch.
"""

load("@bazel_skylib//lib:unittest.bzl", "analysistest", "asserts")

def _impl(ctx):
    env = analysistest.begin(ctx)
    target = analysistest.target_under_test(env)
    roots = sorted({f.root.path: None for f in target[DefaultInfo].files.to_list() if not f.is_source}.keys())
    asserts.equals(
        env,
        [ctx.bin_dir.path],
        roots,
        "the py_test's outputs left the configuration of the targets around it",
    )
    return analysistest.end(env)

stays_in_configuration_test = analysistest.make(_impl)
