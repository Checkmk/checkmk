#!groovy

/// file: rebuild-cmk-image.groovy

/// Rebuild the released Checkmk Docker images of this branch with current Ubuntu packages.
///
/// For every edition, the version that <branch>-latest points to is built again from the
/// source tar.gz and package of its release. The rebuild is published (tag
/// <version>_<YYYYMMDD>.<build number>, <branch>-latest, latest if it points to this version,
/// tar ball and BOM in the release directory) only if it fixes vulnerabilities of the
/// published image: HIGH or CRITICAL ones on every run, any severity on Mondays (UTC), or
/// when FORCE_PUBLISH is set. See buildscripts/scripts/docker_rebuild.py.
///
/// Runs in the pod template master-docker-sidecar: the steps run in the job's own container and
/// use the pod's rootless Docker daemon, no docker-in-docker. Its $HOME starts empty, so the job
/// logs in to the registries itself. `docker run -v` only sees the workspace and $HOME.

/* groovylint-disable MethodSize */
void main() {
    check_job_parameters([
        // Empty: all editions, the version <branch>-latest points to
        "EDITIONS",
        "VERSION",
        ["PUBLISH", true],
        ["FORCE_PUBLISH", true],
    ]);

    check_environment_variables([
        "CONTAINER_REGISTRY",
    ]);

    def versioning = load("${checkout_dir}/buildscripts/scripts/utils/versioning.groovy");
    def artifacts_helper = load("${checkout_dir}/buildscripts/scripts/utils/upload_artifacts.groovy");
    def test_helper = load("${checkout_dir}/buildscripts/scripts/utils/test_helper.groovy");

    def branch_version = versioning.get_branch_version(checkout_dir);
    def weekly = output("date -u +%u") == "1";
    def publish = params.PUBLISH == true;
    def force_publish = params.FORCE_PUBLISH == true;
    def package_dir = "${checkout_dir}/download";
    def trivy_image = "${env.CONTAINER_REGISTRY}/ci-build-images/trivy:0.61.1";

    print(
        """
        |===== CONFIGURATION ===============================
        |branch_version:...... │${branch_version}│
        |EDITIONS:............ │${params.EDITIONS}│
        |VERSION:............. │${params.VERSION}│
        |weekly:.............. │${weekly}│
        |publish:............. │${publish}│
        |force_publish:....... │${force_publish}│
        |===================================================
        """.stripMargin());

    def results = [:];
    def failed_editions = [];

    dir("${checkout_dir}") {
        cleanup_directory(package_dir);
        // Internal editions are not on the download server, so their release inputs are gone
        def internal_editions = output("""
            scripts/run-uvenv python -c 'import yaml; print(*yaml.safe_load(open("editions.yml")).get("internal_editions", []))'
        """).split();
        // Not versioning.get_editions(): it runs the system python3, which is too old in the
        // job's container, and returns no editions instead of failing
        def all_editions = output("""
            scripts/run-uvenv python buildscripts/scripts/get_distros.py --editions_file editions.yml editions
        """).split();
        def editions = (
            params.EDITIONS?.trim() ? params.EDITIONS.split(",").collect { it.trim() } : all_editions
        ).findAll { !(it in internal_editions) };
        print("Editions to rebuild: ${editions}");
        if (!editions) {
            error("No editions to rebuild");
        }

        editions.each { edition ->
            withCredentials([
                usernamePassword(
                    credentialsId: test_helper.registry_credentials_id(edition),
                    passwordVariable: 'DOCKER_PASSPHRASE',
                    usernameVariable: 'DOCKER_USERNAME'),
                usernamePassword(
                    credentialsId: 'harbor',
                    passwordVariable: 'HARBOR_PASSWORD',
                    usernameVariable: 'HARBOR_USERNAME'),
            ]) {
                // One edition failing (e.g. a missing file) must not keep the others
                // from getting their fixes
                // Images of this run, removed from the node afterwards
                def built_images = [];
                try {
                    results[edition] = rebuild_edition(
                        edition: edition,
                        branch_version: branch_version,
                        package_dir: package_dir,
                        trivy_image: trivy_image,
                        weekly: weekly,
                        publish: publish,
                        force_publish: force_publish,
                        artifacts_helper: artifacts_helper,
                        versioning: versioning,
                        built_images: built_images,
                    );
                } catch (org.jenkinsci.plugins.workflow.steps.FlowInterruptedException exc) {
                    // Aborted or timed out: no further edition is built or published
                    throw exc;
                } catch (Exception exc) {   // groovylint-disable CatchException
                    print("${edition}: failed: ${exc}");
                    results[edition] = "FAILED: ${exc.message}";
                    failed_editions.add(edition);
                } finally {
                    remove_images(built_images);
                }
            }
        }
    }

    currentBuild.description = results.collect { edition, result -> "${edition}: ${result}" }.join("<br>");
    if (failed_editions) {
        error("Rebuild failed for ${failed_editions.join(', ')}");
    }
}

/// stdout of a command, fails the build if the command fails (unlike cmd_output)
String output(String cmd) {
    return sh(script: cmd, returnStdout: true).trim();
}

/// Removes images from the node, with all their tags (pushed or not)
void remove_images(List<String> image_refs) {
    image_refs.each { image_ref ->
        sh("docker image rm --force \$(docker image inspect --format '{{.Id}}' ${image_ref}) || true");
    }
}

/// The image the moving tags point to on Docker Hub: its version label and digest
Map inspect_published(String repository, String tag) {
    def ref = "${repository}:${tag}";
    return [
        version: output(
            "docker buildx imagetools inspect ${ref} --format '{{index .Image.Config.Labels \"org.opencontainers.image.version\"}}'"
        ),
        digest: output("docker buildx imagetools inspect ${ref} --format '{{.Manifest.Digest}}'"),
    ];
}

/// Like inspect_published, but empty values if the tag does not exist (e.g. no "latest")
Map inspect_optional(String repository, String tag) {
    def status = sh(
        script: "docker buildx imagetools inspect ${repository}:${tag} > /dev/null 2>&1", returnStatus: true
    );
    return status == 0 ? inspect_published(repository, tag) : [version: "", digest: ""];
}

/// The version without build metadata ("2.5.0p23+security" -> "2.5.0p23"), as in the file names
String plain_version(String version) {
    return version.replaceFirst(/\+.*/, "");
}

/* groovylint-disable MethodSize */
String rebuild_edition(Map args) {
    def edition = args.edition;
    def repository = "checkmk/check-mk-${edition}";
    def result = "";

    stage("${edition}: published image") {
        sh('echo "${DOCKER_PASSPHRASE}" | docker login --username "${DOCKER_USERNAME}" --password-stdin');
        // For the trivy image
        sh("""echo "\${HARBOR_PASSWORD}" | docker login ${env.CONTAINER_REGISTRY} --username "\${HARBOR_USERNAME}" --password-stdin""");
    }
    // A branch without a release (e.g. master before its first release) has nothing to rebuild
    def published = inspect_optional(repository, "${args.branch_version}-latest");
    if (!published.digest) {
        print("${edition}: ${repository}:${args.branch_version}-latest does not exist, nothing to rebuild");
        return "no release of ${args.branch_version} yet";
    }
    def published_version = plain_version(published.version);
    def version = plain_version(params.VERSION?.trim() ?: published_version);
    if (!version) {
        error("${repository}:${args.branch_version}-latest has no version label");
    }
    // The version ends up in shell commands, also on the download server
    if (!(version ==~ /[0-9A-Za-z.-]+/)) {
        error("Refusing to rebuild version '${version}'");
    }
    if (version != published_version) {
        error("${repository}:${args.branch_version}-latest is ${published.version}, not ${version}");
    }
    // "latest" moves along if it points to this version (release or an earlier rebuild)
    def published_latest = inspect_optional(repository, "latest");
    def set_latest = plain_version(published_latest.version) == version;
    // An earlier publish moved <branch>-latest, but failed before "latest" followed: publish
    // again, a comparison with <branch>-latest would find nothing fixed
    def complete_earlier_publish = set_latest && published_latest.digest != published.digest;
    def source_dir = "${args.package_dir}/${version}";
    def work_dir = "${args.package_dir}/work-${edition}";
    print(
        "${edition}: rebuilding ${version} (published ${published.digest}, latest: ${set_latest}, "
        + "complete earlier publish: ${complete_earlier_publish})"
    );

    stage("${edition}: download release") {
        ["check-mk-${edition}-${version}.tar.gz", "check-mk-${edition}-${version}_0.resolute_amd64.deb"].each { file_name ->
            args.artifacts_helper.download_file(
                base_url: "https://download.checkmk.com/checkmk/${version}",
                download_dest: source_dir,
                file_name: file_name,
            );
            if (!args.artifacts_helper.is_hash_verified("${source_dir}/${file_name}")) {
                error("Hash of ${file_name} does not match");
            }
        }
        sh("mkdir -p ${work_dir}");
    }

    stage("${edition}: build") {
        sh("""
            scripts/run-uvenv python \
            buildscripts/scripts/build_cmk_container.py \
            --branch=${args.branch_version} \
            --edition=${edition} \
            --version=${version} \
            --source_path=${source_dir} \
            --build_number=${env.BUILD_NUMBER} \
            --action=rebuild \
            -vvv
        """);
    }
    def tarball_prefix = args.versioning.get_docker_artifact_name(edition, "") - ".tar.gz";
    def tarball = output(
        "cd ${source_dir} && ls ${args.versioning.get_docker_artifact_name(edition, "${version}_*.${env.BUILD_NUMBER}")}"
    );
    def rebuild_tag = tarball - tarball_prefix - ".tar.gz";
    args.built_images.add("${repository}:${rebuild_tag}");
    def bom = args.versioning.get_docker_bom_name(edition, rebuild_tag);

    stage("${edition}: BOM and scans") {
        // Same BOM as for a release, see build-cmk-image.groovy
        sh("""docker run --rm \
            -v ${source_dir}:/work \
            --user "\$(id -u):\$(id -g)" \
            ${args.trivy_image} \
                --cache-dir /tmp/.cache \
                image \
                --scanners "" \
                --format cyclonedx \
                --output /work/${bom} \
                --input /work/${tarball}
        """);
        // Both scans use the same vulnerability database: the second one skips the update.
        // Only Ubuntu packages, the rebuild does not change anything else. A failing scan
        // fails the job, it never counts as "nothing fixed".
        sh("""docker run --rm \
            -v ${source_dir}:/work \
            -v ${work_dir}:/out \
            --user "\$(id -u):\$(id -g)" \
            ${args.trivy_image} \
                --cache-dir /out/trivy-cache \
                image \
                --scanners vuln \
                --pkg-types os \
                --ignore-unfixed \
                --format json \
                --output /out/published.json \
                ${repository}@${published.digest}
        """);
        sh("""docker run --rm \
            -v ${source_dir}:/work \
            -v ${work_dir}:/out \
            --user "\$(id -u):\$(id -g)" \
            ${args.trivy_image} \
                --cache-dir /out/trivy-cache \
                image \
                --skip-db-update \
                --scanners vuln \
                --pkg-types os \
                --ignore-unfixed \
                --format json \
                --output /out/rebuilt.json \
                --input /work/${tarball}
        """);
    }

    stage("${edition}: smoke check") {
        def container = "rebuild-${edition}-${env.BUILD_NUMBER}";
        try {
            sh("docker run --detach --name ${container} ${repository}:${rebuild_tag}");
            // Wait for the GUI: "omd status" succeeds while the site does not exist yet
            sh("""
                for _ in \$(seq 60); do
                    docker exec ${container} curl --fail --silent --output /dev/null \
                        http://localhost:5000/cmk/check_mk/login.py && break
                    sleep 5
                done
                docker exec ${container} curl --fail --silent --show-error --output /dev/null \
                    http://localhost:5000/cmk/check_mk/login.py
                docker exec ${container} omd status
            """);
        } finally {
            sh("docker logs ${container} 2>&1 | tail -50 || true");
            sh("docker rm --force ${container} || true");
        }
    }

    def decision = "";
    stage("${edition}: decide") {
        decision = output("""
            scripts/run-uvenv python buildscripts/scripts/docker_rebuild.py decide \
                --published=${work_dir}/published.json \
                --rebuilt=${work_dir}/rebuilt.json \
                --summary=${work_dir}/summary-${edition}.json \
                ${args.weekly ? '--weekly' : ''} \
                ${args.force_publish || complete_earlier_publish ? '--force' : ''}
        """).readLines()[-1];
        sh("""
            cp ${work_dir}/summary-${edition}.json ${work_dir}/published.json ${work_dir}/rebuilt.json \
                ${source_dir}/${bom} ${args.package_dir}/ || true
        """);
        archiveArtifacts(
            artifacts: "download/summary-${edition}.json, download/${bom}",
            fingerprint: true,
        );
        result = readJSON(file: "${work_dir}/summary-${edition}.json").reason;
    }

    if (decision != "PUBLISH" || !args.publish) {
        print("${edition}: not published (${result}, PUBLISH=${args.publish})");
        return "${rebuild_tag} not published: ${result}";
    }

    stage("${edition}: publish") {
        def push_command = { boolean branch_latest, boolean latest ->
            """
            scripts/run-uvenv python \
            buildscripts/scripts/build_cmk_container.py \
            --branch=${args.branch_version} \
            --edition=${edition} \
            --version=${version} \
            --source_path=${source_dir} \
            --push_tag=${rebuild_tag} \
            --set_branch_latest_tag=${branch_latest} \
            --set_latest_tag=${latest} \
            --action=push \
            -vvv
            """
        };
        // A release build with the same build number on the same day has the same tag
        if (sh(script: "docker buildx imagetools inspect ${repository}:${rebuild_tag} > /dev/null 2>&1", returnStatus: true) == 0) {
            error("${repository}:${rebuild_tag} exists already, not overwriting it");
        }
        // First only the own tag: this uploads the layers and takes minutes
        sh(push_command(false, false));

        // The files of the pushed image before any moving tag: if a later step fails, the
        // files are there already and the next run does not compare against a rebuild whose
        // files are missing
        [tarball, bom].each { artifact ->
            args.artifacts_helper.upload_via_rsync(
                "${args.package_dir}",
                "${version}",
                "${artifact}",
                "${WEB_DEPLOY_DEST}",
                "${WEB_DEPLOY_PORT}",
            );
        }

        // A release may have moved the tags meanwhile. Checked right before the moving tags
        // are pushed, which only takes seconds once the layers are uploaded.
        def current = inspect_published(repository, "${args.branch_version}-latest");
        if (plain_version(current.version) != version) {
            unstable("${repository}:${args.branch_version}-latest is ${current.version} now, not moving it to the rebuild of ${version}");
            result = "pushed ${rebuild_tag} only, newer release published meanwhile";
            return;
        }
        def still_latest = plain_version(inspect_optional(repository, "latest").version) == version;
        sh(push_command(true, still_latest));

        // The release job pushes its images before it points the BOM symlinks to its BOM:
        // never point them back to this rebuild once a newer release is pushed
        def after_push = inspect_published(repository, "${args.branch_version}-latest");
        if (plain_version(after_push.version) != version) {
            unstable(
                "${repository}:${args.branch_version}-latest is ${after_push.version} now, "
                + "not pointing the BOM symlinks to the rebuild of ${version}"
            );
            result = "pushed ${rebuild_tag}, newer release published meanwhile";
            return;
        }
        def latest_option = still_latest ? "--latest" : "";
        def bom_symlinks = readJSON(text: output("""
            scripts/run-uvenv python buildscripts/scripts/docker_rebuild.py bom_symlinks \
                --edition=${edition} --branch_version=${args.branch_version} --tag=${rebuild_tag} ${latest_option}
        """));
        def foreign_targets = bom_symlinks.values().findAll { target -> target != bom };
        if (foreign_targets) {
            error("BOM symlinks ${bom_symlinks} do not point to ${bom}");
        }
        args.artifacts_helper.update_docker_bom_symlinks(version, bom_symlinks);

        def existing = args.artifacts_helper.list_release_dir(version);
        writeFile(file: "${work_dir}/release-dir.txt", text: existing.join("\n") + "\n");
        // Never the files just uploaded, even if their build number sorts low (e.g. after the
        // job was created anew)
        def outdated = output("""
            scripts/run-uvenv python buildscripts/scripts/docker_rebuild.py retention \
                --edition=${edition} --version=${version} --keep=2 < ${work_dir}/release-dir.txt
        """).readLines().findAll { it.trim() && !it.startsWith(tarball) && !it.startsWith(bom) };
        args.artifacts_helper.delete_from_release_dir(version, outdated);
        result = "published ${rebuild_tag}: ${result}";
    }
    return result;
}

return this;
