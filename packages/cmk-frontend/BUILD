load("@aspect_bazel_lib//lib:copy_file.bzl", "copy_file")
load("@aspect_bazel_lib//lib:copy_to_bin.bzl", "copy_to_bin")
load("@aspect_bazel_lib//lib:copy_to_directory.bzl", "copy_to_directory")
load("@aspect_rules_js//js:defs.bzl", "js_library")
load("@aspect_rules_ts//ts:defs.bzl", "ts_project")
load("@aspect_rules_webpack//webpack:defs.bzl", "webpack_bundle")
load("@bazel_skylib//rules:build_test.bzl", "build_test")
load("@npm//:defs.bzl", "npm_link_all_packages")
load("@npm//packages/cmk-frontend:jest-cli/package_json.bzl", jest_cli_bin = "bin")
load("@npm//packages/cmk-frontend:webpack-cli/package_json.bzl", webpack_cli_bin = "bin")
load("@rules_pkg//pkg:mappings.bzl", "pkg_files")
load("@rules_python//python:py_test.bzl", "py_test")
load("//bazel/rules:css_library.bzl", "css_library")
load("//bazel/rules:dependency_info.bzl", "dependency_info")
load("//bazel/rules:link_shared_typing.bzl", "link_shared_typing")
load("//bazel/rules:pkg.bzl", "pkg_tar")

exports_files(["package.json"])

npm_link_all_packages(name = "node_modules")

link_shared_typing()

# The import resolver needs the path aliases, but ts_project already writes
# tsconfig.json to this package's bin directory, so lint gets it under its own
# name rather than a second copy of the same output.
copy_file(
    name = "eslint_tsconfig",
    src = "tsconfig.json",
    out = "tsconfig.eslint.json",
)

js_library(
    name = "eslintrc",
    srcs = [
        # import-x/no-unused-modules enumerates the sources itself and insists on
        # an eslintrc next to them, see eslint.config.mjs.
        ".eslintrc.json",
        "eslint.config.mjs",
        "package.json",
        ":eslint_tsconfig",
    ],
    tags = ["no-lint"],
    visibility = ["//visibility:public"],
    deps = [
        ":node_modules/eslint-import-resolver-typescript",
        ":node_modules/eslint-plugin-import-x",
        ":node_modules/eslint-plugin-no-unsanitized",
    ],
)

dependency_info(
    name = "redoc_dependency_info",
    package_name = "redoc",
    license_kind = "@package_metadata//licenses/spdx:MIT",
    license_text = "src/openapi/redoc.standalone.js.LICENSE.txt",
    purl_namespace = None,
    purl_type = "npm",
    version = "2.5.3",
)

copy_to_bin(
    name = "redoc",
    srcs = [
        "src/openapi/redoc.standalone.js",
        "src/openapi/redoc.standalone.js.LICENSE.txt",
    ],
    package_metadata = [":redoc_dependency_info"],
)

copy_to_directory(
    name = "swagger-ui-dist",
    srcs = [":node_modules/swagger-ui-dist/dir"],
    out = "swagger-ui-dist",
    exclude_srcs_patterns = [
        "README.md",
        "absolute-path.js",
        "index.html",
        "index.js",
        "package.json",
        "swagger-initializer.js",
    ],
    root_paths = ["node_modules/.aspect_rules_js/swagger-ui-dist@*/node_modules/swagger-ui-dist"],
)

copy_to_directory(
    name = "swagger-ui",
    srcs = [
        "src/swagger-ui/index.html",
        "src/swagger-ui/swagger-initializer.js",
        ":swagger-ui-dist",
    ],
    out = "src/openapi/swagger-ui",
    root_paths = [
        "packages/cmk-frontend/src/swagger-ui",
        "packages/cmk-frontend/swagger-ui-dist",
    ],
)

dependency_info(
    name = "colorpicker_dependency_info",
    package_name = "FlexiColorPicker",
    license_kind = "@package_metadata//licenses/spdx:MIT",
    purl_namespace = "DavidDurman",
    purl_type = "github",
    version = "ec614a74e808a39b51a9f6883476aad6e77066f8",
)

copy_to_bin(
    name = "colorpicker",
    srcs = ["src/js/modules/colorpicker.js"],
    package_metadata = [":colorpicker_dependency_info"],
)

SRCS = glob(
    [
        # TODO: tsconfig.json is missing
        "src/css/*",  # just for the directory
        "src/js/**/*.js",
        "src/js/**/*.ts",
        "src/openapi/**/*.*",
        "src/sounds/**/*.*",
        "src/themes/**/*.*",
    ],
    exclude = [
        "src/js/modules/colorpicker.js",
        "src/openapi/redoc.standalone.js",
        "src/openapi/redoc.standalone.js.LICENSE.txt",
    ],
) + [
    ":colorpicker",
    ":redoc",
    ":swagger-ui",
    "//packages/cmk-frontend/src/images:nuvola-icons",
    "//packages/cmk-frontend/src/jquery",
    "//packages/cmk-ui-library:theme_images",
]

BUILD_DEPS = [
    ":node_modules/@babel",
    ":node_modules/@yaireo",
    ":node_modules/@zxcvbn-ts",
    ":node_modules/@types",
    ":node_modules/@jest",
    ":node_modules/babel-loader",
    ":node_modules/core-js",
    ":node_modules/crossfilter2",
    ":node_modules/css-loader",
    ":node_modules/d3",
    ":node_modules/d3-flextree",
    ":node_modules/d3-sankey",
    ":node_modules/element-closest-polyfill",
    ":node_modules/extract-loader",
    ":node_modules/file-loader",
    ":node_modules/filemanager-webpack-plugin",
    ":node_modules/jquery",
    ":node_modules/qrcode",
    ":node_modules/sass-loader",
    ":node_modules/script-loader",
    ":node_modules/select2",
    ":node_modules/sweetalert2",
    ":node_modules/terser-webpack-plugin",
    ":node_modules/webpack-remove-empty-scripts",
]

webpack_bundle(
    name = "dist",
    srcs = SRCS,
    chdir = package_name(),
    node_modules = ":node_modules",
    output_dir = True,
    # TODO: This is only done for the theme.css and icons.
    # cmk-frontend-vue should not access files that belong to cmk-frontend
    visibility = [
        "//packages/cmk-frontend-vue:__pkg__",
    ],
    webpack_config = ":webpack.config.js",
    deps = BUILD_DEPS,
)

webpack_cli_bin.webpack_cli_binary(
    name = "dist-watch",
    args = [
        "--mode=development",
        "--watch",
    ],
    chdir = package_name(),
    data = SRCS + BUILD_DEPS + [
        "webpack.config.js",
        ":dist",
    ],
)

css_library(
    name = "themes_css",
    srcs = glob(["src/themes/**/*.scss"]),
)

py_test(
    name = "scss_content",
    srcs = ["tests/test_scss_content.py"],
    data = [":themes_css"],
    main = "tests/test_scss_content.py",
)

ts_project(
    name = "cmk-frontend-ts",
    srcs = glob(["src/js/**/*.ts"]),
    no_emit = True,
    transpiler = "tsc",
    visibility = ["//packages:__subpackages__"],
    # Neither of these is in BUILD_DEPS. The sources import only types from
    # cmk-shared-typing, which babel erases, so the bundle never needs it; a value
    # import would have to go into BUILD_DEPS. "bundler" module resolution reports
    # unresolvable side-effect imports, which the previous "node10" resolution
    # silently ignored, and only the tests import fake-indexeddb.
    deps = BUILD_DEPS + [
        ":node_modules/cmk-shared-typing-bzl",
        ":node_modules/fake-indexeddb",
    ],
)

jest_cli_bin.jest_test(
    name = "jest",
    timeout = "short",
    args = [
        "--ci",
        "--config=jest.config.json",
    ],
    chdir = package_name(),
    data = glob([
        "src/js/**/*.js",
        "src/js/**/*.ts",
    ]) + BUILD_DEPS + [
        "jest.config.json",
        "tsconfig.json",
        ":node_modules/fake-indexeddb",
        ":node_modules/jest-environment-jsdom",
        ":node_modules/mutation-observer",
        ":node_modules/ts-jest",
        ":node_modules/typescript",
        "//packages/cmk-frontend/src/jquery",
    ],
)

build_test(
    name = "build_test",
    targets = [":dist"],
)

pkg_files(
    name = "frontend_dist_pkg",
    srcs = [":dist"],
    prefix = "share/check_mk/web/htdocs",
    strip_prefix = "dist",
)

pkg_tar(
    name = "cmk-frontend",
    srcs = [":frontend_dist_pkg"],
    stamp = 1,
    visibility = ["//omd:__pkg__"],
)

alias(
    name = "format",
    actual = "//bazel/tools/format",
)

alias(
    name = "format.check",
    actual = "//bazel/tools/format:check",
)

sh_library(
    name = "helpers",
    srcs = [
        "run",
    ],
)
