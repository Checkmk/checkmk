load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")

package(default_visibility = [":__subpackages__"])

py_library(
    name = "maps",
    testonly = True,
    srcs = glob(
        include = ["**/*.py"],
    ),
    imports = ["../../.."],
    deps = [
        requirement("playwright"),
        requirement("pytest"),
        requirement("pytest_playwright"),
        "//tests/testlib/common",
        "//tests/testlib/playwright",
        "//tests/testlib/system",
    ],
)
