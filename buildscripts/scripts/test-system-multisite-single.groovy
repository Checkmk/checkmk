#!groovy

/// file: test-system-multisite-single.groovy

void main() {
    check_job_parameters([
        "CIPARAM_OVERRIDE_DOCKER_TAG_BUILD",  // the docker tag to use for building and testing, forwarded to packages build job
        ["DISTRO", true],  // the testees package distro string (e.g. 'ubuntu-24.04')
        ["EDITION", true],  // the testees package long edition string (e.g. 'pro')
        "FAKE_ARTIFACTS",
        "TEST_FILTER",  // a filter string to select which tests to run
        "USE_CASE",
        "VERSION",
    ]);

    check_environment_variables([
        "CONTAINER_REGISTRY",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_SDK_DISABLED",
    ]);

    def single_tests = load("${checkout_dir}/buildscripts/scripts/utils/single_tests.groovy");
    def helper = load("${checkout_dir}/buildscripts/scripts/utils/test_helper.groovy");

    def disable_cache = params.DISABLE_CACHE;
    def disable_signing = params.DISABLE_CMK_DISTRO_PACKAGE_SIGNING;
    def distro = params.DISTRO;
    def edition = params.EDITION;
    def fake_artifacts = params.FAKE_ARTIFACTS;
    def force_build = params.DISABLE_JENKINS_CACHE == true;
    def use_case = (params.USE_CASE == "fips") ? params.USE_CASE : "daily_tests";

    helper.assert_fips_testing(use_case, NODE_LABELS);

    def download_dir = "package_download";
    def make_target = "test-system-multisite";
    def test_results_dir = "test-results";

    def setup_values = single_tests.common_prepare(
        version: params.VERSION,
        make_target: make_target,
        docker_tag: params.CIPARAM_OVERRIDE_DOCKER_TAG_BUILD
    );

    /// Set by the medium chain: the image the "this-distro-container" runs, with
    /// checkout, venv and package in place, see run_make_target_k8s(). Not in
    /// check_job_parameters, the other jobs on this script have no such parameter.
    def system_test_image = params.CIPARAM_SYSTEM_TEST_IMAGE ?: "";

    dir("${checkout_dir}") {
        smart_stage(
            name: "Fetch Checkmk package",
            condition: !system_test_image,
            raiseOnError: true,
        ) {
            single_tests.fetch_package(
                bisect_comment: params.CIPARAM_BISECT_COMMENT,
                disable_cache: disable_cache,
                disable_signing: disable_signing,
                distro: distro,
                docker_tag: setup_values.docker_tag,
                download_dir: download_dir,
                edition: edition,
                fake_artifacts: fake_artifacts,
                force_build: force_build,
                safe_branch_name: setup_values.safe_branch_name,
            );
        }

        /// Set which build the test run times are based on.
        /// The value is empty for non sharded builds
        def shard_build_based_on = params.SHARD_BUILD_BASED_ON ?: "";

        withEnv([
            "SHARD_BUILD_BASED_ON=${shard_build_based_on}",
            /// Jenkins url is needed for the API calls to read test run times
            "JENKINS_URL=${env.JENKINS_URL}",
        ]) {
            helper.execute_test([
                // k8s specific configs
                name: "${make_target}",
                container_name: "this-distro-container",
                callback: single_tests.&run_make_target_k8s,

                // test environment specific configs
                disable_hot_cache: true,
                prepare_fake_git_overlay: !system_test_image,
                system_test_image: system_test_image,
                creds_usernames: [
                    [credentialsId: "cmk-credentials", location: "/etc/.cmk-credentials"],
                ],
                /// Sharded runs need to query the Jenkins API to get the test run times
                creds_env: shard_build_based_on ? [
                    usernamePassword(
                        credentialsId: "jenkins-api-token",
                        usernameVariable: "JENKINS_USERNAME",
                        passwordVariable: "JENKINS_PASSWORD",
                    ),
                ] : [],

                // test specific configs
                result_path: "${checkout_dir}/test-results/${distro}",
                archive_pattern: "${test_results_dir}/**",
                edition: edition,
                docker_tag: setup_values.docker_tag,
                version: setup_values.cmk_version,
                distro: distro,
                branch_name: setup_values.safe_branch_name,
                make_target: "${make_target}",
                test_filter: params.TEST_FILTER,
                faked_artifacts: fake_artifacts,
                force_build: force_build,
                disable_cache: disable_cache,
                // ultimatemt can hit 120min during the nightly runs (without wait time)
                // runs of heavy chain are around 45-90min depending on the edition
                // using FoS of 3
                timeout: 360,
            ]);
        }
    }

    stage("Process test reports") {
        // In k8s the generated JUnit files need to be created on workspace level to avoid
        // Cannot create directory '<JOB_NAME>/checkout/generatedJUnitFiles/<RANDOM_HASH>'
        // See also Change-Id: Id7495a6bf311d77adec239d44be243aebb07b2cf
        xunit([Custom(
            customXSL: "${checkout_dir}/buildscripts/scripts/schema/pytest-xunit.xsl",
            deleteOutputFiles: true,
            failIfNotNew: false,
            pattern: "checkout/test-results/**/junit.xml",
            skipNoTestFiles: false,
            stopProcessingIfError: true
        )]);
    }
}

return this;
