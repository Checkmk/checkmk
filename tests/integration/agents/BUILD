load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

py_cmk_test(
    name = "agents",
    srcs = glob(["*.py"]),
    data = ["//agents:agent_pkg_buildroot"],
    env = {"AGENT_PKG_BUILDROOT": "$(rootpath //agents:agent_pkg_buildroot)"},
)
