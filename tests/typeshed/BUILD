load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")

py_library(
    name = "marshmallow-oneofschema-stubs",
    srcs = [
        "marshmallow_oneofschema/__init__.pyi",
        "marshmallow_oneofschema/one_of_schema.pyi",
    ],
    visibility = ["//visibility:public"],
    deps = [requirement("marshmallow")],
)

py_library(
    name = "python-jenkins-stubs",
    srcs = ["jenkins/__init__.pyi"],
    visibility = ["//visibility:public"],
    deps = [requirement("requests")],
)
