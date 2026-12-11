#!groovy

/// file: test-system-agent-updates.groovy

/// Runs non-free/nonfree_tests/system/agent_updates/. The job starts a sibling container on the
/// host docker daemon, so it runs on a classic build node rather than in a k8s pod.
void main() {
    check_job_parameters([
        "CIPARAM_OVERRIDE_DOCKER_TAG_BUILD",  // the docker tag to use for building and testing, forwarded to packages build job
        ["DISTRO", true],  // the testees package distro string (e.g. 'ubuntu-24.04')
        ["EDITION", true],  // the testees package long edition string (e.g. 'pro')
        "FAKE_ARTIFACTS",
        "TEST_FILTER",  // a filter string to select which tests to run
    ]);

    check_environment_variables([
        "CONTAINER_REGISTRY_URL",
    ]);

    def single_tests = load("${checkout_dir}/buildscripts/scripts/utils/single_tests.groovy");
    def helper = load("${checkout_dir}/buildscripts/scripts/utils/test_helper.groovy");

    def disable_cache = params.DISABLE_CACHE;
    def disable_signing = params.DISABLE_CMK_DISTRO_PACKAGE_SIGNING;
    def distro = params.DISTRO;
    def edition = params.EDITION;
    def fake_artifacts = params.FAKE_ARTIFACTS;
    def force_build = params.DISABLE_JENKINS_CACHE == true;

    def download_dir = "package_download";
    def make_target = "test-system-agent-updates-docker";
    def result_dir = "test-results";

    def setup_values = single_tests.common_prepare(
        version: "daily",
        make_target: make_target,
        docker_tag: params.CIPARAM_OVERRIDE_DOCKER_TAG_BUILD
    );

    dir("${checkout_dir}") {
        stage("Prepare workspace") {
            sh("""
                rm -rf ${result_dir} ${download_dir}
                mkdir -p ${result_dir} ${download_dir}
            """);
        }

        stage("Fetch Checkmk package") {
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

        inside_container(
            args: [
                "--env HOME=/home/jenkins",
            ],
            set_docker_group_id: true,
            ulimit_nofile: 1024,
            mount_credentials: true,
            privileged: true,
        ) {
            try {
                helper.execute_test([
                    name: "`make ${make_target}`",
                    callback: single_tests.&run_make_target,
                    // The tests in windows/ log in to win-agenttest-ci.lan.checkmk.net with this key.
                    // run-dockerized.py copies the key file into the test container.
                    creds_env: [
                        sshUserPrivateKey(
                            credentialsId: "jenkins-oracle-win-ssh-key",
                            keyFileVariable: "WINDOWS_HOST_SSH_KEY_FILE"),
                    ],
                    result_path: "${checkout_dir}/${result_dir}/${distro}",
                    edition: edition,
                    docker_tag: setup_values.docker_tag,
                    version: setup_values.cmk_version,
                    distro: distro,
                    branch_name: setup_values.safe_branch_name,
                    make_target: make_target,
                    run_tests_script: "non-free/nonfree_tests/run_tests.sh",
                    test_filter: params.TEST_FILTER,
                    faked_artifacts: fake_artifacts,
                    // Covers the pytest session (--session-timeout 3600 in run_tests.sh) and the setup
                    // of the container around it.
                    timeout: 75,
                ]);
            } finally {
                stage("Archive / process test reports") {
                    single_tests.archive_and_process_reports(test_results: "${result_dir}/**");
                }
            }
        }
    }
}

return this;
