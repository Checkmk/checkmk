load("@aspect_rules_js//js:defs.bzl", "js_binary", "js_library", "js_run_binary", "js_run_devserver")
load("@aspect_rules_js//npm:defs.bzl", "npm_link_package", "npm_package")
load("@bazel_skylib//rules:build_test.bzl", "build_test")
load("@bazel_skylib//rules:copy_file.bzl", "copy_file")
load("@bazel_skylib//rules:write_file.bzl", "write_file")
load("@npm//:defs.bzl", "npm_link_all_packages")
load("@npm//:vitest/package_json.bzl", vitest_bin = "bin")
load("@npm//:vue-tsc/package_json.bzl", vue_tsc_bin = "bin")
load("@npm//:vue3-gettext/package_json.bzl", vue_gettext_bin = "bin")
load("@npm//packages/cmk-frontend-vue:vite/package_json.bzl", vite_bin = "bin")
load("@rules_pkg//pkg:mappings.bzl", "pkg_files")
load("//bazel/rules:css_library.bzl", "css_library")
load("//bazel/rules:git_hash_file.bzl", "git_hash_file")
load("//bazel/rules:link_shared_typing.bzl", "link_shared_typing")
load("//bazel/rules:pkg.bzl", "pkg_tar")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")
load("//bazel/rules:vitest_test.bzl", "vitest_test")
load("//bazel/rules:vue_library.bzl", "vue_library")

exports_files([
    "package.json",
    "scripts/stylelint-vue-bem-naming-convention.js",
])

js_library(
    name = "stylelint_plugin",
    srcs = ["scripts/stylelint-vue-bem-naming-convention.js"],
    visibility = ["//visibility:public"],
    deps = ["//:node_modules/stylelint"],
)

js_library(
    name = "eslintrc",
    srcs = [
        "eslint.config.mjs",
        "//:node_modules/eslint",
    ],
    tags = ["no-lint"],
    visibility = ["//visibility:public"],
    deps = [
        # Type-aware rules resolve the sources' cmk-ui-library/... imports via this link.
        ":node_modules/cmk-ui-library",
        ":vitest_isolated",
        "//packages/cmk-ui-library:eslintrc",
    ],
)

js_library(
    name = "vitest_isolated",
    srcs = ["vitest.isolated.json"],
)

npm_link_all_packages(name = "node_modules")

vue_gettext_bin.vue_gettext_extract_binary(
    name = "gettext-extract",
    chdir = package_name(),
)

vue_gettext_bin.vue_gettext_compile_binary(
    name = "gettext-compile",
    chdir = package_name(),
)

WEBLATE_PO_FILES = [
    "locale/de.po",
    "locale/es.po",
    "locale/fr.po",
    "locale/it.po",
    "locale/ja.po",
    "locale/nl.po",
    "locale/pt_PT.po",
    "locale/ro.po",
]

LOCALE_OUTS = [
    "src/assets/locale/de.json",
    "src/assets/locale/es.json",
    "src/assets/locale/fr.json",
    "src/assets/locale/it.json",
    "src/assets/locale/ja.json",
    "src/assets/locale/nl.json",
    "src/assets/locale/pt_PT.json",
    "src/assets/locale/ro.json",
]

filegroup(
    name = "tsconfig",
    srcs = [
        "tsconfig.app.json",
        "tsconfig.json",
        "tsconfig.node.json",
        "tsconfig.test.json",
        "tsconfig.ucl.json",
    ],
)

NONFREE = ["src/**/nonfree/**"]

css_library(
    name = "src_vue_styles",
    srcs = glob(
        ["src/**/*.vue"],
        exclude = NONFREE,
    ),
)

js_library(
    name = "src_vue",
    srcs = [
        ":src_vue_styles",
        ":tsconfig",
    ],
    deps = [
        ":src_ts",
        "//:node_modules/vue",
    ],
)

js_library(
    name = "src_ts",
    srcs = glob(
        ["src/**/*.ts"],
        exclude = NONFREE,
    ) + [":tsconfig"],
)

css_library(
    name = "src_css",
    srcs = glob(
        ["src/**/*.scss"],
        exclude = NONFREE,
    ),
)

css_library(
    name = "src_nonfree_vue_styles",
    srcs = glob(
        ["src/**/nonfree/**/*.vue"],
        allow_empty = True,
    ),
)

js_library(
    name = "src_nonfree_vue",
    srcs = [
        ":src_nonfree_vue_styles",
        ":tsconfig",
    ],
    deps = [
        ":src_ts",
        "//:node_modules/vue",
    ],
)

js_library(
    name = "src_nonfree",
    srcs = glob(
        [
            "src/**/nonfree/**/*.ts",
            "src/**/nonfree/**/*.css",
            "src/**/nonfree/**/*.scss",
        ],
        allow_empty = True,
    ) + [":tsconfig"],
    deps = [
        ":src_nonfree_vue",
        ":src_ts",
        "//:node_modules/vue",
    ],
)

BUNDLED_NONFREE = select({
    "@cmk//edition:community": [],
    "//conditions:default": [":src_nonfree"],
})

copy_file(
    name = "nav_sidebar_elements",
    src = select({
        "@cmk//edition:community": "src/navSidebarElements.community.ts",
        "//conditions:default": "src/nonfree/navSidebarElements.ts",
    }),
    out = "src/navSidebarElements.ts",
    allow_symlink = False,
)

copy_file(
    name = "nav_sidebar_snapins",
    src = select({
        "@cmk//edition:community": "src/navSidebarSnapins.community.ts",
        "//conditions:default": "src/nonfree/navSidebarSnapins.ts",
    }),
    out = "src/navSidebarSnapins.ts",
    allow_symlink = False,
)

copy_file(
    name = "main_elements",
    src = select({
        "@cmk//edition:community": "src/mainElements.community.ts",
        "//conditions:default": "src/nonfree/mainElements.ts",
    }),
    out = "src/mainElements.ts",
    allow_symlink = False,
)

css_library(
    name = "demo_vue_styles",
    srcs = glob(["ui-component-library/**/*.vue"]),
)

js_library(
    name = "demo_vue",
    srcs = [
        ":demo_vue_styles",
        ":tsconfig",
    ],
    deps = [
        ":demo_ts",
        "//:node_modules/vue",
    ],
)

css_library(
    name = "demo_css",
    srcs = glob(["ui-component-library/**/*.css"]),
)

js_library(
    name = "demo_ts",
    srcs = glob(["ui-component-library/**/*.ts"]) + [":tsconfig"],
)

js_run_binary(
    name = "extract_pot_file",
    srcs = [
        "gettext.config.js",
        ":node_modules/vue3-gettext",
        ":src_ts",
        ":src_vue",
        "//packages/cmk-profiling",
        "//packages/cmk-ui-library",
    ] + BUNDLED_NONFREE,
    outs = ["locale/messages.pot"],
    tool = ":gettext-extract",
    visibility = ["//locale:__pkg__"],
    # TODO: depends on non-hermetic gettext
)

genrule(
    name = "weblate_po_files",
    srcs = [
        "//locale:po_files",
        ":extract_pot_file",
    ],
    outs = WEBLATE_PO_FILES,
    cmd = """
        mkdir -p $(RULEDIR)/locale
        vue_pot_file=$(location :extract_pot_file)
        for po_file in $(locations //locale:po_files); do
            lang_code=$$(echo $$po_file | rev | cut -d'/' -f3 | rev)
            msgcomm $$po_file $$vue_pot_file $$po_file > $(RULEDIR)/locale/$$lang_code.po
        done
    """,
)

js_run_binary(
    name = "compile_i18n",
    srcs = [
        "gettext.config.js",
        ":node_modules/vue3-gettext",
    ] + WEBLATE_PO_FILES,
    outs = LOCALE_OUTS,
    tool = ":gettext-compile",
    visibility = ["//visibility:private"],
)

TEST_TOOLING = [
    "//:node_modules/@vue/test-utils",
    "//:node_modules/jsdom",
    "//:node_modules/vitest",
    "//:node_modules/vitest-fail-on-console",
    "//:node_modules/vue",
]

TOOLING = TEST_TOOLING + [
    "//:node_modules/@eslint/js",
    "//:node_modules/@typescript-eslint/parser",
    "//:node_modules/@vue/compiler-dom",
    "//:node_modules/@vue/eslint-config-prettier",
    "//:node_modules/@vue/eslint-config-typescript",
    "//:node_modules/@vue/server-renderer",
    "//:node_modules/eslint",
    "//:node_modules/eslint-plugin-vue",
    "//:node_modules/postcss-html",
    "//:node_modules/sass-embedded",
    "//:node_modules/stylelint",
    "//:node_modules/stylelint-config-standard",
    "//:node_modules/typescript-eslint",
    "//:node_modules/vue-tsc",
    "//:node_modules/vue3-gettext",
]

NPM_LINKS = [
    ":node_modules/@tanstack",
    ":node_modules/@testing-library",
    ":node_modules/@tsconfig",
    ":node_modules/@vitejs",
    ":node_modules/@internationalized",
    ":node_modules/@types",
    ":node_modules/acorn",
    ":node_modules/axios",
    ":node_modules/class-variance-authority",
    ":node_modules/cmk-ai-control-plane",
    ":node_modules/cmk-shared-typing-bzl",
    ":node_modules/d3-array",
    ":node_modules/d3-axis",
    ":node_modules/d3-drag",
    ":node_modules/d3-ease",
    ":node_modules/d3-force",
    ":node_modules/d3-hierarchy",
    ":node_modules/d3-interpolate",
    ":node_modules/d3-scale",
    ":node_modules/d3-selection",
    ":node_modules/d3-shape",
    ":node_modules/d3-time-format",
    ":node_modules/d3-transition",
    ":node_modules/d3-zoom",
    ":node_modules/grid-layout-plus",
    ":node_modules/leaflet",
    ":node_modules/marked",
    ":node_modules/msw",
    ":node_modules/openapi-fetch",
    ":node_modules/reka-ui",
    ":node_modules/rollup",
    ":node_modules/sanitize-html",
    ":node_modules/uuid",
    ":node_modules/vite",
    ":node_modules/vite-plugin-vue-devtools",
    ":node_modules/typescript",
    ":node_modules/vue-component-type-helpers",
    ":node_modules/vue-router",
]

VITE_SRCS = NPM_LINKS + [
    ":node_modules/cmk-ui-library",
    "//packages/cmk-ui-library:vitest_shared",
    "package.json",
    "vite.config.ts",
    ":vitest_isolated",
    ":demo_ts",
    ":demo_vue",
    ":demo_css",
    ":src_ts",
    ":src_vue",
    ":src_css",
    ":nav_sidebar_elements",
    ":nav_sidebar_snapins",
    ":main_elements",
] + glob([
    "ui-component-library/**/*.png",
    "ui-component-library/**/*.svg",
])

# The dev server serves no translations and falls back to English: compiling the
# catalogs re-extracts them from all sources, which takes seconds per rebuild.
DEV_SERVER_SRCS = VITE_SRCS + [
    ":node_modules/cmk-profiling",
    "//:eslintrc",
    "//packages/cmk-frontend:dist",
    "env.d.ts",
    "weaki18nString.d.ts",
    "scripts/stylelint-vue-bem-naming-convention.js",
    "ui-component-library/_ucl/vite-plugin-ucl-mcp.ts",
    "ui-component-library/_ucl/ucl-mcp-runtime.mjs",
    "index.html",
    "vite.config.ucl.ts",
    "ui-component-library/index.html",
] + glob(["ui-component-library/public/*"])

SRCS = DEV_SERVER_SRCS + LOCALE_OUTS

css_library(
    name = "test_vue_styles",
    srcs = glob(["tests/**/*.vue"]),
)

js_library(
    name = "test_vue",
    srcs = [
        ":test_vue_styles",
        ":tsconfig",
    ],
    deps = [
        ":src_ts",
        ":test_ts",
        "//:node_modules/vue",
    ],
)

js_library(
    name = "test_ts",
    srcs = glob(["tests/**/*.ts"]) + [":tsconfig"],
    deps = [
        "//packages/cmk-ui-library:vitest_msw",
        "//packages/cmk-ui-library:vitest_resize_observer",
        "//packages/cmk-ui-library:vitest_sanitize",
    ],
)

TYPE_CHECK_DEPS = TEST_TOOLING + NPM_LINKS + [
    ":node_modules/cmk-profiling",
    ":node_modules/cmk-ui-library",
]

# Code outside nonfree/ calls non-free REST endpoints, whose types a checkout
# without the non-free sources does not generate (CMK-41449).
TYPE_CHECK_COMPATIBLE_WITH = select({
    "@//:gpl+nonfree_repo": [],
    "@//:gpl_repo": ["@platforms//:incompatible"],
})

vue_library(
    name = "app",
    srcs = [
        "env.d.ts",
        ":main_elements",
        ":nav_sidebar_elements",
        ":nav_sidebar_snapins",
    ],
    target_compatible_with = TYPE_CHECK_COMPATIBLE_WITH,
    tsconfig = "tsconfig.app.json",
    deps = TYPE_CHECK_DEPS + [
        ":src_nonfree",
        ":src_ts",
        ":src_vue",
    ],
)

# Covers the same files as tsconfig.test.json but without the vitest and jest-dom
# ambient types, so a test global leaking into the demo app is still an error.
vue_library(
    name = "ucl",
    srcs = [
        "env.d.ts",
        "weaki18nString.d.ts",
        ":main_elements",
        ":nav_sidebar_elements",
        ":nav_sidebar_snapins",
    ],
    target_compatible_with = TYPE_CHECK_COMPATIBLE_WITH,
    tsconfig = "tsconfig.ucl.json",
    deps = TYPE_CHECK_DEPS + [
        ":demo_ts",
        ":demo_vue",
        ":src_nonfree",
        ":src_ts",
        ":src_vue",
    ],
)

vue_library(
    name = "tests",
    srcs = [
        "env.d.ts",
        "weaki18nString.d.ts",
        ":main_elements",
        ":nav_sidebar_elements",
        ":nav_sidebar_snapins",
    ],
    target_compatible_with = TYPE_CHECK_COMPATIBLE_WITH,
    tsconfig = "tsconfig.test.json",
    deps = TYPE_CHECK_DEPS + [
        ":demo_ts",
        ":demo_vue",
        ":src_nonfree",
        ":src_ts",
        ":src_vue",
        ":test_ts",
        ":test_vue",
    ],
)

TEST_DATA = TEST_TOOLING + VITE_SRCS + [
    ":src_nonfree",
    ":test_ts",
    ":test_vue",
    "//packages/cmk-ui-library:vitest_shared_setup",
]

link_shared_typing()

write_file(
    name = "ai_control_plane_typescript_stub_package_json",
    out = "ai_control_plane_typescript_stub/package.json",
    content = ['{"name": "cmk-ai-control-plane"}'],
)

npm_package(
    name = "ai_control_plane_typescript_stub",
    srcs = [":ai_control_plane_typescript_stub_package_json"],
    out = "ai_control_plane_typescript_stub_package",
    package = "cmk-ai-control-plane",
    root_paths = [package_name() + "/ai_control_plane_typescript_stub"],
)

alias(
    name = "ai_control_plane_typescript",
    actual = select({
        "@//:gpl+nonfree_repo": "//non-free/packages/cmk-ai-control-plane:typescript",
        "@//:gpl_repo": ":ai_control_plane_typescript_stub",
    }),
)

npm_link_package(
    name = "node_modules/cmk-ai-control-plane",
    src = ":ai_control_plane_typescript",
    package = "cmk-ai-control-plane",
)

vite_bin.vite(
    name = "dist",
    srcs = TOOLING + SRCS + BUNDLED_NONFREE,
    args = ["build"],
    chdir = package_name(),
    out_dirs = ["dist"],
)

# The next endpoints are used to build the "UI Component Library". This is not
# shipped with Checkmk but always built from the master branch and published on
# an internal webserver so UX and product can access it. Do not call those
# entrypoints in a general Checkmk build.

git_hash_file(
    name = "hash_file",
    out = "current-git-commit",
    tags = ["manual"],
)

genrule(
    name = "ucl_generate_env",
    srcs = [":hash_file"],
    outs = ["ui-component-library/.env"],
    cmd = """
        echo "VITE_BUILD_COMMIT=\\"$$(cat $(execpath hash_file))\\"" >> $@
    """,
    tags = ["manual"],
)

vite_bin.vite(
    name = "dist-ucl-hosted",
    srcs = TOOLING + SRCS + ["ucl_generate_env"],
    # The --base argument needs to match the hosting web server config
    # (e.g. http://localhost/ui-component-library/)
    args = [
        "build",
        "--config",
        "vite.config.ucl.ts",
        "--base",
        "/ui-component-library/",
    ],
    chdir = package_name(),
    out_dirs = ["ui-component-library/dist"],
    tags = ["manual"],
)

# "UI Component Library" end

vitest_test(
    name = "unit-test",
    timeout = "long",
    data = TEST_DATA,
    project = ":tests",
    shard_count = 8,
)

vue_tsc_bin.vue_tsc_test(
    name = "type-check-node",
    timeout = "short",
    args = [
        "-p",
        "tsconfig.node.json",
    ],
    chdir = package_name(),
    data = TOOLING + NPM_LINKS + [
        "package.json",
        "ui-component-library/_ucl/types/prop-def.ts",
        "ui-component-library/_ucl/vite-plugin-ucl-mcp.ts",
        ":tsconfig",
        ":vitest_isolated",
        "//packages/cmk-ui-library:vitest_shared",
    ] + glob(
        [
            "vite.config.*",
            "vitest.config.*",
            "cypress.config.*",
            "nightwatch.conf.*",
            "playwright.config.*",
        ],
        allow_empty = True,
    ),
    include_types = True,
)

vite_bin.vite_binary(name = "vite_server")

js_run_devserver(
    name = "vite",
    chdir = package_name(),
    data = TOOLING + DEV_SERVER_SRCS + BUNDLED_NONFREE,
    tool = ":vite_server",
)

# this rule exposes the `vitest` binary - for development purposes only
vitest_bin.vitest_binary(
    name = "vitest",
    chdir = package_name(),
    data = TEST_DATA,
)

alias(
    name = "format",
    actual = "//bazel/tools/format",
)

alias(
    name = "format.check",
    actual = "//bazel/tools/format:check",
)

pkg_files(
    name = "frontend_vue_dist_pkg",
    srcs = [":dist"],
    prefix = "share/check_mk/web/htdocs/cmk-frontend-vue",
    strip_prefix = "dist",
)

pkg_tar(
    name = "cmk-frontend-vue",
    srcs = [":frontend_vue_dist_pkg"],
    stamp = 1,
    visibility = ["//omd:__pkg__"],
)

genrule(
    name = "ucl-mcp-server-data",
    srcs = [":dist-ucl-hosted"],
    outs = ["ucl-components.json"],
    cmd = "cp $(execpath :dist-ucl-hosted)/api/ucl-components.json $(OUTS)",
    tags = ["manual"],
)

js_binary(
    name = "ucl-mcp-server",
    data = [":ucl-mcp-server-data"],
    entry_point = "ui-component-library/_ucl/ucl-mcp-runtime.mjs",
    tags = ["manual"],
)

py_cmk_test(
    name = "test-code-integrity",
    srcs = [
        "scripts/test_license_headers.py",
        "scripts/test_ucl_parity.py",
    ],
    data = glob(["**"]) + [
        "//packages/cmk-profiling:srcs",
        "//packages/cmk-ui-library:srcs",
    ],
)

build_test(
    name = "build_test",
    targets = [":dist"],
)

sh_library(
    name = "helpers",
    srcs = [
        "run",
    ],
)
