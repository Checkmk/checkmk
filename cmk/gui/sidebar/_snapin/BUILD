load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")

py_library(
    name = "snapin_registry",
    srcs = [
        "_base.py",
        "_permission_section.py",
        "_registry.py",
    ],
    imports = ["../../../.."],
    visibility = [
        "//cmk:__subpackages__",
        "//tests:__subpackages__",
    ],
    deps = [
        "//cmk/gui:auth_core",
        "//cmk/gui:config",
        "//cmk/gui:core_toolkit",
        "//cmk/gui:page_toolkit",
        "//cmk/gui/pagetypes",
        "//cmk/gui/utils:middle",
        "//cmk/gui/valuespec",
        "//packages/cmk-ccc:plugin-registry",
        requirement("pydantic"),
        "//packages/cmk-web/cmk/web/utils",
    ],
)

py_library(
    name = "_snapin",
    srcs = glob(
        include = ["**/*.py"],
        exclude = [
            "_base.py",
            "_permission_section.py",
            "_registry.py",
        ],
    ),
    imports = ["../../../.."],
    visibility = [
        "//cmk:__subpackages__",
        "//tests:__subpackages__",
    ],
    deps = [
        ":snapin_registry",
        "//cmk/gui:auth_core",
        "//cmk/gui:config",
        "//cmk/gui:core_toolkit",
        "//cmk/gui:html_toolkit",
        "//cmk/gui:messaging",
        "//cmk/gui:page_toolkit",
        "//cmk/gui/dashboard",
        "//cmk/gui/monitor/hosts",
        "//cmk/gui/monitor/legacy_context",
        "//cmk/gui/monitor/services",
        "//cmk/gui/nodevis:topology",
        "//cmk/gui/pagetypes",
        "//cmk/gui/search:matchers",
        "//cmk/gui/search:quicksearch",
        "//cmk/gui/utils",
        "//cmk/gui/utils:middle",
        "//cmk/gui/valuespec",
        "//cmk/gui/views:components",
        "//cmk/gui/visuals",
        "//cmk/gui/watolib",
        "//cmk/gui/watolib:groups_io",
        "//cmk/utils:redis",
        "//packages/cmk-ccc:exceptions",
        "//packages/cmk-ccc:site",
        "//packages/cmk-ccc:user",
        "//packages/cmk-livestatus-client",
        "//packages/cmk-shared-typing:cmk_shared_typing_py",
        "//packages/cmk-web/cmk/web/utils",
        requirement("redis"),
    ],
)
