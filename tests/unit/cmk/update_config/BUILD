load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

py_library(
    name = "conftest",
    testonly = True,
    srcs = ["conftest.py"],
    visibility = [":__subpackages__"],
    deps = [
        "//tests/testlib/unit",
        requirement("pytest"),
    ],
)

py_cmk_test(
    name = "update_config",
    srcs = glob(
        include = ["**/*.py"],
        exclude = [
            "**/conftest.py",
        ],
    ),
    args = [
        "--random-order-bucket=global",
    ],
    env = {"EDITION": "community"},
    use_project_pytest_config = True,
    visibility = ["//visibility:private"],
    deps = [
        ":conftest",
        "//cmk/update_config",
        "//packages/cmk-ccc:store",
        "//packages/cmk-check-engine/cmk/checkengine/plugins",
        "//packages/cmk-plugin-apis:update_config",
        "//tests/unit:conftest",
        "//tests/unit/cmk/plugins/checkmk/update_config:selfbootstrap_conf_d_helpers",
        "//tests/unit/cmk/update_config/plugins_test",
        requirement("flask"),
        requirement("pytest-asyncio"),
        requirement("pytest-mock"),
        requirement("pytest-random-order"),
    ],
)
