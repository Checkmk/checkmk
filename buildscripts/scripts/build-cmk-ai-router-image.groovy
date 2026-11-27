#!groovy

/// file: build-cmk-ai-router-image.groovy

// Tests the container image of the AI Router and pushes it to the internal registry.
// A changed image gets the next version tag. A run with an unchanged image
// changes nothing in the registry.

void main() {
    check_environment_variables([
        "CONTAINER_REGISTRY_URL",
    ]);

    def versioning = load("${checkout_dir}/buildscripts/scripts/utils/versioning.groovy");

    def safe_branch_name = versioning.safe_branch_name();
    def package_targets = "//non-free/packages/cmk-ai-router/...";
    def release_target = "//non-free/packages/cmk-ai-router:image_release";
    def docker_config_folder = "${checkout_dir}/.docker";

    print(
        """
        |===== CONFIGURATION ===============================
        |checkout_dir:............. │${checkout_dir}│
        |CONTAINER_REGISTRY_URL:... │${CONTAINER_REGISTRY_URL}│
        |release_target:........... │${release_target}│
        |safe_branch_name:......... │${safe_branch_name}│
        |===================================================
        """.stripMargin());

    // The AI Router has one version only, and Checkmk branches do not apply to it.
    def is_on_master_branch = safe_branch_name == "master";

    dir(checkout_dir) {
        inside_container() {
            smart_stage(
                name: "Test image",
                condition: is_on_master_branch,
            ) {
                sh("bazel test ${package_targets}");
            }

            smart_stage(
                name: "Push image to container registry",
                condition: is_on_master_branch,
            ) {
                withHarborCredentials {
                    withEnv([
                        "DOCKER_CONFIG=${docker_config_folder}",
                        "REGISTRY=${CONTAINER_REGISTRY}",
                    ]) {
                        try {
                            // The shell reads the credentials from the environment, so
                            // they are not part of the command that Jenkins logs.
                            sh('''
                                mkdir -p "$DOCKER_CONFIG"
                                auth="$(printf '%s:%s' "$HARBOR_USERNAME" "$HARBOR_PASSWORD" | base64 --wrap=0)"
                                printf '{"auths":{"%s":{"auth":"%s"}}}' "$REGISTRY" "$auth" > "$DOCKER_CONFIG/config.json"
                            ''');
                            sh("bazel run ${release_target}");
                        } finally {
                            sh('rm -rf "$DOCKER_CONFIG"');
                        }
                    }
                }
            }
        }
    }
}

return this;
