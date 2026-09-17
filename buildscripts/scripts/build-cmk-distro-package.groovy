#!groovy

/// file: build-cmk-distro-package.groovy

/// Builds a distribution package (.rpm, .dep, etc.) for a given edition/distribution
/// at a given git hash

// groovylint-disable MethodSize
void main() {
    check_job_parameters([
        "CIPARAM_OVERRIDE_DOCKER_TAG_BUILD",
        "DISABLE_CACHE",
        "DISABLE_CMK_DISTRO_PACKAGE_SIGNING",
        ["DISTRO", true],
        ["EDITION", true],
        "FAKE_ARTIFACTS",
        ["VERSION", true],
    ]);

    check_environment_variables([
        "CONTAINER_REGISTRY",
    ]);

    def versioning = load("${checkout_dir}/buildscripts/scripts/utils/versioning.groovy");
    def bazel_logs = load("${checkout_dir}/buildscripts/scripts/utils/bazel_logs.groovy");
    def package_helper = load("${checkout_dir}/buildscripts/scripts/utils/package_helper.groovy");
    def artifacts_helper = load("${checkout_dir}/buildscripts/scripts/utils/upload_artifacts.groovy");

    def safe_branch_name = versioning.safe_branch_name();
    def branch_version = versioning.get_branch_version(checkout_dir);
    def checkout_hash = checkout_commit_id.substring(0, 6);
    def cmk_version_rc_aware = versioning.get_cmk_version(safe_branch_name, branch_version, params.VERSION);
    def cmk_version = versioning.strip_rc_number_from_version(cmk_version_rc_aware);
    def docker_tag = versioning.select_docker_tag(
        params.CIPARAM_OVERRIDE_DOCKER_TAG_BUILD,  // 'build tag'
        safe_branch_name,                   // 'branch' returns '<BRANCH>-latest'
    );

    def disable_cache = params.DISABLE_CACHE;
    def disable_signing = params.DISABLE_CMK_DISTRO_PACKAGE_SIGNING;
    def distro = params.DISTRO;
    def edition = params.EDITION;
    def fake_artifacts = params.FAKE_ARTIFACTS;
    def force_build = params.DISABLE_JENKINS_CACHE == true;
    def version = params.VERSION;

    def package_type = distro_package_type(distro);
    // groovylint-disable-next-line UnusedVariable
    def package_name = "";
    def license_flag = edition == "community" ? '--//:repo_license="gpl"' : "";
    def fake_artifacts_cli_arg = fake_artifacts ? "--//:use_faked_artifacts=true" : "";
    def enable_compression = versioning.is_official_release(cmk_version_rc_aware) ? "" : "--//:low_zstd_compression=true";
    // Faked artifacts never had a release key to sign with either.
    def skip_agent_signing = disable_signing || fake_artifacts;
    def disable_agent_signing_flag = skip_agent_signing ? "--//:disable_agent_package_signing=true" : "";

    // Shared by "Build package" and "Validate package" - both sign the
    // bundled check-mk-agent .rpm via agents/BUILD, and must use the exact
    // same passphrase-file path so Bazel doesn't re-sign it a second time
    // with a different (timestamped) signature between the two stages.
    def release_key_credentials = [
        file(credentialsId: "Check_MK_Release_Key", variable: "GPG_KEY_FILE"),
        usernamePassword(
            credentialsId: "9d7aca31-0043-4cd0-abeb-26a249d68261",
            passwordVariable: "GPG_PASSPHRASE",
            usernameVariable: "GPG_USERNAME",
        ),
    ];
    def gpg_passphrase_file = "${WORKSPACE}/.gpg_passphrase";

    // cmk-update-agent_bin (bundled for non-community editions) pulls its
    // build image via crane, authenticated through a docker config.json
    // built here from Nexus and Harbor credentials and passed to Bazel as
    // --//non-free/packages/cmk-update-agent:docker_config_dir, not
    // --action_env, so unrelated targets' cache keys aren't affected.
    // Fixed path (not mktemp) so both //omd:${package_type} and
    // //omd:validate_${package_type} see the same value.
    def docker_config_dir = "${WORKSPACE}/.docker_config";
    def update_agent_docker_config_flag = edition == "community"
        ? ""
        : "--//non-free/packages/cmk-update-agent:docker_config_dir=\"${docker_config_dir}\"";
    def docker_config_setup = """
        mkdir -p "${docker_config_dir}"
        (
            umask 077
            printf '{"auths":{"%s":{"username":"%s","password":"%s"},"%s":{"username":"%s","password":"%s"}}}' \
                '${docker_registry_no_http}' "\$NEXUS_USERNAME" "\$NEXUS_PASSWORD" \
                '${env.CONTAINER_REGISTRY}' "\$HARBOR_USERNAME" "\$HARBOR_PASSWORD" \
                > "${docker_config_dir}/config.json"
        )
    """;
    def docker_registry_credentials = [
        usernamePassword(
            credentialsId: "nexus",
            usernameVariable: "NEXUS_USERNAME",
            passwordVariable: "NEXUS_PASSWORD",
        ),
        usernamePassword(
            credentialsId: "harbor",
            usernameVariable: "HARBOR_USERNAME",
            passwordVariable: "HARBOR_PASSWORD",
        ),
    ];

    def bazel_log_prefix = "bazel_log_";
    def causes = currentBuild.getBuildCauses();
    def omd_env_vars = [
        "DEBFULLNAME='Checkmk Team'",
        "DEBEMAIL='feedback@checkmk.com'",
    ];
    def stages = [:];
    def triggerd_by = "";
    def workspace_hash = String.format("%06x", WORKSPACE.hashCode());
    def container_name = "build-cmk-package-${distro}-${edition}-${workspace_hash}-${checkout_hash}";

    for (cause in causes) {
        if (cause.upstreamProject != null) {
            triggerd_by += cause.upstreamProject + "/" + cause.upstreamBuild + "\n";
        }
    }

    print(
        """
        |===== CONFIGURATION ===============================
        |checkout_dir:............. │${checkout_dir}│
        |container_name:........... │${container_name}│
        |cmk_version:.............. │${cmk_version}│
        |disable_cache:............ │${disable_cache}│
        |distro:................... │${distro}│
        |docker_tag:............... │${docker_tag}│
        |edition:.................. │${edition}│
        |fake_artifacts:........... │${fake_artifacts}│
        |force_build:.............. │${force_build}│
        |omd_env_vars:............. │${omd_env_vars}│
        |package_type:............. │${package_type}│
        |safe_branch_name:......... │${safe_branch_name}│
        |triggerd_by:.............. │${triggerd_by}│
        |===================================================
        """.stripMargin());

    // this is a quick fix for FIPS based tests, see CMK-20851
    if (params.CIPARAM_OVERRIDE_BUILD_NODE == "fips") {
        // Builds can not be done on FIPS node
        error("Package builds can not be done on FIPS node");
    }

    stage("Prepare workspace") {
        container("minimal-container") {
            dir("${checkout_dir}") {
                sh("""
                    make buildclean
                    find . -name *.pth -delete
                """);
                if (disable_cache) {
                    sh("""
                        rm -rf remote.bazelrc
                    """)
                }
                versioning.configure_checkout_folder(edition, cmk_version);
            }
        }
    }

    if (!fake_artifacts) {
        stages += package_helper.provide_agent_binaries(
            version: version,
            cmk_version: cmk_version,
            edition: edition,
            disable_cache: disable_cache,
            bisect_comment: params.CIPARAM_BISECT_COMMENT,
            artifacts_base_dir: "tmp_artifacts",
            fake_artifacts: fake_artifacts,
        );
    }

    inside_container_minimal(safe_branch_name: safe_branch_name) {
        currentBuild.result = parallel(stages).values().every { it } ? "SUCCESS" : "FAILURE";
    }

    package_helper.cleanup_provided_agent_binaries("tmp_artifacts");

    def build_package = {
        String signing_flags ->
        stage("Build package") {
            dir("${checkout_dir}") {
                // supplying the registry explicitly might not be needed but it looks like
                // image.inside() will first try to use the image without registry and only
                // if that didn't work falls back to the fully qualified name
                inside_container(
                    image: docker.image("${env.CONTAINER_REGISTRY}/ci-build-images/${distro}:${docker_tag}"),
                    pull: true,
                    args: [
                        "--name ${container_name}",
                        " --hostname ${distro}",
                    ],
                ) {
                    versioning.print_image_tag();

                    withCredentials(docker_registry_credentials) {
                        /// Don't use withEnv, see
                        /// https://issues.jenkins.io/browse/JENKINS-43632
                        def hot_cache_params = [
                            download_dest: "~",
                            remove_existing_cache: true,
                            target_name: "build-omd-${package_type}",
                            cache_prefix: versioning.distro_code(),
                            // When we mount the shared repository cache, we won't pack the repository cache under ~/.cache
                            // into the hot cache and therefore we dont need to consider WORKSPACE and MODULE.bazel.lock
                            files_to_consider: [
                                '.bazelversion',
                                'requirements.txt',
                                'bazel/tools/package.json',
                            ] + (env.MOUNT_SHARED_REPOSITORY_CACHE == "1" ? [] : ['WORKSPACE', 'MODULE.bazel.lock']),
                            disable_hot_cache: env.USE_STASHED_BAZEL_FOLDER_CMK_DISTRO_BUILD == "0",
                        ];

                        artifacts_helper.withHotCache(hot_cache_params) {
                            sh("""
                                set -e
                                trap 'rm -rf "${docker_config_dir}"' EXIT
                                ${docker_config_setup}
                                bazel build \
                                    ${fake_artifacts_cli_arg} \
                                    ${enable_compression} \
                                    --cmk_version=${cmk_version} \
                                    --cmk_edition=${edition} \
                                    ${license_flag} \
                                    ${signing_flags} \
                                    ${update_agent_docker_config_flag} \
                                    --execution_log_json_file="${checkout_dir}/deps_install.json" \
                                    //omd:${package_type} \
                                    //omd/dependency_management:generate_bom_csv \
                                    //omd/dependency_management:bill_of_materials_renamed
                            """);
                        }
                        sh("cp --no-preserve=mode ${checkout_dir}/bazel-bin/omd/check-mk*.${package_type} ${checkout_dir}");
                        sh("cp ${checkout_dir}/bazel-bin/omd/dependency_management/bill-of-materials.{json,csv} ${checkout_dir}");
                    }
                    package_name = cmd_output("ls check-mk-${edition}-${cmk_version}*.${package_type}");
                    if (!package_name) {
                        error("No package 'check-mk-${edition}-${cmk_version}*.${package_type}' found in ${checkout_dir}");
                    }
                }
            }
        }
    };

    def validate_package = {
        String signing_flags ->
        stage("Validate package") {
            catchError(buildResult: 'FAILURE', stageResult: 'FAILURE') {
                dir("${checkout_dir}") {
                    inside_container(
                        image: docker.image("${env.CONTAINER_REGISTRY}/ci-build-images/${distro}:${docker_tag}"),
                    ) {
                        def bazel_testlogs = sh(script: "bazel info bazel-testlogs", returnStdout: true).trim();
                        def log_src = "${bazel_testlogs}/omd/validate_${package_type}/test.log";
                        def report_src = "${bazel_testlogs}/omd/validate_${package_type}/test.outputs/report.json";

                        // Needs the same docker config/signing credential as
                        // "Build package" above.
                        withCredentials(docker_registry_credentials) {
                            try {
                                sh("""
                                    set -e
                                    trap 'rm -rf "${docker_config_dir}"' EXIT
                                    ${docker_config_setup}
                                    bazel test \
                                        ${fake_artifacts_cli_arg} \
                                        ${enable_compression} \
                                        --cmk_version=${cmk_version} \
                                        --cmk_edition=${edition} \
                                        ${license_flag} \
                                        ${signing_flags} \
                                        ${update_agent_docker_config_flag} \
                                        //omd:validate_${package_type}
                                """);
                            } finally {
                                sh("cp --no-preserve=mode ${log_src} ${checkout_dir}/package_validator.log");
                                sh("cp --no-preserve=mode ${report_src} ${checkout_dir}/package_validator.report.json");
                            }
                        }
                    }
                }
            }
        }
    };

    if (skip_agent_signing) {
        // Opt out of the default signed agent .rpm, so these stages don't
        // need the release-signing credential.
        build_package(disable_agent_signing_flag);
        validate_package(disable_agent_signing_flag);
    } else {
        // Default: sign the bundled check-mk-agent .rpm (see agents/BUILD).
        // Both stages share one passphrase file so Bazel signs it exactly
        // once instead of producing a different signature per stage.
        withCredentials(release_key_credentials) {
            writeFile(file: gpg_passphrase_file, text: GPG_PASSPHRASE);
            sh("chmod 600 ${gpg_passphrase_file}");
            def signing_flags = "--//bazel/rules:signing_key_file=\"\$GPG_KEY_FILE\" " +
                "--//bazel/rules:signing_key_passphrase_file=\"${gpg_passphrase_file}\"";
            try {
                build_package(signing_flags);
                validate_package(signing_flags);
            } finally {
                sh("rm -f ${gpg_passphrase_file}");
            }
        }
    }

    stage("Parse cache hits") {
        inside_container(
            image: docker.image("${env.CONTAINER_REGISTRY}/ci-build-images/${distro}:${docker_tag}"),
        ) {
            bazel_logs.try_parse_bazel_execution_log(distro, checkout_dir, bazel_log_prefix);
        }
    }

    stage("Archive stuff") {
        dir("${checkout_dir}") {
            show_duration("archiveArtifacts") {
                archiveArtifacts(
                    artifacts: [
                        "*.deb, *.rpm, *.cma, ${bazel_log_prefix}*",
                        "bill-of-materials.json, bill-of-materials.csv, trace_profile.json",
                        "package_validator.log",
                        "package_validator.report.json",
                    ].join(", "),
                    fingerprint: true,
                );
            }
        }
    }
}

return this;
