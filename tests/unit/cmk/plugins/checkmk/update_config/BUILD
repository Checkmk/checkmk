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

py_library(
    name = "selfbootstrap_conf_d_helpers",
    testonly = True,
    srcs = ["selfbootstrap_conf_d_helpers.py"],
    visibility = ["//tests/unit/cmk:__subpackages__"],
    deps = ["//cmk/gui/watolib"],
)

py_cmk_test(
    name = "update_config",
    srcs = glob(
        include = ["**/*.py"],
        exclude = [
            "conftest.py",
            "selfbootstrap_conf_d_helpers.py",
        ],
    ),
    args = ["--random-order-bucket=global"],
    env = {"EDITION": "community"},
    tags = [
        "deballast-keep=//packages/cmk-maps:registration",  # FIXME: test exercises feature specific code
    ],
    use_project_pytest_config = True,
    visibility = ["//visibility:private"],
    deps = [
        ":conftest",
        ":selfbootstrap_conf_d_helpers",
        "//cmk/config",
        "//cmk/gui:core_toolkit",
        "//cmk/gui/watolib",
        "//cmk/plugins/checkmk/update_config",
        "//cmk/update_config",
        "//packages/cmk-backup:utils",
        "//packages/cmk-ccc:store",
        "//packages/cmk-check-engine/cmk/checkengine/plugins",
        "//packages/cmk-flags:descriptions",
        "//packages/cmk-flags:gui",
        "//packages/cmk-maps:registration",
        "//packages/cmk-mkp-tool",
        "//packages/cmk-plugin-apis:discover_plugins",
        "//packages/cmk-plugin-apis:server_side_programs",
        "//packages/cmk-plugin-apis:update_config",
        "//packages/cmk-plugins/cmk/plugins/lib",
        "//packages/cmk-ruleset-matcher",
        "//packages/cmk-werks:core",
        "//packages/cmk-werks:flavor_cmk",
        "//packages/cmk-werks:site",
        "//tests/unit:conftest",
        "//tests/unit/cmk/gui:helpers",
        requirement("flask"),
        requirement("pytest-asyncio"),
        requirement("pytest-mock"),
        requirement("pytest-random-order"),
    ],
)
