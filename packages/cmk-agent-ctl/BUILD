load("@bazel_skylib//rules:build_test.bzl", "build_test")
load("@host_crates//:defs.bzl", "aliases", "all_crate_deps")
load("@rules_pkg//pkg:mappings.bzl", "pkg_files")
load("@rules_rust//rust:defs.bzl", "rust_doc", "rust_library", "rust_test_suite")
load("//bazel/rules:file_from_flag.bzl", "file_from_flag")
load("//bazel/rules:pkg.bzl", "pkg_tar")
load("//bazel/rules:xcomp/qemu_test.bzl", "qemu_test")
load("//bazel/rules:xcomp/rust.bzl", "rust_binary", "rust_test")
load("//bazel/rules:xcomp/rust_wine_test.bzl", "rust_wine_test")
load("//bazel/testing:static_crt.bzl", "static_crt_test")
load("//doc/documentation:defs.bzl", "package_docs")
load("//omd/dependency_management:dependency_management.bzl", "rust_binaries_bill_of_materials")

package_docs(
    name = "docs",
    srcs = ["docs/arch-comp-agent-controller.puml"],
    index = "docs/arch-comp-agent-controller.rst",
    visibility = ["//doc/documentation:__pkg__"],
)

# The external (integration) tests, one crate each under tests/.
_EXTERNAL_TESTS = [
    "test_cli",
    "test_pull",
    "test_status",
    "test_update",
]

# Every Windows test binary, for both the Wine and the QEMU tier.
_WINDOWS_TEST_BINARIES = [":cmk-agent-ctl-lib-internal-windows"] + [
    ":%s-windows" % t
    for t in _EXTERNAL_TESTS
]

file_from_flag(
    name = "version.rs",
    out = "src/version.rs",
    content = ['pub const VERSION: &str = "{VERSION}";'],
    replace_labels = {"VERSION": "@cmk//version"},
    visibility = ["//visibility:private"],
)

rust_library(
    name = "cmk-agent-ctl-lib",
    srcs = [
        "src/agent_receiver_api.rs",
        "src/certs.rs",
        "src/certs/trusted_cas.rs",
        "src/cli.rs",
        "src/configuration.rs",
        "src/configuration/config.rs",
        "src/configuration/migrate.rs",
        "src/configuration/write_lock.rs",
        "src/constants.rs",
        "src/environment.rs",
        "src/lib.rs",
        "src/log_ext.rs",
        "src/log_file.rs",
        "src/mailslot_transport.rs",
        "src/misc.rs",
        "src/modes.rs",
        "src/modes/daemon.rs",
        "src/modes/delete_connection.rs",
        "src/modes/dump.rs",
        "src/modes/import_connection.rs",
        "src/modes/install_agent.rs",
        "src/modes/pull.rs",
        "src/modes/push.rs",
        "src/modes/registration.rs",
        "src/modes/renew_certificate.rs",
        "src/modes/status.rs",
        "src/modes/update.rs",
        "src/monitoring_data.rs",
        "src/monitoring_data/linux.rs",
        "src/monitoring_data/win.rs",
        "src/setup.rs",
        "src/site_spec.rs",
        "src/tls_server.rs",
        "src/types.rs",
        "src/updater.rs",
        "src/updater/backend.rs",
        "src/updater/connection.rs",
        "src/updater/install.rs",
        "src/updater/legacy_registration.rs",
        "src/updater/platform.rs",
        "src/updater/python_literal.rs",
        "src/updater/python_updater.rs",
        "src/updater/section.rs",
        "src/updater/source.rs",
        "src/updater/verification.rs",
        ":version.rs",  # invalidates the cache
    ],
    aliases = aliases(),
    crate_name = "cmk_agent_ctl",
    edition = "2021",
    proc_macro_deps = all_crate_deps(
        proc_macro = True,
    ),
    deps = all_crate_deps(),
)

rust_test(
    name = "cmk-agent-ctl-lib-internal",
    crate = ":cmk-agent-ctl-lib",
    deps = all_crate_deps() + [
        ":cmk-agent-ctl-lib",
        "@host_crates//:assert_cmd",
        "@host_crates//:lazy_static",
        "@host_crates//:predicates",
        "@host_crates//:tempfile",
        "@host_crates//:time",
    ],
)

# The lib tests compiled for Windows (cfg(windows) code paths: mailslot
# transport, monitoring_data/win, Windows setup). Not directly runnable
# on Linux; run under Wine by :cmk-agent-ctl-tests-wine and elevated in
# the QEMU guest by :cmk-agent-ctl-tests-qemu (see _WINDOWS_TEST_BINARIES).
rust_test(
    name = "cmk-agent-ctl-lib-internal-windows",
    crate = ":cmk-agent-ctl-lib",
    platform = "//bazel/platforms:x86_64-windows-msvc",
    tags = ["manual"],
    deps = all_crate_deps() + [
        ":cmk-agent-ctl-lib",
        "@host_crates//:assert_cmd",
        "@host_crates//:lazy_static",
        "@host_crates//:predicates",
        "@host_crates//:tempfile",
        "@host_crates//:time",
    ],
)

# The external (integration) tests compiled for Windows, spawning the
# cross-built controller. Run alongside the lib tests, like them.
[
    rust_test(
        name = "%s-windows" % t,
        srcs = ["tests/%s.rs" % t],
        crate_features = ["build_system_bazel"],
        crate_root = "tests/%s.rs" % t,
        data = [":cmk-agent-ctl-windows"],
        platform = "//bazel/platforms:x86_64-windows-msvc",
        tags = ["manual"],
        deps = all_crate_deps() + [
            ":cmk-agent-ctl-lib",
            ":cmk-agent-ctl-tests-common",
            "@host_crates//:assert_cmd",
            "@host_crates//:lazy_static",
            "@host_crates//:predicates",
            "@host_crates//:tempfile",
        ],
    )
    for t in _EXTERNAL_TESTS
]

# Runs the Windows test binaries (lib + external) under the pinned Wine,
# the Linux stand-in for `cargo test --target x86_64-pc-windows-msvc`.
# Wine has no elevated token, so the tests that need one skip themselves
# and pass; :cmk-agent-ctl-tests-qemu runs them. wine-skipped-tests.txt
# lists tests that fail under Wine.
rust_wine_test(
    name = "cmk-agent-ctl-tests-wine",
    binaries = _WINDOWS_TEST_BINARIES,
    data = [":cmk-agent-ctl-windows"],
    prepare = "wine-prepare.sh",
    prepare_args = ["$(rootpath :cmk-agent-ctl-windows)"],
    skip_file = "wine-skipped-tests.txt",
    tags = [
        # The tests bind loopback ports; concurrent instances collide.
        "exclusive",
    ],
)

pkg_files(
    name = "qemu_tests_controller",
    srcs = [":cmk-agent-ctl-windows"],
    prefix = "packages/cmk-agent-ctl",
    tags = ["manual"],
)

pkg_files(
    name = "qemu_tests_bin",
    testonly = True,
    srcs = _WINDOWS_TEST_BINARIES,
    tags = ["manual"],
)

# The guest's directory, the tests' cwd:
#   *.exe                                the test binaries
#   packages\cmk-agent-ctl\cmk-agent-ctl.exe  where common/mod.rs finds it
pkg_tar(
    name = "qemu_tests_stage",
    testonly = True,
    srcs = [
        ":qemu_tests_bin",
        ":qemu_tests_controller",
        "//bazel/tools/windows_vm:run_rust_tests",
    ],
    extension = "tar.gz",
    tags = ["manual"],
)

# The Wine complement inside the real-Windows QEMU VM: the
# elevation-guarded external tests self-skip under Wine and only run
# here, with a real elevated token.
qemu_test(
    name = "cmk-agent-ctl-tests-qemu",
    src = "cmk_agent_ctl_tests_qemu.py",
    stage = ":qemu_tests_stage",
)

rust_library(
    name = "cmk-agent-ctl-tests-common",
    testonly = 1,
    srcs = [
        "tests/common/agent/linux.rs",
        "tests/common/agent/mod.rs",
        "tests/common/agent/win.rs",
        "tests/common/certs.rs",
        "tests/common/mod.rs",
    ],
    crate_features = ["build_system_bazel"],
    crate_name = "common",
    crate_root = "tests/common/mod.rs",
    deps = all_crate_deps() + [
        ":cmk-agent-ctl-lib",
        "@host_crates//:assert_cmd",
        "@host_crates//:lazy_static",
        "@host_crates//:predicates",
        "@host_crates//:tempfile",
        "@host_crates//:time",
    ],
)

rust_test_suite(
    name = "cmk-agent-ctl-lib-external",
    srcs = ["tests/%s.rs" % t for t in _EXTERNAL_TESTS],
    crate_features = ["build_system_bazel"],
    env = {
        "CMK_AGENT_CTL_PATH": "$(execpaths :cmk-agent-ctl)",
        "ROOTPATH": "$(location :cmk-agent-ctl)",
        "RUST_BACKTRACE": "1",
    },
    env_inherit = [
        "CMK_AGENT_CTL_LOG_TO_FILE",
        "DEBUG_CONNECTION_TIMEOUT",
        "DEBUG_HOME_DIR",
        "DEBUG_MAX_CONNECTIONS",
        "ENV_PROGRAM_DATA",
        "MK_LOGDIR",
    ],
    deps = all_crate_deps() + [
        ":cmk-agent-ctl",
        ":cmk-agent-ctl-lib",
        ":cmk-agent-ctl-tests-common",
        "@host_crates//:assert_cmd",
        "@host_crates//:lazy_static",
        "@host_crates//:predicates",
        "@host_crates//:tempfile",
    ],
)

rust_binary(
    name = "cmk-agent-ctl",
    srcs = ["src/main.rs"],
    aliases = aliases(),
    crate_name = "cmk_agent_ctl",
    edition = "2021",
    proc_macro_deps = all_crate_deps(
        proc_macro = True,
    ),
    visibility = ["//tests/integration/agent_update:__pkg__"],
    deps = all_crate_deps() + [":cmk-agent-ctl-lib"],
)

build_test(
    name = "build_test",
    targets = ["cmk-agent-ctl"],
)

rust_binary(
    name = "cmk-agent-ctl-musl",
    srcs = ["src/main.rs"],
    aliases = aliases(),
    crate_name = "cmk_agent_ctl",
    edition = "2021",
    opt = True,
    platform = "//bazel/platforms:x86_64-linux-musl",
    proc_macro_deps = all_crate_deps(
        proc_macro = True,
    ),
    strip = True,
    visibility = ["//visibility:public"],
    deps = all_crate_deps() + [":cmk-agent-ctl-lib"],
)

rust_binary(
    name = "cmk-agent-ctl-musl-aarch64",
    srcs = ["src/main.rs"],
    aliases = aliases(),
    crate_name = "cmk_agent_ctl",
    edition = "2021",
    opt = True,
    platform = "//bazel/platforms:aarch64-linux-musl",
    proc_macro_deps = all_crate_deps(
        proc_macro = True,
    ),
    strip = True,
    visibility = ["//visibility:public"],
    deps = all_crate_deps() + [":cmk-agent-ctl-lib"],
)

rust_binary(
    name = "cmk-agent-ctl-windows",
    srcs = ["src/main.rs"],
    aliases = aliases(),
    # Same artifact name as the Windows-node cargo build; the -windows
    # target name only disambiguates from the host binary.
    binary_name = "cmk-agent-ctl",
    crate_name = "cmk_agent_ctl",
    edition = "2021",
    opt = True,
    platform = "//bazel/platforms:x86_64-windows-msvc",
    proc_macro_deps = all_crate_deps(
        proc_macro = True,
    ),
    strip = True,
    tags = ["manual"],
    visibility = ["//visibility:public"],
    deps = all_crate_deps() + [":cmk-agent-ctl-lib"],
)

static_crt_test(
    name = "cmk-agent-ctl-windows-static-crt",
    binary = ":cmk-agent-ctl-windows",
)

rust_doc(
    name = "doc",
    crate = ":cmk-agent-ctl-lib",
    rustdoc_flags = ["--document-private-items"],
    tags = ["manual"],
)

# Drives "cmk-agent-ctl install-agent" against a stand-in package manager: the
# refusals, the command lines of dpkg and rpm, and the answers to the controller,
# through the real binary and without installing anything. Linux only, as the
# mode is.
sh_test(
    name = "smoke_install_agent",
    size = "small",
    srcs = ["tests/scripts/smoke-install-agent.sh"],
    args = ["$(rootpath :cmk-agent-ctl)"],
    data = [":cmk-agent-ctl"],
    target_compatible_with = ["@platforms//os:linux"],
)

sh_library(
    name = "helpers",
    srcs = [
        "run",
        "wine-prepare.sh",
    ],
)

# Root-level Windows CI script.
filegroup(
    name = "windows_ci_scripts",
    srcs = ["run.ps1"],
    tags = ["lint-with-psscriptanalyzer"],
    visibility = ["//visibility:public"],
)

# Published as check-mk-agent-controller-<version>-bill-of-materials.json, see
# buildscripts/scripts/assert_build_artifacts.py. The Windows binary the MSI and
# the bakery ship is built on a Windows node, from the same Cargo.lock: the
# -windows target stands in for it.
rust_binaries_bill_of_materials(
    name = "agent_controller",
    binaries = [
        ":cmk-agent-ctl-musl",
        ":cmk-agent-ctl-musl-aarch64",
        ":cmk-agent-ctl-windows",
    ],
    root_name = "Checkmk agent controller",
)
