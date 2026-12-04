load("@aspect_rules_py//py:defs.bzl", "py_library")

package(default_visibility = ["//tests:__subpackages__"])

py_library(
    name = "components",
    testonly = True,
    srcs = [
        "__init__.py",
        "_ownership.py",
    ],
    imports = ["../../.."],
    deps = [
        "//packages/cmk-dev:code-ownership",
    ],
)
