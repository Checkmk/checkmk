load("@aspect_rules_py//py:defs.bzl", "py_library")

exports_files(
    ["nosec_reason.py"],
    visibility = ["//tests/unit/bandit-nosec-markers:__pkg__"],
)

py_library(
    name = "bandit-nosec-markers",
    testonly = True,
    srcs = glob(["**/*.py"]),
    imports = ["../.."],
    visibility = ["//tests:__subpackages__"],
)
