load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

py_library(
    name = "conftest",
    testonly = True,
    srcs = ["conftest.py"],
    visibility = [":__subpackages__"],
    deps = ["//tests/testlib/unit"],
)

py_cmk_test(
    name = "update_config",
    srcs = glob(
        include = ["**/*.py"],
        exclude = ["conftest.py"],
    ),
    args = ["--random-order-bucket=global"],
    env = {"EDITION": "community"},
    use_project_pytest_config = True,
    visibility = ["//visibility:private"],
    deps = [
        ":conftest",
        "//cmk/gui:core_toolkit",
        "//cmk/gui/watolib",
        "//cmk/plugins/checkmk/update_config",
        "//cmk/update_config",
        "//packages/cmk-check-engine/cmk/checkengine/plugins",
        "//packages/cmk-mkp-tool",
        "//packages/cmk-plugin-apis:discover_plugins",
        "//packages/cmk-plugin-apis:update_config",
        "//packages/cmk-plugins/cmk/plugins/lib",
        "//packages/cmk-ruleset-matcher",
        "//tests/unit:conftest",
        requirement("pytest-mock"),
        requirement("pytest-random-order"),
    ],
)
