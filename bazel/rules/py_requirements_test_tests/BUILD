load("@aspect_rules_py//py:defs.bzl", "py_library")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")
load("//bazel/rules:py_requirements_test.bzl", "py_requirements_test")

py_library(
    name = "probe_lib",
    srcs = ["probe_lib.py"],
    imports = [".."],
)

# Only run by the test below
py_requirements_test(
    name = "probe",
    size = "small",
    imports = [".."],
    libs = [":probe_lib"],
    requirements_in = "probe_requirements.in",
    tags = ["manual"],
)

py_cmk_test(
    name = "junit_xml",
    size = "small",
    srcs = ["test_junit_xml.py"],
    data = [
        ":probe",
        "//tests/code_quality/requirements:mapping",
    ],
    env = {
        "PIP_PACKAGE_MAPPING": "$(rootpath //tests/code_quality/requirements:mapping)",
        "PROBE": "$(rootpath :probe)",
    },
    imports = [".."],
)
