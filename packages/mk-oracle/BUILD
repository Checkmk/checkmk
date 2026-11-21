load("@bazel_skylib//rules:build_test.bzl", "build_test")
load("@host_crates//:defs.bzl", "aliases", "all_crate_deps")
load("@rules_pkg//pkg:mappings.bzl", "pkg_files", "strip_prefix")
load("@rules_rust//rust:defs.bzl", "rust_doc", "rust_library", "rust_test_suite")
load("//bazel/rules:crlf_files.bzl", "crlf_files")
load("//bazel/rules:file_from_flag.bzl", "file_from_flag")
load("//bazel/rules:pkg.bzl", "pkg_tar")
load("//bazel/rules:xcomp/qemu_test.bzl", "qemu_test")
load("//bazel/rules:xcomp/rust.bzl", "rust_binary", "rust_test")
load("//bazel/rules:xcomp/rust_wine_test.bzl", "rust_wine_test")
load("//bazel/testing:static_crt.bzl", "static_crt_test")
load("//omd/dependency_management:dependency_management.bzl", "rust_binaries_bill_of_materials")

file_from_flag(
    name = "version.rs",
    out = "src/version.rs",
    content = ['pub const VERSION: &str = "{VERSION}";'],
    replace_labels = {"VERSION": "@cmk//version"},
    visibility = ["//visibility:private"],
)

rust_library(
    name = "mk-oracle-lib",
    srcs = [
        "src/args.rs",
        "src/config.rs",
        "src/config/authentication.rs",
        "src/config/connection.rs",
        "src/config/defines.rs",
        "src/config/grid.rs",
        "src/config/merge.rs",
        "src/config/migration.rs",
        "src/config/options.rs",
        "src/config/ora_sql.rs",
        "src/config/section.rs",
        "src/config/system.rs",
        "src/config/target.rs",
        "src/config/yaml.rs",
        "src/constants.rs",
        "src/emit.rs",
        "src/lib.rs",
        "src/ora_sql.rs",
        "src/ora_sql/backend.rs",
        "src/ora_sql/custom.rs",
        "src/ora_sql/defaults.rs",
        "src/ora_sql/detect.rs",
        "src/ora_sql/instance.rs",
        "src/ora_sql/pdbs.rs",
        "src/ora_sql/perf.rs",
        "src/ora_sql/section.rs",
        "src/ora_sql/spots.rs",
        "src/ora_sql/sqls.rs",
        "src/ora_sql/system.rs",
        "src/ora_sql/types.rs",
        "src/permissions_linux.rs",
        "src/permissions_windows.rs",
        "src/platform.rs",
        "src/setup.rs",
        "src/types.rs",
        "src/utils.rs",
        ":version.rs",  # invalidates cache
    ],
    aliases = aliases(),
    compile_data = [
        "sqls/asm_diskgroup.0.all.sql",
        "sqls/asm_instance.0.all.sql",
        "sqls/dataguard_stats.0.all.sql",
        "sqls/instance.0.all.sql",
        "sqls/io_stats.0.all.sql",
        "sqls/jobs.0.cdb.sql",
        "sqls/jobs.0.nocdb.sql",
        "sqls/locks.0.all.sql",
        "sqls/logswitches.0.all.sql",
        "sqls/longactivesessions.0.all.sql",
        "sqls/performance.0.all.sql",
        "sqls/processes.0.all.sql",
        "sqls/recovery_area.0.all.sql",
        "sqls/recovery_status.0.all.sql",
        "sqls/resumable.0.all.sql",
        "sqls/rman.0.all.sql",
        "sqls/sessions.0.all.sql",
        "sqls/systemparameter.0.all.sql",
        "sqls/tablespaces.0.all.sql",
        "sqls/ts_quotas.0.all.sql",
        "sqls/undostat.0.all.sql",
    ],
    crate_name = "mk_oracle",
    edition = "2021",
    proc_macro_deps = all_crate_deps(
        proc_macro = True,
    ),
    deps = all_crate_deps(),
)

rust_binary(
    name = "mk-oracle",
    srcs = ["src/main.rs"],
    aliases = aliases(),
    crate_name = "mk_oracle",
    edition = "2021",
    opt = True,
    platform = "//bazel/platforms:x86_64-linux-gcc-hermetic",
    proc_macro_deps = all_crate_deps(
        proc_macro = True,
    ),
    strip = True,
    visibility = ["//visibility:public"],
    deps = all_crate_deps() + [":mk-oracle-lib"],
)

rust_binary(
    name = "mk-oracle-windows",
    srcs = ["src/main.rs"],
    aliases = aliases(),
    # Same artifact name as the Windows-node cargo build; the -windows
    # target name only disambiguates from the host binary.
    binary_name = "mk-oracle",
    crate_name = "mk_oracle",
    edition = "2021",
    opt = True,
    platform = "//bazel/platforms:x86_64-windows-msvc",
    proc_macro_deps = all_crate_deps(
        proc_macro = True,
    ),
    strip = True,
    tags = ["manual"],
    visibility = ["//visibility:public"],
    deps = all_crate_deps() + [":mk-oracle-lib"],
)

static_crt_test(
    name = "mk-oracle-windows-static-crt",
    binary = ":mk-oracle-windows",
)

build_test(
    name = "build_test",
    targets = [":mk-oracle"],
)

genrule(
    name = "test-runtime-dir",
    outs = [
        "runtimes/plugins/libexec/mk-oracle-v2/oic/.marker",
        # fake client libraries: runtime detection accepts a directory only
        # if it contains one
        "runtimes/plugins/libexec/mk-oracle-v2/oic/libclntsh.so",
        "runtimes/plugins/libexec/mk-oracle-v2/oic/oci.dll",
    ],
    cmd = "mkdir -p $(RULEDIR)/runtimes/plugins/libexec/mk-oracle-v2/oic && touch $(OUTS)",
)

rust_test(
    name = "mk-oracle-lib-test-internal",
    compile_data = [
        "tests/files/not-ora_sql.yml",
        "tests/files/tns/tnsnames.ora",
        "tests/files/not-yaml.yml",
        "tests/files/test-config.yml",
        "tests/files/test-mini.yml",
    ],
    crate = ":mk-oracle-lib",
    data = [
        ":test-runtime-dir",
    ],
    env = {
        "MK_CONFDIR": "packages/mk-oracle",
    },
)

rust_library(
    name = "mk-oracle-tests-common",
    testonly = 1,
    srcs = [
        "tests/common/mod.rs",
        "tests/common/tools.rs",
    ],
    crate_features = ["build_system_bazel"],
    crate_name = "common",
    crate_root = "tests/common/mod.rs",
    deps = all_crate_deps() + [
        ":mk-oracle-lib",
        "@host_crates//:assert_cmd",
        "@host_crates//:tempfile",
    ],
)

# Like rust_test_suite (same target and crate names), but built for the
# hermetic platform: the component tests copy these binaries to and run
# them on the Oracle test host, so they must not depend on the glibc of
# the build container.
EXTERNAL_TESTS = [
    "test_ora_discovery",
    "test_ora_no_db",
    "test_ora_with_db",
]

[rust_test(
    name = "mk-oracle-lib-test-external_tests/%s_test" % test,
    srcs = ["tests/%s.rs" % test],
    compile_data = [
        "tests/files/not-ora_sql.yml",
        "tests/files/tns/tnsnames.ora",
        "tests/files/not-yaml.yml",
        "tests/files/test-config.yml",
        "tests/files/test-mini.yml",
    ] + glob([
        "tests/files/orasql_abs/**/*.sql",
        "tests/files/orasql_runtime/**/*.sql",
        "tests/files/orasql_config/**/*.sql",
    ]),
    crate_features = ["build_system_bazel"],
    crate_name = "mk_oracle_lib_test_external_tests_%s_test" % test,
    crate_root = "tests/%s.rs" % test,
    data = [
        "tests/files/mk_oracle_main.cfg",
    ] + glob([
        "tests/files/mk_oracle.d/**",
    ]),
    env_inherit = [
        # CI_ORA2_DB_TEST: mandatory reference endpoint. CI_ORA1_DB_TEST:
        # optional second endpoint, included by the endpoint-iterating tests
        # when set.
        "CI_ORA1_DB_TEST",
        "CI_ORA2_DB_TEST",
        "LD_LIBRARY_PATH",
        "MK_CONFDIR",
        "MK_LIBDIR",
        "ORACLE_HOME",
    ],
    platform = "//bazel/platforms:x86_64-linux-gcc-hermetic",
    tags = [
        "component",
        "restrict_mk-oracle-lib-test-external",
    ],
    deps = all_crate_deps() + [
        ":mk-oracle",
        ":mk-oracle-lib",
        ":mk-oracle-tests-common",
        "@host_crates//:assert_cmd",
        "@host_crates//:tempfile",
    ],
) for test in EXTERNAL_TESTS]

test_suite(
    name = "mk-oracle-lib-test-external",
    tags = [
        "component",
        "restrict_mk-oracle-lib-test-external",
    ],
    tests = ["mk-oracle-lib-test-external_tests/%s_test" % test for test in EXTERNAL_TESTS],
)

# Tests of the built binary (CLI, config migration): they need neither a
# database nor an OCI client, so they are not tagged "component" and run
# with the unit tests in CI.
rust_test_suite(
    name = "mk-oracle-bin-test",
    srcs = ["tests/test_mk_oracle_bin.rs"],
    crate_features = ["build_system_bazel"],
    data = [
        "references/output-multiple.cfg",
        "references/output-multiple.ps1",
        "references/output-optional.cfg",
        "references/output-optional.ps1",
        "references/output-xe-no-tnsalias.cfg",
    ] + glob(["tests/files/migration_corpus/**"]),
    deps = all_crate_deps() + [
        ":mk-oracle",
        ":mk-oracle-lib",
        "@host_crates//:assert_cmd",
        "@host_crates//:tempfile",
    ],
)

rust_doc(
    name = "doc",
    crate = ":mk-oracle-lib",
)

# The lib unit tests, cross compiled for Windows: the legacy Windows
# job's unfiltered `cargo test` runs these on Windows too (they cover
# permissions_windows.rs and the registry/platform code). Executed
# under Wine by :mk-oracle-tests-wine and, for parity with that job,
# inside the real-Windows QEMU VM by :mk-oracle-tests-qemu below.
rust_test(
    name = "mk-oracle-lib-test-internal-windows",
    compile_data = [
        "tests/files/not-ora_sql.yml",
        "tests/files/tns/tnsnames.ora",
        "tests/files/not-yaml.yml",
        "tests/files/test-config.yml",
        "tests/files/test-mini.yml",
    ],
    crate = ":mk-oracle-lib",
    platform = "//bazel/platforms:x86_64-windows-msvc",
    tags = ["manual"],
)

# Runs the Windows lib test binary under the pinned Wine.
rust_wine_test(
    name = "mk-oracle-tests-wine",
    binaries = [":mk-oracle-lib-test-internal-windows"],
    prepare = "wine-prepare.sh",
    skip_file = "wine-skipped-tests.txt",
)

# The component and binary tests, cross compiled for Windows and run
# inside the real-Windows QEMU VM by :mk-oracle-tests-qemu below, which
# stages mk-oracle.exe next to them.
[
    rust_test(
        name = "test_%s-windows" % t,
        srcs = ["tests/test_%s.rs" % t],
        compile_data = [
            "tests/files/tns/tnsnames.ora",
            "tests/files/not-ora_sql.yml",
            "tests/files/not-yaml.yml",
            "tests/files/test-config.yml",
            "tests/files/test-mini.yml",
        ] + glob([
            "tests/files/orasql_abs/**/*.sql",
            "tests/files/orasql_runtime/**/*.sql",
            "tests/files/orasql_config/**/*.sql",
        ]),
        crate_features = ["build_system_bazel"],
        crate_root = "tests/test_%s.rs" % t,
        platform = "//bazel/platforms:x86_64-windows-msvc",
        tags = ["manual"],
        deps = all_crate_deps() + [
            ":mk-oracle-lib",
            ":mk-oracle-tests-common",
            "@host_crates//:assert_cmd",
            "@host_crates//:tempfile",
        ],
    )
    for t in [
        "mk_oracle_bin",
        "ora_discovery",
        "ora_no_db",
        "ora_with_db",
    ]
]

# cmd.exe needs CRLF line ends, which a Linux checkout lacks.
crlf_files(
    name = "qemu_tests_script",
    srcs = ["rust-test-qemu.cmd"],
    suffixes = [".cmd"],
)

pkg_files(
    name = "qemu_tests_root",
    testonly = True,
    srcs = [
        ":mk-oracle-lib-test-internal-windows",
        ":qemu_tests_script",
        ":test_mk_oracle_bin-windows",
        ":test_ora_discovery-windows",
        ":test_ora_no_db-windows",
        ":test_ora_with_db-windows",
    ],
    tags = ["manual"],
)

# The OCI client below MK_LIBDIR (rust-test-qemu.cmd), where the
# runtime-detection tests look for it. Staged from the archive rather than
# from //omd/packages/oci's stamped zip, so the stage stays cacheable.
pkg_files(
    name = "qemu_tests_oci",
    srcs = ["@oci-basic-light-win-x64//:srcs"],
    prefix = "packages/mk-oracle/runtimes/plugins/libexec/mk-oracle-v2/oic",
)

pkg_files(
    name = "qemu_tests_package",
    srcs = [
        "references/output-multiple.ps1",
        "references/output-optional.ps1",
        ":mk-oracle-windows",
    ],
    prefix = "packages/mk-oracle",
    strip_prefix = strip_prefix.from_pkg(),
    tags = ["manual"],
)

pkg_files(
    name = "qemu_tests_fixtures",
    srcs = ["tests/files/tns/tnsnames.ora"],
    strip_prefix = strip_prefix.from_pkg(),
)

# The guest's directory, the tests' cwd:
#   *.exe                    the test binaries
#   packages\mk-oracle\      mk-oracle.exe and the .ps1 reference configs
#   packages\mk-oracle\runtimes\plugins\libexec\mk-oracle-v2\oic\
#                            the OCI client
#   tests\files\tns\         the static TNS fixture
pkg_tar(
    name = "qemu_tests_stage",
    testonly = True,
    srcs = [
        ":qemu_tests_fixtures",
        ":qemu_tests_oci",
        ":qemu_tests_package",
        ":qemu_tests_root",
        "//bazel/tools/windows_vm:run_rust_tests",
    ],
    extension = "tar.gz",
    tags = ["manual"],
)

# Runs the cross-built component tests inside the real-Windows QEMU VM
# against the database in the file CI_ORA2_DB_TEST_FILE names, else the
# local Docker database (and optionally CI_ORA1_DB_TEST_FILE). Only the
# paths are inherited, never the endpoints: their passwords would go into
# the action and the caches (mk_oracle_tests_qemu.py). Never cached: neither the
# database nor those files are inputs.
qemu_test(
    name = "mk-oracle-tests-qemu",
    src = "mk_oracle_tests_qemu.py",
    args = [
        "$(rootpath qemu-skipped-tests.txt)",
        "$(rootpath tests/files/docker/endpoint)",
    ],
    data = [
        "qemu-skipped-tests.txt",
        "tests/files/docker/endpoint",
    ],
    env_inherit = [
        "CI_ORA1_DB_TEST_FILE",
        "CI_ORA2_DB_TEST_FILE",
    ],
    external = True,
    stage = ":qemu_tests_stage",
)

sh_library(
    name = "helpers",
    srcs = [
        "build-and-upload",
        "cargo_run",
        "db-endpoint.sh",
        "permissions-check-run",
        "references/mk_oracle",
        "run",
        "run-pytests",
        "run_compare_all.sh",
        "run_comparison.sh",
        "ssh-run",
        "ssh-run.conf",
        "ssh-run-ci",
        "test-db-endpoints.conf",
        "tests/files/docker/run-db.sh",
        "tests/test_cmd_line.sh",
        "tools/call-ora",
        "wine-prepare.sh",
    ],
)

filegroup(
    name = "windows_ci_scripts",
    srcs = [
        "permissions-check-run.ps1",
        "references/mk_oracle.ps1",
        "run.ps1",
        "tests/files/ci-scripts/manage-test-registry-set.ps1",
    ],
    tags = ["lint-with-psscriptanalyzer"],
)

filegroup(
    name = "test_reference_scripts",
    srcs = [
        "references/output-multiple.ps1",
        "references/output-optional.ps1",
    ],
    tags = ["lint-with-psscriptanalyzer"],
)

filegroup(
    name = "test_fixture_scripts",
    srcs = [
        "tests/files/mk_oracle.d/ignore.ps1",
    ],
    tags = ["lint-with-psscriptanalyzer"],
)

# Published as check-mk-mk-oracle-<version>-bill-of-materials.json, see
# buildscripts/scripts/assert_build_artifacts.py. The Windows binary the MSI and
# the bakery ship is built on a Windows node, from the same Cargo.lock: the
# -windows target stands in for it.
# mk-oracle's prebuilt AIX and Solaris binaries have no build here, so the BOM
# does not cover them.
rust_binaries_bill_of_materials(
    name = "mk_oracle",
    binaries = [
        ":mk-oracle",
        ":mk-oracle-windows",
    ],
    root_name = "Checkmk mk-oracle",
)
