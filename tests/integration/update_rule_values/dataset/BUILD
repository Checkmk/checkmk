load("@aspect_rules_py//py:defs.bzl", "py_binary", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")
load("@rules_shell//shell:sh_binary.bzl", "sh_binary")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

# The tool that makes a dataset: it enumerates the values of every ruleset
# of this checkout (value_enumeration.py) in the test's stand-in for a site
# and writes the file to pin. See README.md. test_generation.py, collected
# by every edition's test target (rule_values_test.bzl), proves the
# enumeration handles every ruleset of this checkout.
py_library(
    name = "dataset",
    testonly = True,
    srcs = [
        "make_dataset.py",
        "test_generation.py",
        "value_enumeration.py",
    ],
    imports = ["../../../.."],
    visibility = ["//tests/integration/update_rule_values:__subpackages__"],
    deps = [
        "//cmk/gui/watolib",
        "//packages/cmk-ccc:version",
        "//tests/integration/update_rule_values/common",
        requirement("pytest"),  # test_generation.py
    ],
)

# The enumeration's own test: every structural alternative of a form, once.
py_cmk_test(
    name = "test",
    srcs = ["test_value_enumeration.py"],
    # Named, or pytest collects the check's test module from the runfiles too.
    args = ["$(rootpath test_value_enumeration.py)"],
    use_project_pytest_config = True,
    visibility = ["//visibility:private"],
    deps = [":dataset"],
)

# `bazel run --cmk_edition=<edition> :generate -- --output <dir>`: the flag
# picks the plug-ins the tool registers, as it does for the rest of the tree.
py_binary(
    name = "generate",
    testonly = True,
    srcs = ["make_dataset.py"],
    env = select({
        "@cmk//edition:cloud": {"EDITION": "cloud"},
        "@cmk//edition:community": {"EDITION": "community"},
        "@cmk//edition:pro": {"EDITION": "pro"},
        "@cmk//edition:ultimate": {"EDITION": "ultimate"},
        "@cmk//edition:ultimatemt": {"EDITION": "ultimatemt"},
    }),
    main = "make_dataset.py",
    visibility = ["//visibility:private"],
    deps = [":dataset"] + select({
        "@cmk//edition:cloud": ["//cmk/editions/nonfree:cloud"],
        "@cmk//edition:community": ["//cmk/editions:community"],
        "@cmk//edition:pro": ["//cmk/editions/nonfree:pro"],
        "@cmk//edition:ultimate": ["//cmk/editions/nonfree:ultimate"],
        "@cmk//edition:ultimatemt": ["//cmk/editions/nonfree:ultimatemt"],
    }),
)

# make_datasets.sh OUTPUT [EDITION...]: one `bazel run :generate` per
# edition, from the checkout. A target so the linters see the script; it is
# run from the checkout, not through Bazel.
sh_binary(
    name = "make_datasets",
    testonly = True,
    srcs = ["make_datasets.sh"],
    visibility = ["//visibility:private"],
)
