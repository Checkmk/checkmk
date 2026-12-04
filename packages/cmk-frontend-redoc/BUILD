load("@aspect_bazel_lib//lib:copy_to_directory.bzl", "copy_to_directory")
load("@aspect_rules_webpack//webpack:defs.bzl", "webpack_bundle")
load("@bazel_skylib//rules:build_test.bzl", "build_test")
load("@npm//:defs.bzl", "npm_link_all_packages")
load("//bazel/rules:dependency_info.bzl", "dependency_info")

npm_link_all_packages(name = "node_modules")

dependency_info(
    name = "redoc_dependency_info",
    package_name = "redoc",
    license_kind = "@package_metadata//licenses/spdx:MIT",
    license_text = "@redoc//:LICENSE",
    purl_namespace = "Redocly",
    purl_type = "github",
    version = "v2.5.3",
)

copy_to_directory(
    name = "redoc_src",
    srcs = ["@redoc//:srcs"],
    out = "redoc",
    include_external_repositories = ["*redoc"],
    package_metadata = [":redoc_dependency_info"],
    root_paths = ["."],
)

webpack_bundle(
    name = "redoc",
    srcs = [":redoc_src"],
    chdir = package_name(),
    configure_devtool = False,
    entry_point = "src/index.ts",
    node_modules = ":node_modules",
    visibility = ["//packages/cmk-frontend:__pkg__"],
    webpack_config = ":webpack.config.js",
    deps = [":node_modules"],
)

build_test(
    name = "build_test",
    targets = [":redoc"],
)
