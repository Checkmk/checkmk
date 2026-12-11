load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")

# The browser fixtures and page objects for the GUI system tests.
py_library(
    name = "playwright",
    testonly = True,
    srcs = glob(["**/*.py"]),
    imports = ["../../.."],
    visibility = [
        "//non-free/nonfree_tests:__subpackages__",
        "//tests:__subpackages__",
    ],
    deps = [
        "//tests/testlib/common",
        "//tests/testlib/pytest_helpers",
        "//tests/testlib/system",
        requirement("playwright"),
        requirement("pytest"),
        requirement("pytest_playwright"),
    ],
)
