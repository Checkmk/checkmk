#!groovy

/// file: tests_helper.groovy

// execute tests, catch error and output log
def execute_test(Map config = [:]) {
    // update the default map content with the user provided config content
    // new key/value of provided map is automatically added to the defaultDict
    def defaultDict = [
        name: "",
        cmd: "",
        output_file: "",
    ] << config;

    stage("Run ${defaultDict.name}") {
        // catch any error, set stage + build result to failure,
        // but continue in order to execute the publishIssues function
        catchError(buildResult: 'FAILURE', stageResult: 'FAILURE') {
            def cmd = defaultDict.cmd;
            if (defaultDict.output_file) {
                cmd += " 2>&1 | tee ${defaultDict.output_file}";
            }
            sh("""
                set -o pipefail
                ${cmd}
            """);
        }
    }
}

// create issues parser
// in case 'as_stage' is set false, the parser list will be returned
// otherwise a publish issue stage is created
/* groovylint-disable MethodSize, LineLength */
def analyse_issues(result_check_type, result_check_file_pattern, as_stage=true) {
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
            issues.add(scanForIssues(
                tool: junitParser(
                    pattern: "${result_check_file_pattern}"
                )
            ));
            break;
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
def publish_issue_stages(issues) {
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
def registry_credentials_id(edition) {
    switch(edition) {
        case "cloud":
        case "managed":
        case "raw":
            return "11fb3d5f-e44e-4f33-a651-274227cc48ab";
        case "enterprise":
            return "registry.checkmk.com";
        case "saas":
            return "nexus";
        default:
            throw new Exception("Cannot provide registry credentials id for edition '${edition}'");     // groovylint-disable ThrowException
    }
}

def assert_fips_testing(use_case, node_labels) {
    if (use_case == "fips" && !node_labels.contains("fips")) {
        throw new Exception("FIPS testing requested but we're not running on a fips node.");
    }
}

return this;
