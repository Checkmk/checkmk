load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")

# The rule value update check: see README.md. One test target per edition
# in community/ and nonfree/<edition>/, built by rule_values_test.bzl from
# the datasets pinned in pins.bzl.
py_library(
    name = "conftest",
    testonly = True,
    srcs = ["conftest.py"],
    visibility = [":__subpackages__"],
    deps = [
        "//cmk/gui:config",
        "//packages/cmk-ccc:version",
        "//packages/cmk-check-engine/cmk/checkengine/plugin_backend",
        "//packages/cmk-check-engine/cmk/checkengine/plugins",
        "//tests/integration/update_rule_values/common",
        "//tests/testlib/unit",
        requirement("pytest"),
    ],
)
