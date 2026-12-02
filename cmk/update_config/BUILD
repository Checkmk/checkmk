load("@aspect_rules_py//py:defs.bzl", "py_binary", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")
load("@rules_pkg//pkg:mappings.bzl", "pkg_attributes", "pkg_files")

# Only for static analysis.
py_binary(
    name = "cmk-update-config",
    srcs = ["cmk-update-config.py"],
    main = "cmk-update-config.py",
    visibility = ["//cmk:__pkg__"],
    deps = [":update_config"],
)

pkg_files(
    name = "cmk-update-config-pkg",
    srcs = ["cmk-update-config.py"],
    attributes = pkg_attributes(
        mode = "0755",
    ),
    prefix = "bin",
    renames = {"cmk-update-config.py": "cmk-update-config"},
    visibility = [
        "//omd:__pkg__",
    ],
)

py_library(
    name = "update_config",
    srcs = glob(
        include = ["**/*.py"],
        exclude = [
            "**/community/**",
            "**/nonfree/**",
            "cmk-update-config.py",
        ],
    ),
    imports = ["../.."],
    # TODO: factor out an API such that packages only have to depend on that.
    # restrict visibility for the rest.
    visibility = ["//visibility:public"],
    deps = [
        "//cmk/base/config",
        "//cmk/config",
        "//cmk/gui:app",
        "//cmk/gui:auth_core",
        "//cmk/gui:config",
        "//cmk/gui:core_toolkit",
        "//cmk/gui:page_toolkit",
        "//cmk/gui:request_globals",
        "//cmk/gui:session_context",
        "//cmk/gui/dashboard",
        "//cmk/gui/form_specs",
        "//cmk/gui/job_scheduler",
        "//cmk/gui/pagetypes",
        "//cmk/gui/rule_specs:loader",
        "//cmk/gui/rule_specs:types",
        "//cmk/gui/search:index",
        "//cmk/gui/userdb",
        "//cmk/gui/utils:middle",
        "//cmk/gui/visuals",
        "//cmk/gui/watolib",
        "//cmk/gui/watolib:config_infra",
        "//cmk/gui/watolib:groups_io",
        "//cmk/plugins",
        "//cmk/utils",
        "//cmk/utils:paths",
        "//cmk/utils:redis",
        "//cmk/validate_config",
        "//packages/cmk-backup:gui",
        "//packages/cmk-backup:utils",
        "//packages/cmk-ccc:exceptions",
        "//packages/cmk-ccc:hostaddress",
        "//packages/cmk-ccc:log",
        "//packages/cmk-ccc:plugin-registry",
        "//packages/cmk-ccc:regex",
        "//packages/cmk-ccc:site",
        "//packages/cmk-ccc:store",
        "//packages/cmk-ccc:tty",
        "//packages/cmk-ccc:user",
        "//packages/cmk-ccc:version",
        "//packages/cmk-check-engine/cmk/checkengine/discovery",
        "//packages/cmk-check-engine/cmk/checkengine/plugin_backend",
        "//packages/cmk-check-engine/cmk/checkengine/plugins",
        "//packages/cmk-ec",
        "//packages/cmk-flags:gui",
        "//packages/cmk-inventory:transformation",
        "//packages/cmk-maps:migration",
        "//packages/cmk-mkp-tool",
        "//packages/cmk-plugin-apis:agent_based",
        "//packages/cmk-plugin-apis:discover_plugins",
        "//packages/cmk-plugin-apis:graphing",
        "//packages/cmk-plugin-apis:password_store",
        "//packages/cmk-plugin-apis:rulesets",
        "//packages/cmk-plugin-apis:server_side_programs",
        "//packages/cmk-plugin-apis:update_config",
        "//packages/cmk-schema-manager",
        "//packages/cmk-web/cmk/web/utils",
        "//packages/cmk-werks:core",
        "//packages/cmk-werks:flavor_cmk",
        "//packages/cmk-werks:site",
        "//packages/cmk-wsgi",
        requirement("cryptography"),
    ],
)
