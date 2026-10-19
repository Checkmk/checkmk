load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

# The check and the test module, shared by the edition targets; the
# dataset module also serves the dataset tool.
py_library(
    name = "common",
    testonly = True,
    srcs = glob(
        ["*.py"],
        exclude = [
            "test_check.py",
            "test_dataset.py",
        ],
    ),
    imports = ["../../../.."],
    visibility = ["//tests/integration/update_rule_values:__subpackages__"],
    deps = [
        "//cmk/gui:config",
        "//cmk/gui/watolib",
        "//cmk/plugins/checkmk/update_config",
        "//cmk/update_config",
        "//cmk/utils:redis",
        "//packages/cmk-ccc:site",
        "//packages/cmk-ccc:version",
        "//packages/cmk-ruleset-matcher",
        "//tests/testlib/common",
        requirement("pytest"),
    ],
)

# The judgement and the merge on synthetic data, in milliseconds: the change
# validation runs it, unlike the edition targets.
py_cmk_test(
    name = "unit",
    srcs = [
        "test_check.py",
        "test_dataset.py",
    ],
    # Named, or pytest collects the check's test module from the runfiles too.
    args = [
        "$(rootpath test_check.py)",
        "$(rootpath test_dataset.py)",
    ],
    use_project_pytest_config = True,
    visibility = ["//visibility:private"],
    deps = [":common"],
)
