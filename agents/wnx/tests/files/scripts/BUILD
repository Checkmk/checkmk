load("@rules_python//python:defs.bzl", "py_binary")

py_binary(
    name = "combine-utf8",
    testonly = True,
    srcs = ["combine_utf.py"],
    imports = ["../.."],
    main = "combine_utf.py",
    visibility = ["//visibility:public"],
)
