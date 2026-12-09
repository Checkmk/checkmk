load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

py_cmk_test(
    name = "without_project_config",
    size = "small",
    srcs = ["test_without_project_config.py"],
    imports = [".."],
    # Outside the sandbox, the runfiles lie below the execroot's pyproject.toml.
    tags = ["no-sandbox"],
)
