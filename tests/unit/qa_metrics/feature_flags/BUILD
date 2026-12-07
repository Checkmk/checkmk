load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

py_cmk_test(
    name = "tests",
    size = "small",
    srcs = [
        "__init__.py",
        "test_export.py",
    ],
    imports = ["../../../.."],
    deps = [
        "//packages/cmk-flags",
        "//packages/cmk-flags:descriptions",
        "//packages/cmk-plugin-apis:rulesets",
        "//tests/qa_metrics/feature_flags",
    ],
)
