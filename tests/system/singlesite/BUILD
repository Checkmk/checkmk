load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")

package(default_visibility = [":__subpackages__"])

py_library(
    name = "singlesite",
    testonly = True,
    srcs = glob(
        include = ["**/*.py"],
        exclude = ["**/nonfree/**"],
    ) + select({
        "//:gpl+nonfree_repo": glob(
            include = ["**/nonfree/**/*.py"],
            allow_empty = True,
        ),
        "//:gpl_repo": [],
    }),
    imports = ["../../.."],
    deps = [
        requirement("pytest"),
        requirement("pytest-check"),
        requirement("pytest-mock"),
        requirement("pysaml2"),
        requirement("matplotlib"),
        requirement("requests"),
        requirement("pyyaml"),
        requirement("clickhouse_connect"),
        requirement("cryptography"),
        requirement("python-dateutil"),
        requirement("pysnmp"),
        requirement("psutil"),
        requirement("semver"),
        requirement("polyfactory"),
        requirement("psycopg"),
        requirement("protobuf"),
        requirement("pyopenssl"),
        requirement("beautifulsoup4"),
        "//cmk/gui:app",
        "//cmk/gui/agent_download",
        "//cmk/gui/custom_icons",
        "//cmk/gui/plugins/dashboard",
        "//cmk/gui/plugins/sidebar",
        "//cmk/gui/plugins/wato",
        "//cmk/gui/sidebar",
        "//cmk/post_rename_site",
        "//cmk/utils:redis",
        "//tests/testlib/common",
        "//tests/testlib/pytest_helpers",
        "//tests/testlib/system",
    ] + select({
        "//:gpl+nonfree_repo": [
            "//cmk/gui/nonfree/pro",
            "//non-free/packages/cmk-bakery",
            "//non-free/packages/cmk-core-helpers:inline-snmp",
            "//non-free/packages/cmk-liveproxyd",
            "//non-free/packages/cmk-otel-collector:testlib",
            "//non-free/packages/cmk-robotmk:telemetry",
            "//non-free/packages/cmk-telemetry:cmk-telemetry-custom-query-rule-value",
            "//non-free/tests/testlib/system:data_backend",
            "//non-free/tests/testlib/system:opentelemetry",
            "//non-free/tests/testlib/system:robotmk",
            "//non-free/tests/testlib/system:telemetry_custom_services",
            "//non-free/tests/testlib/system/licensing",
            "//packages/cmk-agent-receiver",
        ],
        "//:gpl_repo": [],
    }),
)
