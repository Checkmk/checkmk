#!groovy

/// file: test-system-update-single.groovy

String build_make_target(edition, cross_edition_target="") {
    switch (edition) {
        // The make targets are written without the -docker suffix in tests/run_tests.sh and
        // non-free/nonfree_tests/run_tests.sh.
        case 'cloud':
            return "test-system-update-cloud";
        case 'community':
            switch (cross_edition_target) {
                case 'ultimate':
                    return "test-system-update-cross-edition-community-to-ultimate";
                case 'pro':
                    return "test-system-update-cross-edition-community-to-pro";
                default:
                    return "test-system-update-community";
            }
        case 'pro':
            switch (cross_edition_target) {
                case 'ultimate':
                    return "test-system-update-cross-edition-pro-to-ultimate";
                case 'ultimatemt':
                    return "test-system-update-cross-edition-pro-to-ultimatemt";
                default:
                    return "test-system-update-pro";
            }
        case 'ultimate':
            return "test-system-update-ultimate";
        case 'ultimatemt':
            return "test-system-update-ultimatemt";
        default:
            error("The update tests are not yet enabled for edition: " + edition);
    }
}

void main() {
    check_job_parameters([
        "CIPARAM_OVERRIDE_DOCKER_TAG_BUILD",  // the docker tag to use for building and testing, forwarded to packages build job
        ["DISTRO", true],  // the testees package distro string (e.g. 'ubuntu-24.04')
        ["EDITION", true],  // the testees package long edition string (e.g. 'pro')
        "FAKE_ARTIFACTS",
        "TEST_FILTER",  // a filter string to select which tests to run
        "VERSION",
    ]);

    check_environment_variables([
        "CROSS_EDITION_TARGET",
        "EDITION",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_SDK_DISABLED",
    ]);

    def helper = load("${checkout_dir}/buildscripts/scripts/utils/test_helper.groovy");
    def single_tests = load("${checkout_dir}/buildscripts/scripts/utils/single_tests.groovy");

    def cross_edition_target = params.CROSS_EDITION_TARGET ?: "";
    def disable_cache = params.DISABLE_CACHE;
    def disable_signing = params.DISABLE_CMK_DISTRO_PACKAGE_SIGNING;
    def distro = params.DISTRO;
    def edition = params.EDITION;
    def fake_artifacts = params.FAKE_ARTIFACTS;
    def force_build = params.DISABLE_JENKINS_CACHE == true;

    def download_dir = "package_download";
    def test_results_dir = "test-results";

    if (cross_edition_target) {
        // see CMK-18366
        distro = "ubuntu-24.04";
    }
    def make_target = build_make_target(edition, cross_edition_target);
    // Only the community update tests are below tests/, the others below non-free/nonfree_tests/.
    def run_tests_script = edition == "community" ? "tests/run_tests.sh" : "non-free/nonfree_tests/run_tests.sh";

    def setup_values = single_tests.common_prepare(
        version: params.VERSION,
        make_target: make_target,
        docker_tag: params.CIPARAM_OVERRIDE_DOCKER_TAG_BUILD
    );

    dir("${checkout_dir}") {
        stage("Fetch Checkmk package") {
            single_tests.fetch_package(
                bisect_comment: params.CIPARAM_BISECT_COMMENT,
                disable_cache: disable_cache,
                disable_signing: disable_signing,
                distro: distro,
                docker_tag: setup_values.docker_tag,
                download_dir: download_dir,
                // use the cross edition target or fall back to the value of edition
                edition: cross_edition_target ?: edition,
                fake_artifacts: fake_artifacts,
                force_build: force_build,
                safe_branch_name: setup_values.safe_branch_name,
            );
        }

        helper.execute_test([
            // k8s specific configs
            name: "${make_target}",
            container_name: "this-distro-container",
            callback: single_tests.&run_make_target_k8s,

            // test environment specific configs
            disable_hot_cache: true,
            prepare_fake_git_overlay: true,
            creds_usernames: [
                [credentialsId: "cmk-credentials", location: "/etc/.cmk-credentials"],
            ],

            // test specific configs
            result_path: "${checkout_dir}/test-results/${distro}",
            archive_pattern: "${test_results_dir}/**",
            edition: cross_edition_target ?: edition,
            docker_tag: setup_values.docker_tag,
            version: setup_values.cmk_version,
            distro: distro,
            branch_name: setup_values.safe_branch_name,
            make_target: "${make_target}",
            run_tests_script: run_tests_script,
            test_filter: params.TEST_FILTER,
            faked_artifacts: fake_artifacts,
            // ultimate can hit 40min during the nightly runs (without wait time)
            // runs of heavy chain are around 10-30min depending on the edition
            // using FoS of 3
            timeout: 120,
        ]);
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
