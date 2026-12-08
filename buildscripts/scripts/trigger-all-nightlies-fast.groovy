#!groovy

/// file: trigger-all-nightlies-fast.groovy

import org.jenkinsci.plugins.pipeline.modeldefinition.Utils

void main() {
    def versioning = load("${checkout_dir}/buildscripts/scripts/utils/versioning.groovy");
    def package_helper = load("${checkout_dir}/buildscripts/scripts/utils/package_helper.groovy");

    /// This will get us the location to e.g. "checkmk/master" or "Testing/<name>/checkmk/master"
    def branch_base_folder = package_helper.branch_base_folder(true);
    def safe_branch_name = versioning.safe_branch_name();

    def disable_cache = params.DISABLE_CACHE;
    def force_build = params.DISABLE_JENKINS_CACHE == true;
    def fake_artifacts = params.FAKE_ARTIFACTS;
    def override_editions = params.EDITIONS.trim() ?: "";

    def all_editions = [];
    def job_parameters = [
        CUSTOM_GIT_REF: effective_git_ref,
        FAKE_ARTIFACTS: fake_artifacts,
        DISABLE_CACHE: disable_cache,

        // test specific parameters
        RUN_COMPONENT_MK_ORACLE_TEST: true,
        RUN_DOCKER_INTEGRATION_TEST: true,
        RUN_MULTI_SITE_TEST: true,
        RUN_SINGLE_SITE_TEST: true,
        RUN_SYSTEM_AGENT_UPDATE_TEST: true,
        RUN_UPDATE_TEST: true,

        // image specific parameters
        BUILD_CMK_IMAGE: true,
        PUSH_TO_REGISTRY: true,
        PUSH_TO_REGISTRY_ONLY: false,
        SET_BRANCH_LATEST_TAG: false,
        SET_LATEST_TAG: false,
    ];
    def job_parameters_no_check = [
        CIPARAM_BISECT_COMMENT: params.CIPARAM_BISECT_COMMENT,
        CIPARAM_OVERRIDE_BUILD_NODE: params.CIPARAM_OVERRIDE_BUILD_NODE,
    ];

    inside_container_minimal(safe_branch_name: safe_branch_name) {
        all_editions = versioning.get_editions();
    }
    def editions_to_test = all_editions;

    if (Calendar.getInstance().get(Calendar.HOUR_OF_DAY) in 12..15) {
        // build only "ultimate" edition on high noon or a little bit later
        editions_to_test = ["ultimatemt"];
    }

    if (override_editions) {
        editions_to_test = override_editions.replaceAll(',', ' ').split(' ').grep();
    }

    print(
        """
        |===== CONFIGURATION ===============================
        |branch_base_folder:.... │${branch_base_folder}│
        |disable_cache:......... │${disable_cache}│
        |editions:.............. │${editions_to_test}│
        |fake_artifacts:........ │${fake_artifacts}│
        |fixed_node:............ |${params.TRIGGER_CIPARAM_OVERRIDE_BUILD_NODE}|
        |force_build:........... │${force_build}│
        |job_parameters:........ │${job_parameters}│
        |job_parameters_no_check:│${job_parameters_no_check}│
        |safe_branch_name:...... │${safe_branch_name}│
        |===================================================
        """.stripMargin());

    def stages = all_editions.collectEntries { edition ->
        [("${edition}") : {
            def stepName = "Trigger ${edition}";
            def run_condition = edition in editions_to_test;

            /// this makes sure the whole parallel thread is marked as skipped
            if (! run_condition) {
                Utils.markStageSkippedForConditional(stepName);
            }

            smart_stage(
                name: stepName,
                condition: run_condition,
                raiseOnError: true,
            ) {
                smart_build(
                    use_upstream_build: true,
                    force_build: force_build,
                    relative_job_name: "${branch_base_folder}/trigger-cmk-build-chain-${edition}",
                    build_params: job_parameters,
                    build_params_no_check: job_parameters_no_check,
                    download: false,
                );
            }
        }]
    }

    /// The relay VM tests need the relay image of this run, see
    /// trigger_relay_vm_tests().
    def relay_image_built = false;
    stages["build-relay-image"] = {
        relay_image_built = smart_stage(
            name: "Trigger Relay Image Build",
            raiseOnError: true,
        ) {
            smart_build(
                use_upstream_build: true,
                force_build: force_build,
                relative_job_name: "${branch_base_folder}/builders/build-cmk-relay-image",
                build_params: job_parameters,
                build_params_no_check: job_parameters_no_check,
                download: false,
            );
        }[0];
        return relay_image_built;
    }

    stages["build-ai-router-image"] = {
        smart_stage(
            name: "Trigger AI Router Image Build",
            raiseOnError: true,
        ) {
            smart_build(
                use_upstream_build: true,
                force_build: force_build,
                relative_job_name: "${branch_base_folder}/builders/build-cmk-ai-router-image",
                build_params: job_parameters,
                build_params_no_check: job_parameters_no_check,
                download: false,
            );
        }
    }

    inside_container_minimal(safe_branch_name: safe_branch_name) {
        currentBuild.result = parallel(stages).values().every { it } ? "SUCCESS" : "FAILURE";
    }

    trigger_relay_vm_tests(
        "ultimate" in editions_to_test,
        relay_image_built,
        safe_branch_name,
        branch_base_folder,
        force_build,
        job_parameters_no_check,
    );
}

void trigger_relay_vm_tests(ultimate_built, relay_image_built, safe_branch_name, branch_base_folder, force_build, job_parameters_no_check) {
    /// The relay VM tests pull the ultimate daily image and the relay daily
    /// image from Docker Hub, so they run after both were built and pushed. The
    /// relay is part of the ultimate edition, so the job lives in its nightly
    /// folder and runs only when that edition's chain ran (not in the high noon
    /// run).
    /// They do not depend on the overall result: a failed package test in any
    /// edition's chain must not keep them from running. If the ultimate image is
    /// missing, the job itself fails on pulling it.
    /// This is reached even when a trigger stage in main() failed: smart_stage()
    /// catches the error and only sets the build result to FAILURE, despite
    /// raiseOnError: true.
    def relay_vm_tests_stepName = "Trigger relay VM tests";
    def run_relay_vm_tests = ultimate_built && relay_image_built;
    if (! run_relay_vm_tests) {
        Utils.markStageSkippedForConditional(relay_vm_tests_stepName);
    }
    inside_container_minimal(safe_branch_name: safe_branch_name) {
        def relay_vm_tests_ok = smart_stage(
            name: relay_vm_tests_stepName,
            condition: run_relay_vm_tests,
            raiseOnError: false,
        ) {
            smart_build(
                use_upstream_build: true,
                force_build: force_build,
                relative_job_name: "${branch_base_folder}/nightly-ultimate/test-relay-vm",
                build_params: [
                    CUSTOM_GIT_REF: effective_git_ref,
                ],
                build_params_no_check: job_parameters_no_check,
                download: false,
            );
        }[0];
        if (run_relay_vm_tests && ! relay_vm_tests_ok) {
            currentBuild.result = "FAILURE";
        }
    }
}

return this;
