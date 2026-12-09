load("@aspect_rules_py//py:defs.bzl", "py_library")
load("//bazel/rules:doctest.bzl", "py_doc_test")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

# Imported by their file names, with this directory as import root, so that their module names
# differ from the paths that pytest names its tests after
py_library(
    name = "probe_lib",
    srcs = ["probe_lib.py"],
    imports = ["."],
)

py_library(
    name = "failing_lib",
    srcs = ["failing_lib.py"],
    imports = ["."],
)

py_library(
    name = "broken_lib",
    srcs = ["broken_lib.py"],
    imports = ["."],
)

py_library(
    name = "skipping_lib",
    srcs = ["skipping_lib.py"],
    imports = ["."],
)

py_library(
    name = "empty_lib",
    srcs = ["empty_lib.py"],
    imports = ["."],
)

# Only run by the test below
py_doc_test(
    name = "probe",
    size = "small",
    srcs = [":probe_lib"],
    tags = ["manual"],
)

# Only run by the test below, and fails on purpose
py_doc_test(
    name = "failing",
    size = "small",
    srcs = [":failing_lib"],
    tags = ["manual"],
)

# Only run by the test below, and fails on purpose
py_doc_test(
    name = "uncollectable",
    size = "small",
    srcs = [
        ":broken_lib",
        ":skipping_lib",
    ],
    tags = ["manual"],
)

# Only run by the test below
py_doc_test(
    name = "empty",
    size = "small",
    srcs = [":empty_lib"],
    tags = ["manual"],
)

py_cmk_test(
    name = "doctest_runner",
    size = "small",
    srcs = ["test_doctest_runner.py"],
    data = [
        ":empty",
        ":failing",
        ":probe",
        ":uncollectable",
    ],
    env = {
        "EMPTY": "$(rootpath :empty)",
        "FAILING": "$(rootpath :failing)",
        "PROBE": "$(rootpath :probe)",
        "UNCOLLECTABLE": "$(rootpath :uncollectable)",
    },
    imports = ["."],
)
