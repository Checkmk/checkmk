load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")

# In-process test helpers: a fake site, the WSGI test app and REST API
# client, config scenarios. Nothing here needs a running site or a
# container. Used by tests/unit, tests/openapi and package tests.
py_library(
    name = "unit",
    testonly = True,
    srcs = glob(
        ["**/*.py"],
        exclude = ["bakelet_testing.py"],
    ),
    imports = ["../../.."],
    tags = [
        "deballast-keep=//cmk/schema_migrations:oauth",  # discovered at runtime via discover_db_migrations, not imported
    ],
    visibility = [
        "//non-free/packages/cmk-robotmk:__pkg__",
        "//non-free/tests:__subpackages__",
        "//tests:__subpackages__",
    ],
    deps = [
        "//cmk/base",
        "//cmk/base/config",
        "//cmk/config",
        "//cmk/gui:app",
        "//cmk/gui:config",
        "//cmk/gui:core_toolkit",
        "//cmk/gui:customer",
        "//cmk/gui/background_job/job",
        "//cmk/gui/background_job/process",
        "//cmk/gui/graphing",
        "//cmk/gui/mkeventd",
        "//cmk/gui/openapi:openapi_init",
        "//cmk/gui/openapi/endpoints",
        "//cmk/gui/openapi/framework",
        "//cmk/gui/openapi/restful_objects:type_defs",
        "//cmk/gui/openapi/spec/editions",
        "//cmk/gui/plugins/wato/check_parameters:stub",
        "//cmk/gui/rest_api_types:notifications",
        "//cmk/gui/userdb",
        "//cmk/gui/watolib",
        "//cmk/gui/watolib:config_infra",
        "//cmk/schema_migrations:oauth",
        "//cmk/utils",
        "//cmk/utils:paths",
        "//cmk/utils:redis",
        "//packages/cmk-ccc:site",
        "//packages/cmk-ccc:version",
        "//packages/cmk-crash:crash",
        "//packages/cmk-crypto",
        "//packages/cmk-licensing",
        "//packages/cmk-livestatus-client:py_livestatus",
        "//packages/cmk-ruleset-matcher",
        "//packages/cmk-schema-manager",
        "//packages/cmk-wsgi",
        "//tests/testlib/common",
        requirement("fakeredis"),
        requirement("flask"),
        requirement("pytest"),
        requirement("pytest-mock"),
        requirement("werkzeug"),
    ],
)

# Runs bakelets in unit tests. Kept apart from :unit, so that the tests
# of the plug-in families do not depend on the GUI.
py_library(
    name = "bakelet_testing",
    testonly = True,
    srcs = ["bakelet_testing.py"],
    imports = ["../../.."],
    visibility = ["//tests:__subpackages__"],
    deps = [
        "//packages/cmk-plugin-apis:bakery",
        requirement("pytest-mock"),
    ],
)
