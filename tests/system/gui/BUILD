load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")

package(default_visibility = [":__subpackages__"])

py_library(
    name = "gui",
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
        "//packages/cmk-plugins/cmk/plugins/aws_deprecated",
        "//packages/cmk-plugins/cmk/plugins/aws_v2",
        "//packages/cmk-plugins/cmk/plugins/azure_v2",
        "//packages/cmk-plugins/cmk/plugins/gcp",
        requirement("playwright"),
        requirement("pytest"),
        requirement("requests"),
        requirement("faker"),
        requirement("pyyaml"),
        requirement("pytest_playwright"),
        requirement("clickhouse_connect"),
        "//tests/testlib/common",
        "//tests/testlib/playwright",
        "//tests/testlib/system",
    ] + select({
        "//:gpl+nonfree_repo": [
            "//cmk/gui/nonfree/pro",
            "//non-free/nonfree_tests/testlib/system:data_backend",
            "//non-free/nonfree_tests/testlib/system:telemetry_custom_services",
            "//non-free/nonfree_tests/testlib/system/licensing",
            "//non-free/packages/cmk-telemetry:cmk-telemetry-dcd-connection-label",
            "//non-free/packages/cmk-telemetry:cmk-telemetry-disabled-sections-rule-value",
            "//tests/testlib/pytest_helpers",
        ],
        "//:gpl_repo": [],
    }),
)
