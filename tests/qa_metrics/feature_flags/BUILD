load("@aspect_rules_py//py:defs.bzl", "py_binary", "py_library")

package(default_visibility = ["//tests:__subpackages__"])

py_library(
    name = "feature_flags",
    testonly = True,
    srcs = [
        "__init__.py",
        "export.py",
    ],
    imports = ["../../.."],
    deps = ["//packages/cmk-flags:descriptions"],
)

py_binary(
    name = "export",
    testonly = True,
    srcs = ["export.py"],
    imports = ["../../.."],
    deps = [":feature_flags"],
)
