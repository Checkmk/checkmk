#!groovy

/// file: test-relay-vm.groovy

/// Runs the relay VM tests (non-free/packages/cmk-relay-engine/cmk_relay_engine_tests/vm_tests),
/// one stage and one `bazel test` per scenario: every scenario boots its guest
/// and a site VM with QEMU on /dev/kvm, which the job's pod template
/// (master-standard-kvm) provides.
///
/// The site under test is the ultimate daily of this branch (the relay is part
/// of the ultimate edition), pulled from Docker Hub, so the job runs in the
/// nightly chain after the daily images were pushed, see
/// trigger-all-nightlies-fast.groovy. The relay MSI of the Windows scenarios is
/// built from this checkout for the same version.

void main() {
    check_job_parameters([
        "VERSION",
    ]);

    def versioning = load("${checkout_dir}/buildscripts/scripts/utils/versioning.groovy");

    def branch_version = versioning.get_branch_version(checkout_dir);
    def safe_branch_name = versioning.safe_branch_name();
    def cmk_version = versioning.strip_rc_number_from_version(
        versioning.get_cmk_version(safe_branch_name, branch_version, params.VERSION)
    );
    def runner_package = "non-free/packages/cmk-relay-engine/cmk_relay_engine_tests/vm_tests/runner";
    def scenarios = [
        // TODO: Clarify license
        // "windows_server_2025",
        // "windows_server_2022",
        "ubuntu2404",
        "almalinux8",
        "almalinux9",
        "almalinux10",
    ];
    def bazel_args = [
        "--test_env=RELAY_VM_SITE_VERSION=${cmk_version}",
        // The MSI: built for the version under test. Wine crashes in the
        // Bazel sandbox, hence local.
        "--cmk_edition=ultimate",
        "--cmk_version=${cmk_version}",
        "--strategy=PackageMsi=local",
    ].join(" ");

    print(
        """
        |===== CONFIGURATION ===============================
        |cmk_version:........... │${cmk_version}│
        |safe_branch_name:...... │${safe_branch_name}│
        |scenarios:............. │${scenarios}│
        |===================================================
        """.stripMargin());

    dir("${checkout_dir}") {
        inside_container() {
            // One stage per scenario, one after another (the pod's memory fits
            // one VM test). A failed scenario does not stop the others; the job
            // fails at the end if any did.
            def results = scenarios.collect { scenario ->
                smart_stage(
                    name: "VM: ${scenario}",
                    condition: true,
                    raiseOnError: false,
                ) {
                    try {
                        sh("bazel test ${bazel_args} --test_output=errors //${runner_package}:${scenario}");
                    } finally {
                        // Ansible logs, serial consoles and QEMU logs of the scenario.
                        sh("""
                            logs="\$(bazel info ${bazel_args} bazel-testlogs)/${runner_package}/${scenario}"
                            out="test-outputs/${scenario}"
                            rm -rf "\${out}"
                            mkdir -p "\${out}"
                            cp "\${logs}/test.log" "\${out}/" 2>/dev/null || true
                            if [ -f "\${logs}/test.outputs/outputs.zip" ]; then
                                unzip -oq "\${logs}/test.outputs/outputs.zip" -d "\${out}"
                            else
                                cp -r "\${logs}/test.outputs/." "\${out}/" 2>/dev/null || true
                            fi
                        """);
                        archiveArtifacts(artifacts: "test-outputs/${scenario}/**", allowEmptyArchive: true);
                    }
                }[0]
            };
            currentBuild.result = results.every { it } ? "SUCCESS" : "FAILURE";
        }
    }
}

return this;
