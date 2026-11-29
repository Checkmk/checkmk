load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

py_cmk_test(
    name = "nosec_reason",
    size = "small",
    srcs = ["test_nosec_reason.py"],
    data = ["//tests/bandit-nosec-markers:nosec_reason.py"],
    env = {"NOSEC_REASON": "$(rootpath //tests/bandit-nosec-markers:nosec_reason.py)"},
)
