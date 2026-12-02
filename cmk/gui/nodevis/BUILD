load("@aspect_rules_py//py:defs.bzl", "py_library")

py_library(
    name = "utils",
    srcs = ["utils.py"],
    imports = ["../../.."],
    visibility = [
        "//cmk:__subpackages__",
        "//tests:__subpackages__",
    ],
    deps = [
        "//cmk/gui:config",
        "//cmk/gui:core_toolkit",
        "//cmk/gui:page_toolkit",
        "//cmk/utils",
        "//packages/cmk-ccc:hostaddress",
        "//packages/cmk-ccc:store",
        "//packages/cmk-livestatus-client",
        "//packages/cmk-web/cmk/web/utils",
    ],
)

py_library(
    name = "topology",
    srcs = [
        "filters.py",
        "frontend_texts.py",
        "topology.py",
        "type_defs.py",
    ],
    imports = ["../../.."],
    visibility = [
        "//cmk:__subpackages__",
        "//tests:__subpackages__",
    ],
    deps = [
        ":utils",
        "//cmk/gui:auth_core",
        "//cmk/gui:config",
        "//cmk/gui:core_toolkit",
        "//cmk/gui:html_toolkit",
        "//cmk/gui:page_toolkit",
        "//cmk/gui/data_source",
        "//cmk/gui/pagetypes",
        "//cmk/gui/utils:middle",
        "//cmk/gui/views",
        "//cmk/gui/views:components",
        "//cmk/gui/visuals",
        "//cmk/utils:paths",
        "//packages/cmk-ccc:exceptions",
        "//packages/cmk-ccc:fileio",
        "//packages/cmk-ccc:hostaddress",
        "//packages/cmk-ccc:plugin-registry",
        "//packages/cmk-ccc:site",
        "//packages/cmk-ccc:store",
        "//packages/cmk-ccc:user",
        "//packages/cmk-ruleset-matcher",
        "//packages/cmk-web/cmk/web/utils",
    ],
)

py_library(
    name = "nodevis",
    srcs = [
        "__init__.py",
        "aggregation.py",
        "nodevis.py",
    ],
    imports = ["../../.."],
    visibility = [
        "//cmk:__subpackages__",
        "//tests:__subpackages__",
    ],
    deps = [
        ":topology",
        ":utils",
        "//cmk/bi",
        "//cmk/gui:auth_core",
        "//cmk/gui:config",
        "//cmk/gui:core_toolkit",
        "//cmk/gui:html_toolkit",
        "//cmk/gui:page_toolkit",
        "//cmk/gui/bi",
        "//cmk/gui/views",
        "//cmk/gui/views:components",
        "//cmk/gui/visuals",
        "//packages/cmk-ccc:user",
        "//packages/cmk-web/cmk/web/utils",
    ],
)
