load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

# The value enumeration's own test: every structural alternative of a form, once.
py_cmk_test(
    name = "integration",
    size = "small",
    srcs = ["test_value_enumeration.py"],
    use_project_pytest_config = True,
    visibility = ["//visibility:private"],
    deps = ["//tests/testlib/integration"],
)
