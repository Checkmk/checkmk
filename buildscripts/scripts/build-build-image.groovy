#!groovy

/// file: build-build-image.groovy

// groovylint-disable MethodSize
void main() {
    check_job_parameters([
        "BUILD_IMAGE_WITHOUT_CACHE",
        "CIPARAM_OVERRIDE_DOCKER_TAG_BUILD",
        "DISTRO",
        "PUBLISH_IMAGES",
    ]);

    check_environment_variables([
        "ARTIFACT_STORAGE",
        "NEXUS_ARCHIVES_URL",
    ]);

    def package_helper = load("${checkout_dir}/buildscripts/scripts/utils/package_helper.groovy");
    def single_tests = load("${checkout_dir}/buildscripts/scripts/utils/single_tests.groovy");
    def versioning = load("${checkout_dir}/buildscripts/scripts/utils/versioning.groovy");

    def all_distros = [];
    def distro = "";
    def safe_branch_name = versioning.safe_branch_name();
    def branch_version = versioning.get_branch_version(checkout_dir);
    inside_container_minimal(safe_branch_name: safe_branch_name) {
        all_distros = versioning.get_distros(override: "all")
        distro = versioning.get_distros(edition: "all", use_case: "all", override: params.DISTRO);
        if (distro.size() == 1) {
            distro = distro[0];
        } else {
            raise("This is a SINGLE distro building job, can not build for ${distro.size()}: ${distro}");
        }
    }

    def vers_tag = params.CIPARAM_OVERRIDE_DOCKER_TAG_BUILD ?: versioning.get_docker_tag(checkout_dir);
    def publish_images = params.PUBLISH_IMAGES == true;

    def branch_base_folder = package_helper.branch_base_folder(true);
    def distro_base_image_id = "";
    def docker_build_args = "";
    def image_name = "";
    // the following images are special ones required for k8s
    def special_image_details = [
        "minimal-alpine-bash-git": [
            "tag_name": "minimal-alpine-bash-git",
            "image_alias_name": "IMAGE_ALPINE_3_22",
            "docker_file_path": "buildscripts/infrastructure/build-nodes/bootstrap/Dockerfile",
        ],
        "minimal-ubuntu-checkmk": [
            "tag_name": "minimal-ubuntu-checkmk-${safe_branch_name}",
            "image_alias_name": "IMAGE_UBUNTU_24_04",
            "docker_file_path": "buildscripts/infrastructure/build-nodes/minimal/Dockerfile",
        ],
        "minimal-alpine-python-checkmk": [
            "tag_name": "minimal-alpine-python-checkmk-${safe_branch_name}",
            "image_alias_name": "IMAGE_PYTHON_3_14",
            "docker_file_path": "buildscripts/scripts/Dockerfile",
        ],
        // centos:6 is EOL and has no docker_image_aliases entry, hence
        // base_image instead of image_alias_name. tag_name is fixed (not
        // branch-suffixed): Bazel pins this image by digest at one name
        // (see oci.MODULE.bazel).
        "cmk-update-agent": [
            "tag_name": "cmk-update-agent-toolchain-${safe_branch_name}",
            "base_image": "${env.CONTAINER_REGISTRY}/ci-build-images/centos:6",
            "docker_file_path": "non-free/packages/cmk-update-agent/Dockerfile",
        ],
    ];
    def tag_suffix = branch_base_folder.startsWith("Testing") ? "-testing" : "";
    /// The image the system test shards of the medium chain run in, one per run,
    /// built in two steps (see system-test-image/):
    /// - system_test_env_image: the checkout and its venv, pushed as
    ///   mc-system-tests:<run>-env. Needs no package, so the medium chain builds
    ///   it while it builds the package.
    /// - system_test_image: that image with the package the medium chain
    ///   pre-built installed, pushed as mc-system-tests:<run>.
    /// Both in one repository, so the second push only uploads the new layers.
    /// See trigger-pre-submit-test-cascade-medium.groovy, which names the run in
    /// CIPARAM_OVERRIDE_DOCKER_TAG_BUILD and builds the package for this distro.
    def system_test_image = "mc-system-tests";
    def system_test_env_image = "mc-system-tests-env";
    def system_test_distro = "ubuntu-24.04";
    def system_test_context = "${env.WORKSPACE}/mc-system-tests-context";
    def system_test_commit = "";

    print(
        """
        |===== CONFIGURATION ===============================
        |all_distros:.............. │${all_distros}│
        |distro:................... │${distro}│
        |publish_images:........... │${publish_images}│
        |vers_tag:................. │${vers_tag}│
        |safe_branch_name:......... │${safe_branch_name}│
        |branch_version:........... │${branch_version}│
        |===================================================
        """.stripMargin());

    currentBuild.description += (
        """
        |Building for the following Distro: ${distro}
        |""".stripMargin());

    stage("Prepare workspace") {
        dir("${checkout_dir}") {
            sh("""
                rm -rf temp-build-context
                mkdir temp-build-context
                defines/dev-images/populate-build-context.sh temp-build-context
            """);
        }
    }

    /// The context of the system test environment image, see its Dockerfile:
    /// - git/: the checkout as git has it, .git included (tests/testlib runs git
    ///   commands). Not the checkout directory: its .dockerignore drops .git, and
    ///   untracked files like remote.bazelrc, which holds credentials, must not
    ///   get into the image.
    /// - venv-build/remote.bazelrc: the remote cache for the venv stage only,
    ///   empty when the job has none (DISABLE_CACHE).
    smart_stage(
        name: "Prepare system test environment image context",
        condition: distro == system_test_env_image,
        raiseOnError: true,
    ) {
        if (!params.CIPARAM_OVERRIDE_DOCKER_TAG_BUILD) {
            raise("${system_test_env_image} is built per medium chain run, CIPARAM_OVERRIDE_DOCKER_TAG_BUILD names it");
        }
        dir("${checkout_dir}") {
            inside_container_minimal(safe_branch_name: safe_branch_name) {
                system_test_commit = cmd_output("git rev-parse HEAD");
                sh("""
                    rm -rf '${system_test_context}'
                    mkdir -p '${system_test_context}/git'
                    git checkout-index --all --prefix='${system_test_context}/git/'
                    cp -a .git '${system_test_context}/git/'
                    mkdir -p '${system_test_context}/venv-build'
                    if [ -f remote.bazelrc ]; then
                        cp remote.bazelrc '${system_test_context}/venv-build/'
                    else
                        touch '${system_test_context}/venv-build/remote.bazelrc'
                    fi
                """);
            }
        }
    }

    /// The context of the system test image is empty, see its package.Dockerfile:
    /// the package stays in package_download/ of the checkout, on the workspace
    /// volume, and is only read during the installation (PACKAGE_DIR).
    smart_stage(
        name: "Prepare system test image context",
        condition: distro == system_test_image,
        raiseOnError: true,
    ) {
        if (!params.CIPARAM_OVERRIDE_DOCKER_TAG_BUILD) {
            raise("${system_test_image} is built per medium chain run, CIPARAM_OVERRIDE_DOCKER_TAG_BUILD names it");
        }
        dir("${checkout_dir}") {
            single_tests.fetch_package(
                bisect_comment: params.CIPARAM_BISECT_COMMENT,
                disable_cache: params.DISABLE_CACHE,
                disable_signing: params.DISABLE_CMK_DISTRO_PACKAGE_SIGNING,
                distro: system_test_distro,
                docker_tag: "${safe_branch_name}-latest",
                download_dir: "package_download",
                edition: params.EDITION,
                fake_artifacts: params.FAKE_ARTIFACTS,
                // the package the medium chain built, never another one
                force_build: false,
                safe_branch_name: safe_branch_name,
            );
            inside_container_minimal(safe_branch_name: safe_branch_name) {
                system_test_commit = cmd_output("git rev-parse HEAD");
                sh("""
                    rm -rf '${system_test_context}'
                    mkdir -p '${system_test_context}'
                """);
            }
        }
    }

    withCredentials([
        usernamePassword(
            credentialsId: 'nexus',
            usernameVariable: 'NEXUS_USERNAME',
            passwordVariable: 'NEXUS_PASSWORD'),
        usernamePassword(
            credentialsId: 'harbor',
            usernameVariable: 'HARBOR_USERNAME',
            passwordVariable: 'HARBOR_PASSWORD'),
    ]) {
        smart_stage(
            name: "Build ${distro}",
            raiseOnError: true,
        ) {
            if (distro in all_distros) {
                def real_distro_name = "";
                dir("${checkout_dir}") {
                    inside_container_minimal(safe_branch_name: safe_branch_name) {
                        real_distro_name = cmd_output(
                            "basename \$(realpath buildscripts/infrastructure/build-nodes/${distro})"
                        );
                        // if "kubernetes_inherit_from" is not UNSET, the script will be called with "--no-docker"
                        distro_base_image_id = resolve_docker_image_alias(
                            "IMAGE_${real_distro_name.toUpperCase().replaceAll('\\.', '_').replaceAll('-', '_')}"
                        );
                    }
                }

                image_name = "${distro}:${vers_tag}${tag_suffix}";
                def distro_mk_file_name = "${real_distro_name.toUpperCase().replaceAll('-', '_')}.mk";

                docker_build_args = (""
                    + " --build-arg DISTRO_IMAGE_BASE='${distro_base_image_id}'"
                    + " --build-arg DISTRO_MK_FILE='${distro_mk_file_name}'"
                    + " --build-arg DISTRO='${distro}'"
                    + " --build-arg VERS_TAG='${vers_tag}'"
                    + " --build-arg BRANCH_VERSION='${branch_version}'"

                    + " --build-arg CONTAINER_REGISTRY='${env.CONTAINER_REGISTRY}'"
                    + " --build-arg NEXUS_ARCHIVES_URL='${env.NEXUS_ARCHIVES_URL}'"
                    + " --build-arg NEXUS_USERNAME='${NEXUS_USERNAME}'"
                    + " --build-arg NEXUS_PASSWORD='${NEXUS_PASSWORD}'"
                    + " --build-arg ARTIFACT_STORAGE='${env.ARTIFACT_STORAGE}'"

                    + " --dockerfile 'buildscripts/infrastructure/build-nodes/${distro}/Dockerfile'"
                    + " --context temp-build-context"

                    + " --destination ${env.CONTAINER_REGISTRY}/ci-build-images/${image_name}"
                );

                if ((safe_branch_name ==~ /master|\d+\.\d+(\.\d+)?/) && ("${params.CIPARAM_OVERRIDE_DOCKER_TAG_BUILD}" == "")) {
                    /* groovylint-disable LineLength */
                    docker_build_args += " --destination ${env.CONTAINER_REGISTRY}/ci-build-images/${distro}:${safe_branch_name}-latest${tag_suffix}"
                    /* groovylint-enable LineLength */
                }
            } else if (distro in special_image_details) {
                def details = special_image_details[distro];
                if (details.base_image) {
                    distro_base_image_id = details.base_image;
                } else {
                    inside_container_minimal(safe_branch_name: safe_branch_name) {
                        distro_base_image_id = resolve_docker_image_alias(details.image_alias_name);
                    }
                }

                image_name = "${details.tag_name}${tag_suffix}"

                docker_build_args = (""
                    + " --build-arg IMAGE_BASE='${distro_base_image_id}'"

                    + " --build-arg CONTAINER_REGISTRY='${env.CONTAINER_REGISTRY}'"
                    + " --build-arg NEXUS_ARCHIVES_URL='${env.NEXUS_ARCHIVES_URL}'"
                    + " --build-arg NEXUS_USERNAME='${NEXUS_USERNAME}'"
                    + " --build-arg NEXUS_PASSWORD='${NEXUS_PASSWORD}'"
                    + " --build-arg ARTIFACT_STORAGE='${env.ARTIFACT_STORAGE}'"

                    + " --dockerfile '${details.docker_file_path}'"
                    + " --context ./"

                    + " --destination ${env.CONTAINER_REGISTRY}/ci-build-images/${image_name}"
                    + " --destination ${env.CONTAINER_REGISTRY}/ci-build-images/${details.tag_name}:latest${tag_suffix}"
                );
                if (distro == "cmk-update-agent") {
                    docker_build_args += " --destination ${env.CONTAINER_REGISTRY}/ci-build-images/${details.tag_name}:${build_date}";
                }
            } else if (distro == system_test_env_image) {
                // per run, no "latest" and no suffix: the tag is unique already.
                // In the repository of system_test_image, see above.
                image_name = "${system_test_image}:${vers_tag}-env";
                distro_base_image_id = "${env.CONTAINER_REGISTRY}/ci-build-images/${system_test_distro}:${safe_branch_name}-latest";

                docker_build_args = (""
                    + " --build-arg IMAGE_BASE='${distro_base_image_id}'"
                    // the Bazel mirror of the CI pods, for the venv stage
                    + " --build-arg BAZELISK_BASE_URL='${env.BAZELISK_BASE_URL ?: ""}'"
                    + " --label com.checkmk.git_commit_sha='${system_test_commit}'"

                    + " --dockerfile '${checkout_dir}/buildscripts/infrastructure/build-nodes/system-test-image/Dockerfile'"
                    + " --context '${system_test_context}'"

                    + " --destination ${env.CONTAINER_REGISTRY}/ci-build-images/${image_name}"
                );
            } else if (distro == system_test_image) {
                def cmk_version = versioning.strip_rc_number_from_version(
                    versioning.get_cmk_version(safe_branch_name, branch_version, "daily")
                );
                // per run, no "latest" and no suffix: the tag is unique already
                image_name = "${system_test_image}:${vers_tag}";
                // the environment image the medium chain built for this run
                distro_base_image_id = "${env.CONTAINER_REGISTRY}/ci-build-images/${system_test_image}:${vers_tag}-env";

                docker_build_args = (""
                    + " --build-arg ENV_IMAGE='${distro_base_image_id}'"
                    + " --build-arg EDITION='${params.EDITION}'"
                    + " --build-arg VERSION='${cmk_version}'"
                    + " --build-arg BRANCH='${safe_branch_name}'"
                    // read in place, not copied into the image
                    + " --build-arg PACKAGE_DIR='${checkout_dir}/package_download'"
                    + " --label com.checkmk.git_commit_sha='${system_test_commit}'"

                    + " --dockerfile '${checkout_dir}/buildscripts/infrastructure/build-nodes/system-test-image/package.Dockerfile'"
                    + " --context '${system_test_context}'"

                    + " --destination ${env.CONTAINER_REGISTRY}/ci-build-images/${image_name}"
                );
            } else if (distro == "reference-image") {
                // use the a few moments earlier built image
                def reference_distro = "ubuntu-24.04";
                def tag_name = "testing-${reference_distro}-checkmk-${safe_branch_name}:latest-with-docker${tag_suffix}";
                image_name = "${reference_distro}:${safe_branch_name}-latest";
                distro_base_image_id = "${env.CONTAINER_REGISTRY}/ci-build-images/${image_name}";

                docker_build_args = (""
                    + " --build-arg BASE_BUILD_IMAGE='${distro_base_image_id}'"

                    + " --dockerfile 'defines/dev-images/reference/Dockerfile'"
                    + " --context temp-build-context"

                    + " --destination ${env.CONTAINER_REGISTRY}/ci-build-images/${tag_name}"
                );
            } else if (distro == "testing-image") {
                // use the a few moments earlier built image
                def testing_distro = "ubuntu-24.04";
                def tag_name = "testing-${testing_distro}-checkmk-${safe_branch_name}";
                image_name = "${testing_distro}:${safe_branch_name}-latest";
                distro_base_image_id = "${env.CONTAINER_REGISTRY}/ci-build-images/${image_name}";

                docker_build_args = (""
                    + " --build-arg IMAGE_BASE='${distro_base_image_id}'"
                    + " --build-arg DISTRO='${testing_distro}'"

                    + " --dockerfile 'buildscripts/infrastructure/build-nodes/testing/Dockerfile'"
                    + " --context temp-build-context"

                    + " --destination ${env.CONTAINER_REGISTRY}/ci-build-images/${image_name}"
                    + " --destination ${env.CONTAINER_REGISTRY}/ci-build-images/${tag_name}:latest${tag_suffix}"
                );
            } else if (distro == "deb-package-signer") {
                // use the a few moments earlier built image
                def signing_distro = "ubuntu-22.04";
                def tag_name = "deb-package-signer-${safe_branch_name}";
                image_name = "deb-package-signer-${safe_branch_name}:latest";
                distro_base_image_id = "${env.CONTAINER_REGISTRY}/ci-build-images/${signing_distro}:${safe_branch_name}-latest";

                docker_build_args = (""
                    + " --build-arg IMAGE_BASE='${distro_base_image_id}'"

                    + " --dockerfile 'buildscripts/infrastructure/build-nodes/package-signing/Dockerfile'"
                    + " --context temp-build-context"

                    + " --destination ${env.CONTAINER_REGISTRY}/ci-build-images/${tag_name}:latest${tag_suffix}"
                );
            } else {
                raise("Unknown distro: ${distro}");
            }

            if (params.BUILD_IMAGE_WITHOUT_CACHE) {
                println("No cache is used for building ${image_name}");
            } else {
                docker_build_args += " --cache-run-layers --cache-copy-layers";
            }

            if (publish_images) {
                // make it more robust to outages or overload situations
                docker_build_args += " --push-retry 3";
            } else {
                docker_build_args += " --no-push";
                println("Skipping upload for ${image_name}");
            }

            println("docker_build_args: ${docker_build_args}");

            dir("${checkout_dir}") {
                container("kaniko-alpine") {
                    // as soon as the container is left, the docker config file is gone
                    // create the docker auth file
                    /* groovylint-disable LineLength */
                    sh("""#!/bin/sh
                        echo '{"auths":{"${docker_registry_no_http}":{"username":"${NEXUS_USERNAME}","password":"${NEXUS_PASSWORD}"}, "${env.CONTAINER_REGISTRY}":{"username":"${HARBOR_USERNAME}","password":"${HARBOR_PASSWORD}"}}}' > /kaniko/.docker/config.json
                    """);
                    /* groovylint-enable LineLength */

                    sh("""#!/bin/sh
                        /kaniko/executor ${docker_build_args}
                    """);
                }
            }
        }
    }
}

return this;
