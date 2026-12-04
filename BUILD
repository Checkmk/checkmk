load("@aspect_bazel_lib//lib:copy_to_directory.bzl", "copy_to_directory")
load("@aspect_rules_js//js:defs.bzl", "js_library")
load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@bazel_skylib//lib:selects.bzl", "selects")
load("@bazel_skylib//rules:common_settings.bzl", "bool_flag", "string_flag")
load("@bazel_skylib//rules:write_file.bzl", "write_file")
load("@cmk_requirements//:requirements.bzl", "all_whl_requirements", "requirement")
load("@gazelle//:def.bzl", "gazelle")
load("@hedron_compile_commands//:refresh_compile_commands.bzl", "refresh_compile_commands")
load("@npm//:defs.bzl", "npm_link_all_packages")
load("@protobuf//:protobuf_version.bzl", "PROTOBUF_PYTHON_VERSION")
load("@repo_license//:license.bzl", "REPO_LICENSE")
load("@rules_multirun//:defs.bzl", "multirun")
load("@rules_uv//uv:pip.bzl", "pip_compile")
load("@rules_uv//uv:venv.bzl", "create_venv")
load("//:bazel_variables.bzl", "PYPI_PROXY_INDEX_URL", "UV_PIP_COMPILE_ARGS")
load("//bazel/rules:deploy.bzl", "CLOUD_WHEELS", "COMMUNITY_WHEELS", "PRO_WHEELS", "ULTIMATEMT_WHEELS", "ULTIMATE_WHEELS", "deploy_python", "deploy_python_drift_test")
load("//bazel/rules:proto.bzl", "proto_library_as")
load("//bazel/rules:requirements.bzl", "compile_requirements_in")
load("//bazel/tools:mypy_version.bzl", "MYPY_VERSION")

exports_files(
    [
        ".cargo/config.toml",
        ".clang-tidy",
        ".clippy.toml",
        ".npmrc",
        ".prettierignore",
        ".shellcheckrc",
        ".stylelintignore",
        ".stylelintrc.mjs",
        "AUTHORS",
        "COPYING",
        "Cargo.lock",
        "Cargo.toml",
        "constraints.txt",
        "defines.make",
        "host.Cargo.lock.bazel",
        "module_layers.toml",
        "mypy.ini",
        "mypy-gpl.ini",
        "package_versions.bzl",
        "pnpm-lock.yaml",
        "pyproject.toml",
        "requirements.txt",
        "ruff.toml",
        "runtime-requirements.txt",
        "site.Cargo.lock.bazel",
        "PSScriptAnalyzerSettings.psd1",
    ],
    visibility = ["//:__subpackages__"],
)

py_library(
    name = "pyproject-toml",
    data = ["pyproject.toml"],
    visibility = ["//:__subpackages__"],
    # Marshmallow is required for the pytest filter.
    deps = [requirement("marshmallow")],
)

js_library(
    name = "stylelintrc",
    srcs = [
        ".stylelintignore",
        ".stylelintrc.mjs",
    ],
    visibility = ["//:__subpackages__"],
    deps = [
        "//:node_modules/postcss-html",
        "//:node_modules/stylelint-config-standard",
        "//packages/cmk-frontend-vue:stylelint_plugin",
    ],
)

filegroup(
    name = "buildifier_config",
    srcs = [".buildifier.json"],
    visibility = ["//visibility:public"],
)

# For editors and plain `prettier` runs only; Bazel uses bazel/tools/prettier.config.cjs.
filegroup(
    name = "prettier_config",
    srcs = ["prettier.config.cjs"],
)

npm_link_all_packages(name = "node_modules")

copy_to_directory(
    name = "werks_group",
    srcs = [
        "defines.make",
        "//.werks",
        "//.werks:werks_config",
        "//.werks:werks_first_free",
    ],
    out = "werks_dir",
    replace_prefixes = {".werks": "werks"},
    visibility = ["//:__subpackages__"],
)

string_flag(
    name = "repo_license",
    build_setting_default = REPO_LICENSE,
    visibility = ["//visibility:public"],
)

bool_flag(
    name = "use_faked_artifacts",
    build_setting_default = False,
    visibility = ["//visibility:public"],
)

config_setting(
    name = "use_fake_artifacts_enabled",
    flag_values = {":use_faked_artifacts": "True"},
    visibility = ["//visibility:public"],
)

bool_flag(
    name = "skip_package_compression",
    build_setting_default = False,
    visibility = ["//visibility:public"],
)

config_setting(
    name = "skip_package_compression_enabled",
    flag_values = {":skip_package_compression": "True"},
    visibility = ["//visibility:public"],
)

# The PyPI index for pip calls in genrules, as $(PIP_INDEX_URL). CI sets the
# Nexus PyPI proxy (see bazel/rc/ci.rc), which is not reachable from outside the
# company network.
string_flag(
    name = "pip_index_url",
    build_setting_default = "https://pypi.org/simple",
    make_variable = "PIP_INDEX_URL",
    visibility = ["//visibility:public"],
)

config_setting(
    name = "pypi_proxy_enabled",
    flag_values = {":pip_index_url": PYPI_PROXY_INDEX_URL},
    visibility = ["//:__subpackages__"],
)

# Mirrors the Jenkins DISABLE_CMK_DISTRO_PACKAGE_SIGNING job parameter: the
# check-mk-agent .rpm bundled in //agents:agents is only signed if
# --//bazel/rules:signing_key_file is set (see agents/BUILD). Release packages
# refuse to build without a key, unless signing is disabled with
# --//:disable_agent_package_signing=true or artifacts are faked.
bool_flag(
    name = "disable_agent_package_signing",
    build_setting_default = False,
    visibility = ["//visibility:public"],
)

config_setting(
    name = "agent_package_signing_disabled",
    flag_values = {":disable_agent_package_signing": "True"},
    visibility = ["//visibility:public"],
)

# //agents:agents bundles the unsigned .rpm if signing is disabled, artifacts
# are faked, or no signing key is configured. The latter keeps everything
# that merely analyses or tests the agent packages (SBOM, license checks,
# ...) usable without a key. Release packages are guarded separately, see
# :agent_package_signing_missing.
selects.config_setting_group(
    name = "agent_package_signing_effectively_disabled",
    match_any = [
        ":agent_package_signing_disabled",
        ":use_fake_artifacts_enabled",
        "//bazel/rules:signing_key_file_unset",
    ],
    visibility = ["//visibility:public"],
)

# Neither is signing disabled nor are artifacts faked.
config_setting(
    name = "agent_package_signing_required",
    flag_values = {
        ":disable_agent_package_signing": "False",
        ":use_faked_artifacts": "False",
    },
)

# The unsigned agent .rpm is used although signing is required, e.g. because
# no signing key is configured. Release packages are incompatible then, so
# they never silently ship an unsigned .rpm. Derived from
# :agent_package_signing_effectively_disabled, so any further reason to fall
# back to the unsigned .rpm refuses release packages, too.
selects.config_setting_group(
    name = "agent_package_signing_missing",
    match_all = [
        ":agent_package_signing_effectively_disabled",
        ":agent_package_signing_required",
    ],
    visibility = ["//visibility:public"],
)

config_setting(
    name = "gpl_repo",
    flag_values = {":repo_license": "gpl"},
    visibility = ["//:__subpackages__"],
)

config_setting(
    # We really mean the license here, editions are handled differently!
    name = "gpl+nonfree_repo",
    flag_values = {":repo_license": "gpl+enterprise"},
    visibility = ["//:__subpackages__"],
)

bool_flag(
    name = "low_zstd_compression",
    build_setting_default = False,
    visibility = ["//visibility:public"],
)

config_setting(
    name = "low_zstd_compression_enabled",
    flag_values = {":low_zstd_compression": "True"},
    visibility = ["//visibility:public"],
)

# Generate `compile_commands.json` with `bazel run //:refresh_compile_commands`.
refresh_compile_commands(
    name = "refresh_compile_commands",
    exclude_external_sources = True,
    exclude_headers = "all",
    tags = [
        "manual",
        "no-mypy",
    ],
    targets = {
        # target: build-flags
        "//agents/wnx:check_mk_service-windows": "--platforms=//bazel/platforms:x86_64-windows-msvc",
        "//agents/wnx:watest-windows": "--platforms=//bazel/platforms:x86_64-windows-msvc",
        "//non-free/packages/cmc:all": "",
        "//packages/livestatus:all": "",
        "//packages/neb:all": "",
        "//packages/unixcat:all": "",
    },
)

write_file(
    name = "bazel-requirements-constraints",
    out = "bazel-requirements-constraints.txt",
    content = [
        "ruff==0.17.6",  # keep in sync with the multitool hub % RUFF_VERSION,
        "mypy==%s" % MYPY_VERSION,  # the same as the mypy aspect's lock
        "protobuf==%s" % PROTOBUF_PYTHON_VERSION,
    ],
)

compile_requirements_in(
    name = "requirements-in",
    constraints = [
        ":bazel-requirements-constraints.txt",
        "//:constraints.txt",
    ],
    requirements = [
        "//agents/plugins:dev-requirements.in",
        "//cmk:requirements.in",
        "//tests:dev-requirements.in",
        "//tests/system/redfish:dev-requirements.in",
        "//omd:dev-requirements.in",
        "//packages:python_requirements",
        "//packages:dev_python_requirements",
        "//scripts:requirements.in",
    ] + select({
        "@//:gpl+nonfree_repo": [
            "//non-free/packages:python_requirements",
            "//non-free/packages:dev_python_requirements",
        ],
        "@//:gpl_repo": [],
    }),
)

pip_compile(
    name = "requirements",
    args = UV_PIP_COMPILE_ARGS,
    requirements_in = ":requirements-in",
    requirements_txt = "@//:requirements.txt",
    tags = ["manual"],
    visibility = ["//visibility:public"],
)

compile_requirements_in(
    name = "community-requirements-in",
    constraints = [
        ":bazel-requirements-constraints.txt",
        ":requirements.txt",
        "//:constraints.txt",
    ],
    requirements = [
        "//scripts:requirements.in",
        "//cmk:requirements.in",
        "//tests:dev-requirements.in",
        "//packages:python_requirements",
        # create_venv installs the commands of the cmk-dev tools in every venv
        "//packages/cmk-dev:requirements.in",
    ],
)

pip_compile(
    name = "community_requirements",
    args = UV_PIP_COMPILE_ARGS,
    requirements_in = ":community-requirements-in",
    requirements_txt = ":community-requirements.txt",
    tags = ["manual"],
)

compile_requirements_in(
    name = "runtime-requirements-in",
    constraints = [
        ":bazel-requirements-constraints.txt",
        ":requirements.txt",
        "//:constraints.txt",
    ],
    requirements = [
        "//cmk:requirements.in",
        "//packages:python_requirements",
    ] + select({
        "@//:gpl+nonfree_repo": ["//non-free/packages:python_requirements"],
        "@//:gpl_repo": [],
    }),
)

pip_compile(
    name = "runtime_requirements",
    args = UV_PIP_COMPILE_ARGS,
    requirements_in = ":runtime-requirements-in",
    requirements_txt = ":runtime-requirements.txt",
    tags = ["manual"],
)

multirun(
    name = "lock_python_requirements",
    commands = [
        ":requirements",
        ":community_requirements",
        ":runtime_requirements",
        "//agents/modules/windows:windows_requirements",
        "//agents/modules/windows:windows_test_cab_requirements",
    ] + select({
        "@//:gpl+nonfree_repo": ["//omd/non-free/relay:requirements"],
        "@//:gpl_repo": [],
    }),
    # Running in a single threaded mode allows consecutive `uv` invocations to benefit
    # from the `uv` cache from the first run.
    jobs = 1,
)

test_suite(
    name = "py_requirements_test_nonfree",
    tests = [
        ":community_requirements_test",
        ":requirements_test",
        ":runtime_requirements_test",
        "//agents/modules/windows:windows_requirements_test",
        "//agents/modules/windows:windows_test_cab_requirements_test",
        "//bazel/tools:mypy_requirements_test",
    ],
)

test_suite(
    name = "py_requirements_test_gpl",
    tests = [
        ":community_requirements_test",
        "//agents/modules/windows:windows_requirements_test",
        "//agents/modules/windows:windows_test_cab_requirements_test",
        "//bazel/tools:mypy_requirements_test",
    ],
)

write_file(
    # WHY?
    # * when creating a venv with bazel, we need to have everything sandbox-ed in bazel
    # * however we still want to use the packages somehow editable
    # * this is also important for the editors:
    #   changing signatures in package B which are consumed by package A must be picked up by e.g. mypy
    name = "sitecustomize",
    out = "sitecustomize.py",
    content = [
        "from pathlib import Path",
        "import sys",
        "",
        "repo_path = Path(__file__, '../../../../../').resolve()",
        "sys.path.insert(0, str(repo_path))",
        "",
        "def add_packages(from_path: Path) -> None:",
        "    sys.path = [",
        "        str(p)",
        "        for p in sorted(from_path.glob('packages/*'))",
        "        if p.joinpath('cmk').is_dir()",
        "    ] + sys.path",
        "",
        "add_packages(repo_path)",
        "# cmk-dev's flat modules, at the end: its tests/ must not hide the repo's",
        "sys.path.append(str(repo_path.joinpath('packages/cmk-dev')))",
    ] + select({
        "@//:gpl+nonfree_repo": [
            "add_packages(repo_path.joinpath('non-free'))",
            # needed for composition tests: they want to 'import cmk_update_agent' via the .venv
            "sys.path.insert(0, str(repo_path.joinpath('non-free/packages/cmk-update-agent')))",
        ],
        "@//:gpl_repo": [],
    }),
)

create_venv(
    name = "create_venv",
    destination_folder = ".venv",
    # uv and therefore rules_uv would prefer clang over gcc, see:
    # https://github.com/astral-sh/uv/issues/8036
    # https://github.com/bazel-contrib/rules_uv/issues/163
    # We use gcc for compiling c extensions though
    env = {"CC": "gcc"},
    # Install only the wheels Bazel already fetched for @cmk_requirements (through the
    # bazel-registry mirror and the repository cache), so building the venv never
    # reaches pypi.org, whose outages from CI would otherwise fail the venv.
    find_links = all_whl_requirements,
    requirements_txt = select({
        "@//:gpl+nonfree_repo": ":requirements.txt",
        "@//:gpl_repo": ":community-requirements.txt",
    }),
    site_packages_extra_files = [":sitecustomize.py"],
    uv_args = [
        "--no-index",
        # The lock pins sdist hashes for the few sdist-only packages, which the wheels
        # rules_python built from them cannot match. Bazel already verified every
        # download against the lock.
        "--no-verify-hashes",
    ],
    whls = [
        "@rrdtool//:rrdtool_python_wheel",
        "//packages/cmk-shared-typing:wheel",
        "//packages/cmk-profiling:shared_typing_wheel",
        "//packages/cmk-werks:wheel_entrypoint_only",
        "//packages/cmk-mkp-tool:wheel_entrypoint_only",
        "//packages/cmk-crash:wheel_entrypoint_only",
        "//packages/cmk-dev:wheel_entrypoint_only",
    ] + select({
        "@//:gpl+nonfree_repo": [
            "//non-free/packages/cmc-protocols:wheel",
            "//non-free/packages/cmk-ai-control-plane:shared_typing_wheel",
        ],
        "@//:gpl_repo": [],
    }),
)

write_file(
    name = "empty_proto",
    out = "empty_proto.proto",
    content = ['syntax = "proto2";'],
)

proto_library_as(
    name = "cycletime_proto",
    as_proto = "cmc_proto/cycletime.proto",
    proto = select({
        "@//:gpl+nonfree_repo": "//non-free/packages/cmc-protocols/protocols:cmc_config/cycletime.proto",
        "@//:gpl_repo": ":empty_proto",
    }),
    visibility = ["//visibility:public"],
)

proto_library_as(
    name = "helper_mode_proto",
    as_proto = "cmc_proto/helper_mode.proto",
    proto = select({
        "@//:gpl+nonfree_repo": "//non-free/packages/cmc-protocols/protocols:cmc_config/helper_mode.proto",
        "@//:gpl_repo": ":empty_proto",
    }),
    visibility = ["//visibility:public"],
)

proto_library_as(
    name = "config_proto",
    as_proto = "cmc_proto/config.proto",
    proto = select({
        "@//:gpl+nonfree_repo": "//non-free/packages/cmc-protocols/protocols:cmc_config/config.proto",
        "@//:gpl_repo": ":empty_proto",
    }),
    visibility = ["//visibility:public"],
    deps = [
        ":cycletime_proto",
        ":helper_mode_proto",
        "@protobuf//:duration_proto",
        "@protobuf//:timestamp_proto",
    ],
)

proto_library_as(
    name = "state_proto",
    as_proto = "cmc_proto/state.proto",
    proto = select({
        "@//:gpl+nonfree_repo": "//non-free/packages/cmc-protocols/protocols:cmc_config/state.proto",
        "@//:gpl_repo": ":empty_proto",
    }),
    visibility = ["//visibility:public"],
    deps = [
        ":cycletime_proto",
        "@protobuf//:duration_proto",
        "@protobuf//:timestamp_proto",
    ],
)

gazelle(
    name = "gazelle-update-repos",
    args = [
        "-from_file=non-free/packages/otel-collector/go.mod",
    ],
    command = "update-repos",
)

gazelle(
    name = "gazelle",
)

sh_library(
    name = "root_sh",
    srcs = [
        "buildscripts/infrastructure/build-nodes/agent-builder/build-image-32.sh",
        "buildscripts/infrastructure/build-nodes/agent-builder/build-image-64.sh",
        "buildscripts/infrastructure/build-nodes/agent-builder/build-image-windows.sh",
        "buildscripts/infrastructure/build-nodes/scripts/checksums",
        "buildscripts/infrastructure/build-nodes/scripts/install-aws-cli.sh",
        "buildscripts/infrastructure/build-nodes/scripts/install-bazel.sh",
        "buildscripts/infrastructure/build-nodes/scripts/install-cmake.sh",
        "buildscripts/infrastructure/build-nodes/scripts/install-cmk-dependencies.sh",
        "buildscripts/infrastructure/build-nodes/scripts/install-development.sh",
        "buildscripts/infrastructure/build-nodes/scripts/install-docker.sh",
        "buildscripts/infrastructure/build-nodes/scripts/install-gdb.sh",
        "buildscripts/infrastructure/build-nodes/scripts/install-gnu-toolchain.sh",
        "buildscripts/infrastructure/build-nodes/scripts/install-lz4-parallel.sh",
        "buildscripts/infrastructure/build-nodes/scripts/install-make-dist-deps.sh",
        "buildscripts/infrastructure/build-nodes/scripts/install-openssl.sh",
        "buildscripts/infrastructure/build-nodes/scripts/install-packer.sh",
        "buildscripts/infrastructure/build-nodes/scripts/install-patchelf.sh",
        "buildscripts/infrastructure/build-nodes/scripts/install-protobuf-cpp.sh",
        "buildscripts/infrastructure/build-nodes/scripts/install-pyenv.sh",
        "buildscripts/infrastructure/build-nodes/scripts/install-python.sh",
        "buildscripts/infrastructure/build-nodes/scripts/install-valgrind.sh",
        "buildscripts/infrastructure/build-nodes/system-test-image/stage-venv.sh",
        "defines/dev-images/entrypoint.sh",
        "defines/dev-images/populate-build-context.sh",
        "defines/dev-images/reference-image-id",
        "docker_image/docker-entrypoint.sh",
        "packer/example_build.sh",
        ":build_lib_sh",
        "//third_party:asio/create-archive",
        "//third_party:fmt/create-archive",
        "//third_party:googletest/create-archive",
        "//third_party:openhardwaremonitor/create-archive",
        "//third_party:re2/create-archive",
        "//third_party:rrdtool/create-archive",
        "//third_party:simpleini/create-archive",
        "//third_party:yaml-cpp/create-archive",
    ],
    visibility = ["//visibility:public"],
)

sh_library(
    name = "build_lib_sh",
    srcs = [
        "buildscripts/infrastructure/build-nodes/scripts/build_lib.sh",
    ],
    visibility = ["//visibility:public"],
)

js_library(
    name = "eslintrc",
    srcs = ["eslint.config.mjs"],
    visibility = ["//:__subpackages__"],
    deps = [
        ":node_modules/@eslint/js",
        ":node_modules/@typescript-eslint/parser",
        ":node_modules/@vue/eslint-config-prettier",
        ":node_modules/@vue/eslint-config-typescript",
        ":node_modules/eslint-plugin-vue",
        ":node_modules/typescript-eslint",
        # TODO CMK-33211: Root-level eslint.config.mjs dynamically imports package configs via
        # fs.readdirSync, which means we need to make this dependency explicit for the sandbox
        "//packages/cmk-frontend:eslintrc",
        "//packages/cmk-frontend-vue:eslintrc",
        "//packages/cmk-profiling:eslintrc",
        "//packages/cmk-ui-library:eslintrc",
    ] + select({
        "@//:gpl+nonfree_repo": ["//non-free/packages/cmk-support-service-webapp:eslintrc"],
        "@//:gpl_repo": [],
    }),
)

alias(
    name = "format",
    actual = "//bazel/tools/format",
    visibility = ["//visibility:public"],
)

alias(
    name = "format.check",
    actual = "//bazel/tools/format:check",
)

alias(
    name = "lint",
    actual = "//bazel/tools/delta:lint",
    visibility = ["//visibility:public"],
)

alias(
    name = "lint.check",
    actual = "//bazel/tools/delta:lint.check",
)

alias(
    name = "buildifier",
    actual = "//bazel/tools:buildifier",
)

alias(
    name = "buildifier.check",
    actual = "//bazel/tools:buildifier.check",
)

EDITION_WHEELS = select({
    "@cmk//edition:cloud": CLOUD_WHEELS,
    "@cmk//edition:community": COMMUNITY_WHEELS,
    "@cmk//edition:pro": PRO_WHEELS,
    "@cmk//edition:ultimate": ULTIMATE_WHEELS,
    "@cmk//edition:ultimatemt": ULTIMATEMT_WHEELS,
})

deploy_python(
    name = "deploy-python",
    whls = EDITION_WHEELS,
)

deploy_python_drift_test(
    name = "deploy-python-drift-test",
    product = "//omd:deps_packages_base",
    tags = ["no-remote-cache"],
    whls = EDITION_WHEELS,
)
