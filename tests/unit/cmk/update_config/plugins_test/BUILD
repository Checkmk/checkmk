load("@aspect_rules_py//py:defs.bzl", "py_library")

py_library(
    name = "plugins_test",
    testonly = True,
    srcs = glob(["cmk/**/*.py"]),
    imports = ["."],
    visibility = ["//tests/unit/cmk/update_config:__pkg__"],
    deps = ["//packages/cmk-plugin-apis:update_config"],
)
