#!groovy

/// file: tests_helper.groovy

// execute tests, catch error and output log
// General parameters
// @name: The name of the stage to run all of this in
// @container_name: The container to use in k8s other than the default "minimal-ubuntu-checkmk-<BRANCH>"
// @disable_hot_cache: Disable the hot cache usage
//
// Archive related parameters
// @output_file: A single output file which will contain the output of cmd captured by tee. It will be archived
// @archive_pattern: A pattern of files or folders to archive after executing cmd or callback
//
// Execution specific parameters
// @cmd: The bash command to execute
// @callback: A groovy function callback to call after a may specified cmd
//
// Credentials specific patterns
// @creds_files: List of Maps, each map has to contain the keys location and credentialsId
// @creds_usernames: List of Maps, each map has to contain the keys location and credentialsId
// @location: Target location of a credential as file
// @credentialsId: Name of a Jenkins username/password or file credential ID to use, together with location
// @creds_env: List of credential bindings, each has to contain the variable name and credentialsId
//
void execute_test(Map config = [:]) {
    def artifacts_helper = load("${checkout_dir}/buildscripts/scripts/utils/upload_artifacts.groovy");
    def versioning = load("${checkout_dir}/buildscripts/scripts/utils/versioning.groovy");
    def safe_branch_name = versioning.safe_branch_name();

    // The branch-specific part must not contain dots (e.g. 2.5.0),
    // because this results in an invalid branch name.
    // The pod templates uses - instead.
    def container_safe_branch_name = safe_branch_name.replace(".", "-");

    // update the default map content with the user provided config content
    // new key/value of provided map is automatically added to the defaultDict
    def defaultDict = [
        name: "",
        cmd: "",
        output_file: "",
        container_name: "minimal-ubuntu-checkmk-${container_safe_branch_name}",
        disable_hot_cache: false,
        creds_env: [],
        creds_files: [],
        creds_usernames: [],
    ] << config;

    stage("Run ${defaultDict.name}") {
        // catch any error, set stage + build result to failure,
        // but continue in order to execute the publishIssues function
        catchError(buildResult: 'FAILURE', stageResult: 'FAILURE') {
            if (defaultDict.output_file) {
                defaultDict.cmd += " 2>&1 | tee ${defaultDict.output_file}";
            }

            if (kubernetes_inherit_from == "UNSET") {
                withCredentialFileAtLocation(creds: defaultDict.creds_files) {
                    withCredentialUsernamePasswordAtLocation(creds: defaultDict.creds_usernames) {
                        withCredentialEnv(creds: defaultDict.creds_env) {
                            run_this(defaultDict);
                        }
                    }
                }
            } else {
                container(defaultDict.container_name) {
                    println("'execute_test' is using k8s container '${defaultDict.container_name}'");
                    artifacts_helper.withHotCache([
                        download_dest: "~",
                        remove_existing_cache: true,
                        target_name: defaultDict.name,
                        cache_prefix: versioning.distro_code(),
                        // When we mount the shared repository cache, we won't pack the repository cache under ~/.cache
                        // into the hot cache and therefore we dont need to consider WORKSPACE and MODULE.bazel.lock
                        files_to_consider: [
                            '.bazelversion',
                            'go.sum',
                            'requirements.txt',
                            'bazel/tools/package.json',
                        ] + (env.MOUNT_SHARED_REPOSITORY_CACHE == "1" ? [] : ['WORKSPACE', 'MODULE.bazel.lock']),
                        disable_hot_cache: env.USE_STASHED_BAZEL_FOLDER == "0" || defaultDict.disable_hot_cache,
                    ]) {
                        withCredentialFileAtLocation(creds: defaultDict.creds_files) {
                            withCredentialUsernamePasswordAtLocation(creds: defaultDict.creds_usernames) {
                                withCredentialEnv(creds: defaultDict.creds_env) {
                                    run_this(defaultDict);
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

// This function does run a specified cmd and/or callback function
// and finally archive any defined output file and/or archive pattern unconditionally
// of the result of the executed command or callback.
void run_this(Map args) {
    try {
        // do not change this order, see test-system-gui-single.groovy
        if (args.cmd) {
            run_sh_command(args.cmd);
        }
        if (args.callback) {
            args.callback(args);
        }
    }
    finally {
        if (args.output_file || args.archive_pattern) {
            def artifacts_to_archive = [
                args.output_file ?: "",
                args.archive_pattern ?: "",
            ].findAll({
                it != ""
            }).join(",");

            if (artifacts_to_archive) {
                archiveArtifacts(
                    allowEmptyArchive: true,
                    artifacts: artifacts_to_archive,
                    fingerprint: true,
                );
            }
        }
    }
}

void run_sh_command(String cmd) {
    sh("""
        set -o pipefail
        ${cmd}
    """);
}

// create issues parser
// in case 'as_stage' is set false, the parser list will be returned
// otherwise a publish issue stage is created
/* groovylint-disable MethodSize, LineLength */
Object analyse_issues(result_check_type, result_check_file_pattern, as_stage=true) {
    def issues = [];
    // ID of a Groovy based warnings parser. The parsers are defined in
    // ansible-config (Jenkins Configuration as Code), see
    // doc/groovy_warnings_parsers.md in checkmk_ci.
    def parserId = '';

    // using the same parser of scanForIssues multiple times in one Jenkins job will cause
    // java.lang.IllegalStateException: ID maven-warnings is already used by another action
    // therefore a unique name can be given to each parser to avoid this issue

    switch (result_check_type) {
        case "BAZELFORMAT":
            parserId = "bazelformat";
            issues.add(scanForIssues(
                tool: groovyScript(
                    parserId: parserId,
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
        case "BAZELLINT":
            parserId = "bazellint";
            issues.add(scanForIssues(
                tool: groovyScript(
                    parserId: parserId,
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
        case "CLANG":
            issues.add(scanForIssues(
                tool: clang(
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
        case "CODENARC":
            issues.add(scanForIssues(
                tool: codeNarc(
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
        case "PRETTIER":
            parserId = "prettier";
            issues.add(scanForIssues(
                tool: groovyScript(
                    parserId: parserId,
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
        case "ESLINT":
            issues.add(scanForIssues(
                tool: esLint(
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
        case "GCC":
            issues.add(scanForIssues(
                tool: gcc(
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
        case "GROOVY":
            parserId = "groovy-lint";
            issues.add(scanForIssues(
                tool: groovyScript(
                    parserId: parserId,
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
        case "JUNIT":
            // The JUnit parser of warnings-ng reports skipped tests as issues, which
            // the "TOTAL" quality gate turns into a failed build. Let xunit judge
            // JUnit results instead: it fails the build on failed tests only.
            publish_junit_results(result_check_file_pattern);
            return issues;
        case "MYPY":
            issues.add(scanForIssues(
                tool: myPy(
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
        case "PYLINT":
            issues.add(scanForIssues(
                tool: pyLint(
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
        case "SARIF":
            issues.add(scanForIssues(
                tool: sarif(
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
        case "SHELLCHECK":
            parserId = "shellcheck";
            issues.add(scanForIssues(
                tool: groovyScript(
                    parserId: parserId,
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
        case "SHELLUNIT":
            parserId = "shellunit";
            issues.add(scanForIssues(
                tool: groovyScript(
                    parserId: parserId,
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
        case "TSJSBUILD":
            parserId = "tsjsbuild";
            issues.add(scanForIssues(
                tool: groovyScript(
                    parserId: parserId,
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
        case "TSJSTYPES":
            parserId = "tsjstypes";
            issues.add(scanForIssues(
                tool: groovyScript(
                    parserId: parserId,
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
        case "RUFFFORMAT":
            parserId = "ruffformat";
            issues.add(scanForIssues(
                tool: groovyScript(
                    parserId: parserId,
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
        default:
            println("No tool defined for RESULT_CHECK_TYPE: ${result_check_type}");
            break;
    }

    if (! as_stage) {
        return issues;
    }
    publish_issue_stages(issues);
}
/* groovylint-enable MethodSize, LineLength */

// publish JUnit results and fail the build if any test failed (skipped tests do not count)
// @pattern: Ant pattern of the result files, relative to the current directory
// @checks_name: Name of the published checks, defaults to the job name
void publish_junit_results(String pattern, String checks_name = "") {
    // Run xunit from the workspace root: it writes its generatedJUnitFiles into the
    // current directory, which is not writable in e.g. the checkout of a k8s pod.
    // Prefix the pattern accordingly (Windows nodes report paths with backslashes).
    def current_dir = pwd().replace("\\", "/");
    def workspace_dir = "${env.WORKSPACE}".replace("\\", "/") + "/";
    def relative_dir = "";
    if (current_dir.startsWith(workspace_dir)) {
        relative_dir = current_dir.substring(workspace_dir.length());
    }
    dir("${env.WORKSPACE}") {
        xunit(
            checksName: checks_name ?: env.JOB_BASE_NAME,
            thresholds: [
                failed(failureThreshold: "0"),
            ],
            tools: [
                Custom(
                    customXSL: "${checkout_dir}/buildscripts/scripts/schema/pytest-xunit.xsl",
                    deleteOutputFiles: false,
                    failIfNotNew: false,
                    pattern: relative_dir ? "${relative_dir}/${pattern}" : pattern,
                    skipNoTestFiles: true,
                    stopProcessingIfError: true,
                )
            ]
        );
    }
}

// pusblish issues stage based on given issue parser(s)
void publish_issue_stages(issues) {
    if (issues) {
        stage("Publish issues") {
            publishIssues(
                issues: issues,
                trendChartType: "TOOLS_ONLY",
                qualityGates: [[
                    threshold: 1,
                    type: "TOTAL",
                    unstable: false,
                ]],
            );
        }
    }
    else {
        println("WARNING: No issue parsers given");
    }
}

// Get registry credentials for a specific edition
String registry_credentials_id(edition) {
    switch (edition) {
        case "ultimate":
        case "ultimatemt":
        case "community":
        case "pro":
            return "11fb3d5f-e44e-4f33-a651-274227cc48ab";
        case "cloud":
            return "nexus";
        default:
            throw new Exception("Cannot provide registry credentials id for edition '${edition}'");     // groovylint-disable ThrowException
    }
}

void assert_fips_testing(use_case, node_labels) {
    if (use_case == "fips" && !node_labels.contains("fips")) {
        throw new Exception("FIPS testing requested but we're not running on a fips node.");
    }
}

return this;
