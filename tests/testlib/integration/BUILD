load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")

# In-process helpers for integration tests, on top of the unit testlib's
# fake site: a stand-in for a site that the GUI's forms work in, and the
# enumeration of every value a ruleset's form can write. Nothing here needs
# a running site.
py_library(
    name = "integration",
    testonly = True,
    srcs = glob(["*.py"]),
    imports = ["../../.."],
    visibility = [
        "//non-free/nonfree_tests:__subpackages__",
        "//tests/integration:__subpackages__",
        "//tests/unit/testlib:__subpackages__",
    ],
    deps = [
        "//cmk/gui:config",
        "//cmk/gui/watolib",
        "//cmk/utils:redis",
        "//packages/cmk-ccc:version",
        "//packages/cmk-check-engine/cmk/checkengine/plugin_backend",
        "//packages/cmk-check-engine/cmk/checkengine/plugins",
        "//packages/cmk-plugin-apis:rulesets",
        "//packages/cmk-ruleset-matcher",
        "//tests/testlib/unit",
        requirement("pytest"),
    ],
)
