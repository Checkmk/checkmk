load("@aspect_rules_py//py:defs.bzl", "py_binary", "py_library")
load("@bazel_skylib//rules:run_binary.bzl", "run_binary")
load("@cmk_requirements//:requirements.bzl", "requirement")

py_library(
    name = "site_id",
    srcs = ["site_id.py"],
    imports = ["../.."],
    visibility = [
        "//cmk:__subpackages__",
        "//non-free/packages/cmk-ai-control-plane:__pkg__",
        "//tests:__subpackages__",
    ],
)

py_library(
    name = "product_usage",
    srcs = glob(
        ["**/*.py"],
        exclude = [
            "cli.py",
            "site_id.py",
        ],
    ),
    imports = ["../.."],
    visibility = [
        "//cmk:__subpackages__",
        "//tests:__subpackages__",
    ],
    deps = [
        ":site_id",
        "//cmk/utils",
        "//packages/cmk-ccc:log",
        "//packages/cmk-ccc:site",
        "//packages/cmk-ccc:version",
        "//packages/cmk-ccc:version-info",
        "//packages/cmk-check-engine:helper-interface",
        "//packages/cmk-flags",
        "//packages/cmk-livestatus-client",
        requirement("requests"),
        requirement("werkzeug"),
    ],
)

py_library(
    name = "product_usage_cli",
    srcs = ["cli.py"],
    imports = ["../.."],
    visibility = ["//:__subpackages__"],
    deps = [
        "//cmk/base/config",
        "//cmk/config",
        "//cmk/product_usage",
        "//cmk/utils:paths",
        "//packages/cmk-ccc:version",
        "//packages/cmk-ccc:version-info",
        "//packages/cmk-crash:crash",
        "//packages/cmk-licensing",
    ],
)

py_binary(
    name = "manifest_generator",
    testonly = True,
    srcs = ["manifest.py"],
    main = "manifest.py",
    deps = [":product_usage"],
)

run_binary(
    name = "manifest",
    testonly = True,
    outs = ["manifest.json"],
    args = ["$(execpath manifest.json)"],
    tool = ":manifest_generator",
    visibility = ["//visibility:public"],
)

run_binary(
    name = "cloud_trial_manifest",
    testonly = True,
    outs = ["cloud_trial_manifest.json"],
    args = [
        "--cloud-trial",
        "$(execpath cloud_trial_manifest.json)",
    ],
    tool = ":manifest_generator",
    visibility = ["//visibility:public"],
)
