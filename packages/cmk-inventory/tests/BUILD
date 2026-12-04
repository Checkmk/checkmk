load("@aspect_rules_py//py:defs.bzl", "py_library")

py_library(
    name = "tests",
    testonly = True,
    srcs = ["__init__.py"],
    imports = [".."],
    visibility = ["//packages/cmk-inventory/tests:__subpackages__"],
)
