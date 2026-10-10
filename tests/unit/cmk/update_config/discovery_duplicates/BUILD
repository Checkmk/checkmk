load("@aspect_rules_py//py:defs.bzl", "py_library")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

# A plug-in family of its own: every test that sees it also loads its actions.
py_library(
    name = "plugins",
    testonly = True,
    srcs = glob(["plugins/**/*.py"]),
    imports = ["plugins"],
    visibility = ["//visibility:private"],
    deps = ["//packages/cmk-plugin-apis:update_config"],
)

py_cmk_test(
    name = "discovery_duplicates",
    srcs = [
        "__init__.py",
        "test_discovery_duplicates.py",
    ],
    env = {"EDITION": "community"},
    tags = [
        "deballast-keep=//tests/unit/cmk/update_config/discovery_duplicates:plugins",  # loaded by plug-in discovery
    ],
    use_project_pytest_config = True,
    visibility = ["//visibility:private"],
    deps = [
        ":plugins",
        "//cmk/update_config",
        "//tests/unit:conftest",
        "//tests/unit/cmk/update_config:conftest",
    ],
)
