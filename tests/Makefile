# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

SHELL := /bin/bash -e
SCRIPTS := $(realpath ../scripts)
FIND_PYTHON_FILES := $(SCRIPTS)/find-python-files
FIND_SHELL_FILES := $(SCRIPTS)/find-shell-files
UVENV := $(SCRIPTS)/run-uvenv
PYTEST := $(UVENV) pytest $(PYTEST_ARGS)
CYCLES := $(UVENV) py_import_cycles
PYTEST_OPTS_UNIT_SKIP_SLOW = -m "not slow"
PYTEST_OPTS_UNIT_SLOW_ONLY = -m "slow"
BANDIT := $(UVENV) bandit
SEMGREP := $(realpath semgrep)/run-semgrep
SHELLCHECK := bazel run --ui_event_filters=-info,-stderr //bazel/tools:shellcheck_bin --
SHFMT := bazel run --ui_event_filters=-info,-stderr //bazel/tools:shfmt --
TAPLO := bazel run --ui_event_filters=-info,-stderr //bazel/tools:taplo_bin --
ADDITIONAL_MYPY_ARGS := $(JUNIT_XML)
# Please note: We can currently not include defines.make as it would override
# the EDITIONS environment variable handed over by some jenkins test jobs.
# Looks like we need to cleanup the EDITION handling here.
AGENT_PLUGIN_PYTHON_VERSIONS_DOCKER := $(shell make --no-print-directory --file=../defines.make print-AGENT_PLUGIN_PYTHON_VERSIONS_DOCKER)
REPO_PATH := $(shell make --no-print-directory --file=../defines.make print-REPO_PATH)
MAX_CHARS := 1500000
EDITION ?= pro

# A random time zone between UTC-11...UTC+14. Note the recursively expanded
# variable assignment to get a new time zone on every access.
RANDOM_TZ = $(shell printf "UTC%+d\n" $$(( $$RANDOM / 1261 - 11 )) )

SYSTEM_TESTS := \
    test-system-singlesite \
    test-system-singlesite-k8s \
    test-system-singlesite-non-root \
    test-system-redfish \
    test-system-otel \
    test-system-multisite \
    test-system-update-community \
    test-system-update-pro \
    test-system-update-ultimate \
    test-system-update-ultimatemt \
    test-system-update-cloud \
    test-system-update-cross-edition-pro-to-ultimate \
    test-system-update-cross-edition-pro-to-ultimatemt \
    test-system-update-cross-edition-community-to-ultimate \
    test-system-update-cross-edition-community-to-pro \
    test-system-plugins \
    test-system-plugins-piggyback \
    test-system-gui-crawl \
    test-system-gui-crawl-xss \
    test-system-gui \
    test-system-gui-non-free \
    test-system-gui-pro \
    test-system-gui-ultimate \
    test-system-gui-ultimatemt \
    test-system-gui-cloud \
    test-extension-compatibility
PYTEST_SYSTEM_TEST_ARGS := \
    $(TEST_FILTER) \
    -p "no:cov" \
    --log-cli-level=INFO \
    --log-cli-format="%(asctime)s.%(msecs)03d %(levelname)s %(message)s"
DOCKERABLE_TESTS := \
	test-bandit \
	test-code-quality \
	test-cycles \
	test-file-content \
	test-format \
	test-license-headers \
	test-lint-bazel \
	test-lint-groovy \
	test-mypy \
	test-requirements \
	test-plugins-siteless \
	test-shellcheck \
	test-unit-all \
	test-unit-shell \
	test-unit-testlib \
	test-werks \
	test-semgrep

# Since the unit tests (that are written for Python 3) are executed with Python
# 2.7, we need to convert them, just like it is done for the agent plugins (see
# agents/plugins/Makefile)
AGENT_PLUGIN_UNIT_TEST_FILES := $(wildcard agent-plugin-unit/test_*.py)

.PHONY: clean help prepare-playwright  bandit.ini \
	$(foreach VERS,$(AGENT_PLUGIN_PYTHON_VERSIONS_DOCKER),test-agent-plugin-unit-py$(VERS)-docker) \
	test-bandit test-code-quality test-code-quality-docker
	test-docker test-docker-docker \
	test-system-mk-oracle test-system-mk-oracle-docker \
	test-system-relay test-system-relay-docker \
	test-system-ai-features test-system-ai-features-docker \
	test-artifact-relay-image test-artifact-relay-image-docker \
	test-format \
	$(SYSTEM_TESTS) \
	$(foreach TEST,$(SYSTEM_TESTS),$(TEST)-docker) \
	container-debug \
	$(foreach TEST,$(SYSTEM_TESTS),$(TEST)-docker-debug) \
	test-mypy test-mypy-gpl test-mypy-docker test-packaging \
	test-unit test-unit-all test-unit-docker \
	test-unit-shell test-unit-shell-docker test-shellcheck test-shellcheck-docker test-cycles test-cycles-docker \
	test-unit-omdlib \
	test-tidy-core test-tidy-docker test-iwyu-core test-iwyu-docker \
	test-unit-neb test-unit-core \
	test-semgrep test-semgrep-docker

clean:
	$(RM) -r .mypy_cache

help:
	@echo "container-debug                     - Run container for manual test debugging"
	@for i in $(AGENT_PLUGIN_PYTHON_VERSIONS_DOCKER); do \
	    echo "test-agent-plugin-unit-py$${i}-docker - Run Agent plugin tests in container with Python $${i}"; \
	done
	@for i in $(SYSTEM_TESTS); do \
	    echo "$${i}              - Run $${i} locally"; \
	    echo "$${i}-docker       - Run $${i} in container"; \
	done
	@for i in $(DOCKERABLE_TESTS); do \
	    echo "$${i}              - Run $${i} locally"; \
	    echo "$${i}-docker       - Run $${i} in container"; \
	done
	@echo "test-docker                         - Run docker tests"
	@echo "test-docker-docker                  - Run docker tests in docker"
	@echo "test-system-mk-oracle               - Run mk-oracle system tests"
	@echo "test-system-mk-oracle-docker        - Run mk-oracle system tests in docker"
	@echo "test-system-relay                   - Run relay system tests"
	@echo "test-system-relay-docker            - Run relay system tests in docker"
	@echo "test-system-ai-features             - Run AI feature system tests"
	@echo "test-system-ai-features-docker      - Run AI feature system tests in docker"
	@echo "test-artifact-relay-image           - Run relay image artifact tests"
	@echo "test-artifact-relay-image-docker    - Run relay image artifact tests in docker"
	@echo "test-mypy-community                 - Run mypy with community config"
	@echo "test-packaging                      - Run packaging tests"
	@echo "test-unit                           - Run unit tests"
	@echo "test-unit-cmc                       - Run unit tests for cmc"
	@echo "test-unit-docker                    - Run unit tests in docker"
	@echo "test-unit-neb                       - Run unit tests for neb"
bandit.ini:
	( echo -n -e "[bandit]\ntargets: "; \
	  $(FIND_PYTHON_FILES) | tr '\n' ',' | sed 's/,$$//'; \
	  echo ) > bandit.ini
	( echo exclude: /tests >> bandit.ini )

$(foreach VERS,$(AGENT_PLUGIN_PYTHON_VERSIONS_DOCKER),test-agent-plugin-unit-py$(VERS)-docker):
	@if [ -z ${DOCKER_REGISTRY_NO_HTTPS} ]; then \
	   echo "DOCKER_REGISTRY_NO_HTTPS is not set, please export this environment variable during make target call."; \
	   echo "Hint: export DOCKER_REGISTRY_NO_HTTPS=artifacts.lan.tribe29.com:4000"; \
	   exit 1; \
	fi
	PYTHON_VERSION="$(patsubst test-agent-plugin-unit-py%-docker,%,$@)" ; \
	TEST_PATH="$(realpath agent-plugin-unit)$$SUFFIX" ; \
	if [ ! -d "$$TEST_PATH/datasets" ]; then mkdir "$$TEST_PATH/datasets"; fi && \
	docker run \
		--cpus=2 --memory=2g \
		--rm \
		--workdir /checkmk \
		-v $(REPO_PATH)/:/checkmk \
		-e "PYTEST_ADDOPTS" \
		-e "PYTHON_VERSION_MAJ_MIN=$$PYTHON_VERSION" \
		${DOCKER_REGISTRY_NO_HTTPS}/python:$$PYTHON_VERSION \
		tests/agent-plugin-unit/bootstrap.sh --all

.PHONY: test-ruff
test-ruff:
	@echo "This target is deprecated, use 'bazel lint [TARGET]' instead."

.PHONY: test-astrein
test-astrein:
	@echo "This target is deprecated, use 'bazel lint [TARGET]' instead."

test-semgrep:
	$(SEMGREP) scan \
	    $(SEMGREP_OUTPUT_ARGS) \
	    --config "$(realpath semgrep)/rules" \
	    --quiet \
	    --oss-only \
	    --use-git-ignore \
	    --exclude=$(realpath ..)/packages \
	    --disable-version-check \
	    --error \
	    $(realpath ..)

test-bandit: bandit.ini
# Currently only care about high severity reported issues. Once this is reached,
# go and enable the medium/low checks.
	$(BANDIT) -c ../pyproject.toml -r -ll --ini bandit.ini $(BANDIT_OUTPUT_ARGS)

prepare-playwright:
	$(UVENV) playwright install-deps "chromium";
	$(UVENV) playwright install "chromium";

test-docker-docker:
	DOCKER_RUN_ADDOPTS="-v $$HOME/.docker/config.json:$$HOME/.docker/config.json:ro -v $$HOME/.cmk-credentials:$$HOME/.cmk-credentials:ro --network=host -e BRANCH -e HOME -e WORKSPACE -e VERSION -e EDITION" \
	    ../scripts/run-in-docker.sh make --quiet test-docker

test-docker:
	docker run --rm -i $$(../buildscripts/docker_image_aliases/resolve.py IMAGE_HADOLINT) < ../docker_image/Dockerfile
	$(SHELLCHECK) -x $(SHELLCHECK_OUTPUT_ARGS) ../docker_image/docker-entrypoint.sh
	$(PYTEST) -x $(realpath docker) $(PYTEST_SYSTEM_TEST_ARGS)

test-system-mk-oracle-docker:
	DOCKER_RUN_ADDOPTS="-v $$HOME/.docker/config.json:$$HOME/.docker/config.json:ro -v $$HOME/.cmk-credentials:$$HOME/.cmk-credentials:ro --network=host -e BRANCH -e HOME -e WORKSPACE -e VERSION -e EDITION" \
	    ../scripts/run-in-docker.sh make --quiet test-system-mk-oracle

test-system-mk-oracle:
	$(PYTEST) -x $(realpath system/mk_oracle) \
	$(PYTEST_SYSTEM_TEST_ARGS) --session-timeout 3600 \
	-o junit_logging=all \
	$(if $(RESULT_PATH),--junitxml="$(RESULT_PATH)/junit.xml") \
	$(MK_ORACLE_BINARY_PATH)

test-system-relay-docker:
	DOCKER_RUN_ADDOPTS="-v $$HOME/.docker/config.json:$$HOME/.docker/config.json:ro -v $$HOME/.cmk-credentials:$$HOME/.cmk-credentials:ro --network=host -e BRANCH -e HOME -e WORKSPACE -e VERSION -e EDITION" \
	    ../scripts/run-in-docker.sh make --quiet test-system-relay

test-system-relay:
	$(PYTEST) -x $(realpath system/relay) \
	$(PYTEST_SYSTEM_TEST_ARGS) --session-timeout 3600

# Unlike the -docker variants that run a site in a container via
# run-dockerized.py, this one only runs the test code itself in a build
# container via run-in-docker.sh; the relay image under test is pulled there.
test-artifact-relay-image-docker:
	DOCKER_RUN_ADDOPTS="-v $$HOME/.docker/config.json:$$HOME/.docker/config.json:ro -v $$HOME/.cmk-credentials:$$HOME/.cmk-credentials:ro --network=host -e BRANCH -e HOME -e WORKSPACE -e VERSION -e EDITION -e RELAY_IMAGE_TAG" \
	    ../scripts/run-in-docker.sh make --quiet test-artifact-relay-image

test-artifact-relay-image:
	$(PYTEST) -x $(realpath packaging/nonfree/ultimate/relay_image) \
	$(PYTEST_SYSTEM_TEST_ARGS) --session-timeout 3600

test-lint-bazel:
	../scripts/run-buildifier --lint=warn --mode=check

test-lint-groovy:
	bazel run //bazel/tools:groovy-lint -- --failon=error --noserver $(GROOVYLINT_OUTPUT_ARGS) $(REPO_PATH)/buildscripts/

test-performance: prepare-playwright
	$(UVENV) "$(realpath performance)/perftest.sh"

test-performance-docker:
	RESULT_PATH=$(realpath ..) $(UVENV) scripts/run-dockerized.py "$(subst -docker,,$@)"

test-system-gui-crawl: prepare-playwright
	$(PYTEST) $(PYTEST_SYSTEM_TEST_ARGS) $(realpath system/gui_crawl)/test_gui_crawl.py

test-system-gui-crawl-xss: prepare-playwright
	XSS_CRAWL=1 $(PYTEST) $(PYTEST_SYSTEM_TEST_ARGS) $(realpath system/gui_crawl)/test_gui_crawl.py --numprocesses=0

test-system-gui test-system-gui-pro: prepare-playwright # full e2e test is done for pro
	$(PYTEST) --cmk-edition pro --screenshot=only-on-failure --output="$$RESULT_PATH/" --tracing=retain-on-failure \
	$(PYTEST_SYSTEM_TEST_ARGS) $(realpath system/gui) --numprocesses=0

test-system-gui-non-free: prepare-playwright # limited e2e test for non-free editions (pro or higher)
	$(PYTEST) --screenshot=only-on-failure --output="$$RESULT_PATH/" --tracing=retain-on-failure \
	$(PYTEST_SYSTEM_TEST_ARGS) --cmk-edition $(EDITION) $(realpath system/gui)/nonfree --numprocesses=0

test-system-gui-ultimate:
	EDITION=ultimate $(MAKE) test-system-gui-non-free

test-system-gui-ultimatemt:
	EDITION=ultimatemt $(MAKE) test-system-gui-non-free

test-system-gui-cloud:
	EDITION=cloud $(MAKE) test-system-gui-non-free

test-system-singlesite:
	$(PYTEST) $(PYTEST_SYSTEM_TEST_ARGS) $(realpath system/singlesite) \
	--session-timeout 7200

test-system-singlesite-k8s:
	$(PYTEST) $(PYTEST_SYSTEM_TEST_ARGS) $(realpath system/singlesite) \
	-m "not requires_non_root_user" --session-timeout 7200

test-system-singlesite-non-root:
	$(PYTEST) $(PYTEST_SYSTEM_TEST_ARGS) $(realpath system/singlesite) \
	-m requires_non_root_user --session-timeout 600

test-system-redfish:
	$(PYTEST) $(PYTEST_SYSTEM_TEST_ARGS) \
	$(realpath system/redfish) --session-timeout 1800

test-system-ai-features-docker:
	DOCKER_RUN_ADDOPTS="-v $$HOME/.docker/config.json:$$HOME/.docker/config.json:ro -v $$HOME/.cmk-credentials:$$HOME/.cmk-credentials:ro --network=host -e BRANCH -e HOME -e WORKSPACE -e VERSION -e EDITION" \
	    ../scripts/run-in-docker.sh make --quiet test-system-ai-features

test-system-ai-features: prepare-playwright # the ai_control_plane fixture enables the feature on the Global settings page
	EDITION=pro $(PYTEST) $(PYTEST_SYSTEM_TEST_ARGS) \
	$(realpath ../non-free/tests/system/ai_features) --session-timeout 3600

test-system-otel:
	EDITION=ultimate $(PYTEST) $(PYTEST_SYSTEM_TEST_ARGS) \
	$(realpath system/singlesite)/nonfree/ultimate/otel/ --session-timeout 1800

test-system-multisite:
	OTEL_RESOURCE_ATTRIBUTES=service.name=pytest \
	    $(PYTEST) --export-traces $(PYTEST_SYSTEM_TEST_ARGS) \
	    $(realpath system/multisite)

test-extension-compatibility:
	$(PYTEST) -vv $(PYTEST_SYSTEM_TEST_ARGS) $(realpath extension_compatibility)

test-system-update-community:
	$(PYTEST) --cmk-edition community $(realpath system/update)/community $(PYTEST_SYSTEM_TEST_ARGS) --session-timeout 5400

test-system-update-pro:
	$(PYTEST) --cmk-edition pro $(realpath system/update)/nonfree $(PYTEST_SYSTEM_TEST_ARGS) --session-timeout 5400

test-system-update-ultimate:
	$(PYTEST) --cmk-edition ultimate $(realpath system/update)/nonfree $(PYTEST_SYSTEM_TEST_ARGS) --session-timeout 9000

test-system-update-ultimatemt:
	$(PYTEST) --cmk-edition ultimatemt $(realpath system/update)/nonfree $(PYTEST_SYSTEM_TEST_ARGS) --session-timeout 9000

test-system-update-cloud:
	$(PYTEST) --cmk-edition cloud $(realpath system/update)/nonfree $(PYTEST_SYSTEM_TEST_ARGS) --disable-interactive-mode \

test-system-update-cross-edition-pro-to-ultimate: # from pro to ultimate
	$(PYTEST) --cmk-edition pro $(realpath system/update)/nonfree/pro/test_update.py $(PYTEST_SYSTEM_TEST_ARGS) \
	--latest-base-version --target-edition=ultimate --disable-interactive-mode --session-timeout 5400

test-system-update-cross-edition-pro-to-ultimatemt: # from pro to ultimatemt
	$(PYTEST) --cmk-edition pro $(realpath system/update)/nonfree/pro/test_update.py $(PYTEST_SYSTEM_TEST_ARGS) \
	--latest-base-version --target-edition=ultimatemt --disable-interactive-mode --session-timeout 5400

test-system-update-cross-edition-community-to-pro: # from community to pro
	$(PYTEST) --cmk-edition community $(realpath system/update)/community/test_update.py $(PYTEST_SYSTEM_TEST_ARGS) \
	--latest-base-version --target-edition=pro --disable-interactive-mode --session-timeout 5400

test-system-update-cross-edition-community-to-ultimate: # from community to ultimate
	$(PYTEST) --cmk-edition community $(realpath system/update)/community/test_update.py $(PYTEST_SYSTEM_TEST_ARGS) \
	--latest-base-version --target-edition=ultimate --disable-interactive-mode --session-timeout 5400

test-system-plugins:
	$(PYTEST) $(PYTEST_SYSTEM_TEST_ARGS) $(realpath system/plugins) \
	--ignore=system/plugins/nonfree/pro/test_plugin_piggyback.py --session-timeout 7200

test-system-plugins-piggyback:
	$(PYTEST) $(PYTEST_SYSTEM_TEST_ARGS) \
	$(realpath system/plugins)/nonfree/pro/test_plugin_piggyback.py --session-timeout 3600

test-plugins-siteless:
	$(PYTEST) --log-cli-level=INFO $(realpath plugins_siteless) \
	$(if $(RESULT_PATH),--junitxml="$(RESULT_PATH)/junit.xml") \
	--session-timeout 1800

test-plugins-consistency:
	$(PYTEST) --log-cli-level=INFO $(realpath plugins_siteless/plugins_consistency) \
	--session-timeout 1800 --html="../results/plugins-consistency.html" --self-contained-html

$(foreach TEST,$(SYSTEM_TESTS),$(TEST)-docker):
	$(UVENV) scripts/run-dockerized.py "$(subst -docker,,$@)"

container-debug $(foreach TEST,$(SYSTEM_TESTS),$(TEST)-docker-debug):
	$(UVENV) scripts/run-dockerized.py debug

$(foreach TEST,$(DOCKERABLE_TESTS),$(TEST)-docker):
	../scripts/run-in-docker.sh make --quiet "$(subst -docker,,$@)"

test-license-headers:
	if test -z "$$PYTHON_FILES"; then $(FIND_PYTHON_FILES); else echo "$$PYTHON_FILES"; fi | \
	    xargs --no-run-if-empty printf -- '--python-files=%s\n' | \
	    xargs $(MAX_CHARS:%=--max-chars=%) --no-run-if-empty \
	        $(PYTEST) --log-cli-level=INFO $(realpath code_quality)/test_license_headers.py;

test-requirements:
	$(PYTEST) --log-cli-level=INFO $(realpath code_quality)/test_requirements.py \
	$(realpath code_quality)/test_windows_python_version.py;

test-py-extensions:
	# block 1: no changes file given, test all files
	# block 2: changes file given, test only changed files
	if test -z "$$CHANGED_FILES_WITH_MODE_FILE"; then \
		$(PYTEST) --log-cli-level=INFO $(realpath code_quality)/test_python_extensions.py --test-all-files -k 'py_extension' --result-out="$$RESULTS_FILE"; \
	else \
		$(PYTEST) --log-cli-level=INFO $(realpath code_quality)/test_python_extensions.py --git-changes="$$CHANGED_FILES_WITH_MODE_FILE" -k 'py_extension' --result-out="$$RESULTS_FILE"; \
	fi

test-file-content:
	if test -z "$$CHANGED_FILES_REL_FILE"; then \
	    $(PYTEST) --log-cli-level=INFO $(realpath code_quality)/file_content --test-all-files ; \
	else \
	    cat "$$CHANGED_FILES_REL_FILE" | \
	        xargs --no-run-if-empty printf -- '--changed-files=%s\n' | \
	        xargs $(MAX_CHARS:%=--max-chars=%) --no-run-if-empty \
	            $(PYTEST) --log-cli-level=INFO $(realpath code_quality)/file_content ; \
	fi \

test-format:
	bazel run //:format.check

test-werks:
	$(PYTEST) --log-cli-level=INFO $(realpath code_quality)/test_werks.py $(realpath code_quality)/test_werks_added_since_last_release.py;

test-code-quality: test-license-headers test-requirements test-file-content test-werks

test-mypy: test-mypy-cmk test-mypy-not-cmk

test-mypy-cmk:
	bazel build --config=mypy //cmk:lib_cmk_repo

test-mypy-not-cmk:
	cd .. && $(UVENV) mypy \
	    $(MYPY_ADDOPTS) \
	    $(ADDITIONAL_MYPY_ARGS) \
	    --config-file="$(REPO_PATH)/pyproject.toml" \
	    -- $$($(FIND_PYTHON_FILES) | grep -v "$(realpath ..)\/cmk\/")

test-mypy-gpl:
	$(MAKE) test-mypy ADDITIONAL_MYPY_ARGS="--config-file=$(realpath ../mypy-gpl.ini)"

test-packaging:
	export PATH=$$PATH:$$(bazel run //bazel/tools:bazel_env print-path); \
	$(PYTEST) --log-cli-level=INFO packaging \
	    --ignore=packaging/nonfree/ultimate/relay_image

test-shellcheck:
	cd .. && $(SHELLCHECK) -x $(SHELLCHECK_OUTPUT_ARGS) $$($(FIND_SHELL_FILES))

test-cycles:
	$(CYCLES) \
		--packages \
		    $$($(UVENV) scripts/find_cmk_namespace_package_paths.py) \
		    $$(realpath -L ..)/omd/packages/omd/omdlib \
		--strategy johnson \
		--threshold 0 \
		--verbose

test-unit-omdlib:
	cd .. && TZ=$(RANDOM_TZ) $(PYTEST) \
		--config-file=pyproject.toml \
		--doctest-modules \
		--override-ini="pythonpath=. omd/packages/omd/" \
		$(PYTEST_OPTS_UNIT_SKIP_SLOW) \
		-- \
		omd/packages/omd/ \
		tests/unit/omdlib/

test-doctest:
	mkdir -p ../results; \
	bazel test //cmk:doctest | tee ../results/$@.txt; \
	exit $${PIPESTATUS[0]}

test-unit:
	bazel test --test_verbose_timeout_warnings //tests/unit:all \
	    --test_env=TZ=$(RANDOM_TZ) \
	    --test_arg="-m" --test_arg="not slow" \
	    --test_arg="--numprocesses=4"

test-unit-docker:
	../scripts/run-in-docker.sh '\
	    make --quiet test-unit ;\
	    x=$$? ;\
	    cp -Lr ../bazel-testlogs/tests/ ../results/testlogs ;\
	    exit $$x'

test-unit-all: test-doctest
	cd .. && \
	    bazel test --test_verbose_timeout_warnings \
	    //tests/unit:all \
	    --test_env=TZ=$(RANDOM_TZ) \
	    --test_arg="--numprocesses=4"

# Default bazel coverage options are defined in .bazelrc.
# With BAZEL_COVERAGE_ARGS you can pass additional arguments to bazel coverage command, for example
# to specify source module to be included in the coverage report with instrumentation_filter option.
# Example:
#    BAZEL_COVERAGE_ARGS='--instrumentation_filter="//(cmk|packages|agents)[/:@]"' make -C tests test-unit-all-coverage
#
test-unit-all-coverage:
	cd .. && \
	    bazel coverage --test_verbose_timeout_warnings //tests/unit:all \
	    --test_env=TZ=$(RANDOM_TZ) \
	    --test_arg="--numprocesses=4" \
	    --test_arg="-m" --test_arg="not skip_on_code_coverage" \
		$(BAZEL_COVERAGE_ARGS) ; \
	    export PATH=$$PATH:$$(bazel run //bazel/tools:bazel_env print-path) && \
		genhtml --title "Checkmk Unit Test Coverage"  \
			--quiet \
			--output results/coverage bazel-out/_coverage/_coverage_report.dat

test-unit-testlib:
	find -name '__pycache__' -exec rm -rf {} \; 2> /dev/null || true
	cd .. && TZ=$(RANDOM_TZ) $(PYTEST) \
		--config-file=pyproject.toml \
		--doctest-modules \
		$(PYTEST_OPTS_UNIT_SKIP_SLOW) \
		-- \
		tests/testlib/

test-agent-plugin:
	# For python versions > 3.8, we are able to use pre built hermetic interpreters via rules_python / rules_uv
	# Older python versions are not available and an attempt to get the oldest python version 3.4 working, turned
	# out to be already very hard (rules_python/uv are unable to bootstrap with such old python versions)
        # TODO: Drop the foreach make target as soon as we drop the compatibilty to python < 3.8
	make $(foreach VERS,$(AGENT_PLUGIN_PYTHON_VERSIONS_DOCKER),test-agent-plugin-unit-py$(VERS)-docker)
	bazel test //tests/agent-plugin-unit:supported_python_versions

test-agent-plugin-docker:
	../scripts/run-in-docker.sh make test-agent-plugin

test-unit-shell:
	./unit-shell/runner.sh

test-unit-neb:
	cd ../packages/neb/test && ./.f12

test-unit-cmc:
	cd ../non-free/packages/cmc/test && ./.f12

test-find-modified-lock-files:
	scripts/find_modified_lock_files


# Run `validate_changes` in live-mode i.e. not creating a JSON file
# containing build steps to be executed by Jenkins but directly running
# them.
what-gerrit-makes:
	WORKSPACE="$$(git rev-parse --show-toplevel)" ; \
	cd "$$WORKSPACE" ; \
	mkdir -p "$$WORKSPACE/results" ; \
	$(UVENV) buildscripts/scripts/validate_changes.py \
	    -e BASE_COMMIT_ID=origin/master \
	    -e WORKSPACE="$$WORKSPACE" \
	    -e RESULTS="$$WORKSPACE/results"
