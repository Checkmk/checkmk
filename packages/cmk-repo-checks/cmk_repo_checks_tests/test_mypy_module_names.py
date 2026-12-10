#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from cmk.repo_checks.mypy_module_names import (
    check,
    collisions,
    evaluate,
    format_report,
    import_roots,
    KNOWN_OFFENDERS_FILE,
    main,
    module_names,
    Name,
    parse_rules,
    Renaming,
    renamings,
    Rule,
    source_groups,
    target_import_roots,
    target_module_names,
    target_sources,
)


def _rule(
    rule_class: str = "py_library",
    srcs: tuple[str, ...] = (),
    imports: tuple[str, ...] = (),
    tags: tuple[str, ...] = (),
    outputs: tuple[str, ...] = (),
    deps: tuple[str, ...] = (),
) -> Rule:
    return Rule(
        rule_class=rule_class, srcs=srcs, imports=imports, tags=tags, outputs=outputs, deps=deps
    )


def _mypy_ini(tmp_path: Path, extra: str = "") -> Path:
    ini = tmp_path / "mypy.ini"
    ini.write_text(f"[mypy]\nexplicit_package_bases = True\n{extra}")
    return ini


def test_query_output_gives_rules_by_label() -> None:
    lines = [
        json.dumps(
            {
                "type": "RULE",
                "rule": {
                    "name": "//a:lib",
                    "ruleClass": "py_library",
                    "attribute": [
                        {"name": "srcs", "stringListValue": ["//a:x.py"]},
                        {"name": "imports", "stringListValue": ["."]},
                        {"name": "tags", "stringListValue": ["no-mypy"]},
                        {"name": "deps", "stringListValue": ["//b:lib"]},
                    ],
                },
            }
        ),
        json.dumps({"type": "SOURCE_FILE", "sourceFile": {"name": "//a:x.py"}}),
    ]

    assert parse_rules(lines) == {
        "//a:lib": Rule(
            rule_class="py_library",
            srcs=["//a:x.py"],
            imports=["."],
            tags=["no-mypy"],
            outputs=[],
            deps=["//b:lib"],
        )
    }


def test_query_output_gives_the_values_of_all_branches_of_a_select() -> None:
    srcs = {
        "name": "srcs",
        "selectorList": {
            "elements": [
                {"entries": [{"label": "//conditions:default", "stringListValue": ["//a:x.py"]}]},
                {
                    "entries": [
                        {"label": "//a:pro", "stringListValue": ["//a:y.py"]},
                        {"label": "//conditions:default", "stringListValue": ["//a:z.py"]},
                    ]
                },
            ]
        },
    }
    rule = {"name": "//a:lib", "ruleClass": "py_library", "attribute": [srcs]}

    rules = parse_rules([json.dumps({"type": "RULE", "rule": rule})])

    assert rules["//a:lib"].srcs == ["//a:x.py", "//a:y.py", "//a:z.py"]


def test_query_output_gives_the_actual_rule_of_an_alias_as_its_dep() -> None:
    alias = {
        "name": "//a:lib",
        "ruleClass": "alias",
        "attribute": [{"name": "actual", "stringValue": "//a/b:lib"}],
    }

    rules = parse_rules([json.dumps({"type": "RULE", "rule": alias})])

    assert rules["//a:lib"].deps == ["//a/b:lib"]


def test_query_output_gives_all_actual_rules_of_an_alias_with_a_select() -> None:
    actual = {
        "name": "actual",
        "selectorList": {
            "elements": [
                {
                    "entries": [
                        {"label": "//a:pro", "stringValue": "//a/pro:lib"},
                        {"label": "//conditions:default", "stringValue": "//a/community:lib"},
                    ]
                }
            ]
        },
    }
    alias = {"name": "//a:lib", "ruleClass": "alias", "attribute": [actual]}

    rules = parse_rules([json.dumps({"type": "RULE", "rule": alias})])

    assert rules["//a:lib"].deps == ["//a/pro:lib", "//a/community:lib"]


def test_sources_are_the_python_files_of_each_python_rule() -> None:
    rules = {
        "//a:lib": _rule(srcs=("//a:x.py", "//a:x.pyi", "//a:data.json", "@ext//:y.py")),
        "//b:test": _rule("py_test", srcs=("//b:test_y.py",)),
    }

    assert target_sources(rules) == {"//a:lib": {"a/x.py", "a/x.pyi"}, "//b:test": {"b/test_y.py"}}


def test_sources_skip_rules_tagged_no_mypy() -> None:
    rules = {"//a:lib": _rule(srcs=("//a:x.py",), tags=("no-mypy",))}

    assert target_sources(rules) == {}


def test_sources_skip_rules_without_python_files() -> None:
    rules = {"//a:lib": _rule(srcs=("//a:data.json",))}

    assert target_sources(rules) == {}


def test_sources_include_those_of_filegroups_and_libraries_in_srcs() -> None:
    rules = {
        "//a:test": _rule("py_test", srcs=("//a:files", "//b:lib")),
        "//a:files": _rule("filegroup", srcs=("//a:x.py",)),
        "//b:lib": _rule(srcs=("//b:y.py",), tags=("no-mypy",)),
    }

    assert target_sources(rules) == {"//a:test": {"a/x.py", "b/y.py"}}


def test_sources_include_the_outputs_of_other_rules_in_srcs() -> None:
    rules = {
        "//a:lib": _rule(srcs=("//a:gen", "//a:runner.py")),
        "//a:gen": _rule("genrule", outputs=("//a:gen.py",)),
        # A rule named after its output, which the query doesn't know.
        "//a:runner.py": _rule("_gen_runner"),
    }

    assert target_sources(rules) == {"//a:lib": {"a/gen.py", "a/runner.py"}}


def test_sources_include_those_behind_an_alias_in_srcs() -> None:
    rules = {
        "//a:test": _rule("py_test", srcs=("//a:files",)),
        "//a:files": _rule("alias", deps=("//b:files",)),
        "//b:files": _rule("filegroup", srcs=("//b:y.py",)),
    }

    assert target_sources(rules) == {"//a:test": {"b/y.py"}}


def test_source_groups_are_the_filegroups_that_srcs_reach_also_through_others() -> None:
    rules = {
        "//a:test": _rule("py_test", srcs=("//a:files", "//a:x.py")),
        "//a:files": _rule("filegroup", srcs=("//b:files",)),
        "//b:files": _rule("filegroup", srcs=("//b:y.py",)),
        "//c:files": _rule("filegroup", srcs=("//c:z.py",)),
    }

    assert source_groups(rules) == {"//a:files", "//b:files"}


def test_source_groups_include_aliases_and_what_they_stand_for() -> None:
    rules = {
        "//a:test": _rule("py_test", srcs=("//a:files",)),
        "//a:files": _rule("alias", deps=("//b:files",)),
        "//b:files": _rule("filegroup", srcs=("//b:y.py",)),
    }

    assert source_groups(rules) == {"//a:files", "//b:files"}


def test_import_roots_are_relative_to_the_repository() -> None:
    rules = {
        "//a/b:lib": _rule(imports=(".", "..", "c")),
        "//:top": _rule(imports=(".",)),
        "//d:lib": _rule(imports=("../..",)),
    }

    assert import_roots(rules).keys() == {".", "a", "a/b", "a/b/c"}


def test_import_roots_come_with_the_rules_that_add_them() -> None:
    rules = {
        "//a:test": _rule("py_test", imports=(".",)),
        "//a:lib": _rule(imports=(".",)),
        "//a/b:lib": _rule(imports=("..",)),
    }

    assert import_roots(rules) == {"a": ["//a/b:lib", "//a:lib", "//a:test"]}


def test_import_roots_include_rules_tagged_no_mypy() -> None:
    rules = {"//a:test": _rule("py_test", imports=(".",), tags=("no-mypy",))}

    assert import_roots(rules).keys() == {"a"}


def test_import_roots_skip_other_rules() -> None:
    rules = {"//b:files": _rule("filegroup", imports=(".",))}

    assert import_roots(rules) == {}


def test_target_import_roots_include_those_of_the_deps() -> None:
    rules = {
        "//a:test": _rule("py_test", imports=(".",), deps=("//b:lib", "@pip//c:pkg")),
        "//b:lib": _rule(imports=(".",), deps=("//c:lib",)),
        "//c:lib": _rule(imports=("src",)),
    }

    assert target_import_roots(rules)["//a:test"] == {"a", "b", "c/src"}


def test_target_import_roots_follow_aliases() -> None:
    rules = {
        "//a:test": _rule("py_test", deps=("//b:lib",)),
        "//b:lib": _rule("alias", deps=("//b/lib:lib",)),
        "//b/lib:lib": _rule(imports=(".",)),
    }

    assert target_import_roots(rules)["//a:test"] == {"b/lib"}


def test_file_gets_its_path_below_its_import_root_as_name(tmp_path: Path) -> None:
    names, refused = module_names(["a/tests/conftest.py"], ["a"], _mypy_ini(tmp_path))

    assert names == {"a/tests/conftest.py": Name(module="tests.conftest", root="a")}
    assert refused == {}


def test_init_file_gets_the_name_of_its_package(tmp_path: Path) -> None:
    names, _ = module_names(["a/x/__init__.py"], ["a"], _mypy_ini(tmp_path))

    assert names == {"a/x/__init__.py": Name(module="x", root="a")}


def test_nearest_import_root_wins(tmp_path: Path) -> None:
    names, _ = module_names(["a/tests/unit/test_x.py"], ["a", "a/tests/unit"], _mypy_ini(tmp_path))

    assert names == {"a/tests/unit/test_x.py": Name(module="test_x", root="a/tests/unit")}


def test_name_starts_below_a_directory_without_a_valid_name(tmp_path: Path) -> None:
    names, _ = module_names(["a/my-pkg/sub/x.py"], [], _mypy_ini(tmp_path))

    assert names == {"a/my-pkg/sub/x.py": Name(module="x", root="a/my-pkg/sub")}


def test_mypy_path_of_the_config_is_an_import_root(tmp_path: Path) -> None:
    ini = _mypy_ini(tmp_path, "mypy_path = $MYPY_CONFIG_FILE_DIR/stubs\n")

    names, _ = module_names(["stubs/foo.pyi"], [], ini)

    assert names == {"stubs/foo.pyi": Name(module="foo", root="stubs")}


def test_import_roots_count_also_if_the_config_lacks_explicit_package_bases(
    tmp_path: Path,
) -> None:
    ini = tmp_path / "mypy.ini"
    ini.write_text("[mypy]\n")

    names, _ = module_names(["a/tests/conftest.py"], ["a"], ini)

    assert names == {"a/tests/conftest.py": Name(module="tests.conftest", root="a")}


def test_mypypath_of_the_environment_is_no_import_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MYPYPATH", "a/tests")

    names, _ = module_names(["a/tests/conftest.py"], ["a"], _mypy_ini(tmp_path))

    assert names == {"a/tests/conftest.py": Name(module="tests.conftest", root="a")}


def test_mypypath_of_the_environment_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MYPYPATH", "a/tests")

    module_names(["a/tests/conftest.py"], ["a"], _mypy_ini(tmp_path))

    assert os.environ["MYPYPATH"] == "a/tests"


def test_mypy_config_file_dir_stays_unset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MYPY_CONFIG_FILE_DIR", raising=False)

    module_names(["a/x.py"], ["a"], _mypy_ini(tmp_path))

    assert "MYPY_CONFIG_FILE_DIR" not in os.environ


def test_init_file_right_in_an_import_root_is_named___main__(tmp_path: Path) -> None:
    names, _ = module_names(["a/__init__.py"], ["a"], _mypy_ini(tmp_path))

    assert names == {"a/__init__.py": Name(module="__main__", root="a")}


def test_mypy_refuses_a_package_without_a_valid_name(tmp_path: Path) -> None:
    names, refused = module_names(["a/my-pkg/__init__.py"], [], _mypy_ini(tmp_path))

    assert names == {}
    assert list(refused) == ["a/my-pkg/__init__.py"]


def test_targets_name_their_sources_with_their_own_import_roots(tmp_path: Path) -> None:
    names = target_module_names(
        {"//a:lib": ["a/sub/x.py"], "//a/sub:lib": ["a/sub/x.py"]},
        {"//a:lib": frozenset({"a"}), "//a/sub:lib": frozenset({"a/sub"})},
        _mypy_ini(tmp_path),
    )

    assert names == {
        "//a:lib": {"a/sub/x.py": Name(module="sub.x", root="a")},
        "//a/sub:lib": {"a/sub/x.py": Name(module="x", root="a/sub")},
    }


def test_module_name_of_several_files_collides() -> None:
    names = {
        "a/tests/conftest.py": Name("tests.conftest", "a"),
        "b/tests/conftest.py": Name("tests.conftest", "b"),
        "b/tests/test_b.py": Name("tests.test_b", "b"),
    }

    assert collisions(names) == {
        "tests.conftest": {"a/tests/conftest.py": "a", "b/tests/conftest.py": "b"}
    }


def test_module_collides_with_package_of_the_same_name() -> None:
    names = {
        "a/tests/utils.py": Name("tests.utils", "a"),
        "b/tests/utils/test_cli.py": Name("tests.utils.test_cli", "b"),
        "c/tests/utils/sub/__init__.py": Name("tests.utils.sub", "c"),
    }

    assert collisions(names) == {
        "tests.utils": {"a/tests/utils.py": "a", "b/tests/utils/": "b", "c/tests/utils/": "c"}
    }


def test_package_with_an_init_file_collides_only_as_that_file() -> None:
    names = {
        "a/tests/utils.py": Name("tests.utils", "a"),
        "b/tests/utils/__init__.py": Name("tests.utils", "b"),
        "b/tests/utils/test_cli.py": Name("tests.utils.test_cli", "b"),
    }

    assert collisions(names) == {
        "tests.utils": {"a/tests/utils.py": "a", "b/tests/utils/__init__.py": "b"}
    }


def test_file_with_dots_in_its_name_is_the_package_of_its_name_itself() -> None:
    names = {
        "a.b.c.py": Name("a.b.c", "."),
        "x/a.py": Name("a", "x"),
    }

    assert collisions(names) == {"a": {"x/a.py": "x", "a.b.c.py": "."}}


def test_namespace_package_of_several_roots_does_not_collide() -> None:
    names = {
        "a/tests/test_a.py": Name("tests.test_a", "a"),
        "b/tests/test_b.py": Name("tests.test_b", "b"),
    }

    assert collisions(names) == {}


def test_file_with_another_name_in_a_target_of_its_own_is_renamed() -> None:
    names = {"a/sub/x.py": Name("x", "a/sub")}
    target_names = {
        "//a:lib": {"a/sub/x.py": Name("sub.x", "a")},
        "//a/sub:lib": {"a/sub/x.py": Name("x", "a/sub")},
    }

    assert renamings(names, target_names) == {
        "a/sub/x.py": Renaming(name=Name("x", "a/sub"), other_names={"sub.x": ["//a:lib"]})
    }


def test_file_with_the_same_name_in_its_targets_is_not_renamed() -> None:
    names = {"a/x.py": Name("x", "a")}

    assert renamings(names, {"//a:lib": {"a/x.py": Name("x", "a")}}) == {}


_COLLIDED = {"tests.conftest": {"a/tests/conftest.py": "a", "b/tests/conftest.py": "b"}}
_COLLIDED_KNOWN = {"tests.conftest a/tests/conftest.py", "tests.conftest b/tests/conftest.py"}


def test_unknown_file_of_a_collision_is_a_new_offender() -> None:
    result = evaluate(_COLLIDED, {}, known_offenders={"tests.conftest a/tests/conftest.py"})

    assert result.new_collisions == {"tests.conftest": ["b/tests/conftest.py"]}
    assert result.stale_known_offenders == []


def test_known_collision_passes() -> None:
    result = evaluate(_COLLIDED, {}, known_offenders=_COLLIDED_KNOWN)

    assert result.new_collisions == {}
    assert result.stale_known_offenders == []


def test_gone_known_offender_is_stale() -> None:
    result = evaluate({}, {}, known_offenders={"tests.conftest a/tests/conftest.py"})

    assert result.stale_known_offenders == ["tests.conftest a/tests/conftest.py"]


_RENAMED = {"a/sub/x.py": Renaming(name=Name("x", "a/sub"), other_names={"sub.x": ["//a:lib"]})}


def test_unknown_renamed_file_is_a_new_offender() -> None:
    result = evaluate({}, _RENAMED, known_offenders=set())

    assert result.new_renamed == ["a/sub/x.py"]


def test_known_renamed_file_passes() -> None:
    result = evaluate({}, _RENAMED, known_offenders={"renamed x a/sub/x.py"})

    assert result.new_renamed == []
    assert result.stale_known_offenders == []


def test_known_collision_of_a_file_does_not_hide_its_renaming() -> None:
    collided = {"x": {"a/sub/x.py": "a/sub", "b/x.py": "b"}}
    known = {"x a/sub/x.py", "x b/x.py"}

    result = evaluate(collided, _RENAMED, known_offenders=known)

    assert result.new_renamed == ["a/sub/x.py"]


def test_known_renaming_of_a_file_does_not_hide_its_collision() -> None:
    collided = {"x": {"a/sub/x.py": "a/sub", "b/x.py": "b"}}
    known = {"renamed x a/sub/x.py", "x b/x.py"}

    result = evaluate(collided, _RENAMED, known_offenders=known)

    assert result.new_collisions == {"x": ["a/sub/x.py"]}


def test_report_names_new_offender_with_its_import_root_and_the_others() -> None:
    collided = {"tests.conftest": {f"{p}/tests/conftest.py": p for p in "abcdef"}}
    known = {f"tests.conftest {p}/tests/conftest.py" for p in "bcdef"}

    roots = {"a": ["//a:test"]}

    report = format_report(evaluate(collided, {}, known), collided, {}, refused={}, roots=roots)
    lines = report.splitlines()

    assert lines[1:4] == [
        " -- tests.conftest",
        "      a/tests/conftest.py (import root a, from //a:test)",
        "      also b/tests/conftest.py, c/tests/conftest.py, d/tests/conftest.py and 2 more",
    ]


def test_report_names_at_most_three_rules_that_add_an_import_root() -> None:
    collided = {"tests.conftest": {"a/tests/conftest.py": "a", "b/tests/conftest.py": "b"}}
    roots = {"a": [f"//a:t{i}" for i in range(5)]}

    report = format_report(evaluate(collided, {}, set()), collided, {}, refused={}, roots=roots)
    lines = report.splitlines()

    assert (
        "      a/tests/conftest.py (import root a, from //a:t0, //a:t1, //a:t2 and 2 more)" in lines
    )


def test_report_names_files_mypy_refuses() -> None:
    refused = {"a/my-pkg/x.py": "bad name"}

    report = format_report(evaluate({}, {}, set()), {}, {}, refused=refused, roots={})

    assert " -- a/my-pkg/x.py: bad name" in report.splitlines()


def test_report_names_renamed_file_with_its_names() -> None:
    roots = {"a/sub": ["//a/sub:lib"]}

    report = format_report(evaluate({}, _RENAMED, set()), {}, _RENAMED, refused={}, roots=roots)

    assert report.splitlines()[1:4] == [
        " -- a/sub/x.py",
        "      x in one run (import root a/sub, from //a/sub:lib)",
        "      sub.x in //a:lib",
    ]


def test_report_without_new_offenders_counts_the_known_ones() -> None:
    known = _COLLIDED_KNOWN

    report = format_report(evaluate(_COLLIDED, {}, known), _COLLIDED, {}, refused={}, roots={})

    assert report == "mypy module names: no new offenders (2 known offenders left)."


_TWO_CONFTESTS = {
    "//a:test": _rule("py_test", srcs=("//a:tests/conftest.py",), imports=(".",)),
    "//b:test": _rule("py_test", srcs=("//b:tests/conftest.py",), imports=(".",)),
}


def _repo(tmp_path: Path, known_offenders: str = "") -> Path:
    _mypy_ini(tmp_path)
    (tmp_path / KNOWN_OFFENDERS_FILE).parent.mkdir(parents=True)
    (tmp_path / KNOWN_OFFENDERS_FILE).write_text(known_offenders)
    return tmp_path


def test_check_fails_on_a_new_collision(tmp_path: Path) -> None:
    exit_code, output = check(_TWO_CONFTESTS, _repo(tmp_path))

    assert exit_code == 1
    assert " -- tests.conftest" in output.splitlines()


def test_check_passes_with_known_collisions(tmp_path: Path) -> None:
    known = "tests.conftest a/tests/conftest.py\ntests.conftest b/tests/conftest.py\n"

    exit_code, _ = check(_TWO_CONFTESTS, _repo(tmp_path, known))

    assert exit_code == 0


def test_check_fails_on_a_new_renamed_file(tmp_path: Path) -> None:
    rules = {
        "//a:lib": _rule(srcs=("//a:sub/x.py",), imports=(".",)),
        # Makes a/sub an import root in one run over all code.
        "//a/sub:lib": _rule(srcs=("//a/sub:y.py",), imports=(".",)),
    }

    exit_code, output = check(rules, _repo(tmp_path))

    assert exit_code == 1
    assert " -- a/sub/x.py" in output.splitlines()


def test_check_fails_on_a_stale_known_offender(tmp_path: Path) -> None:
    exit_code, _ = check({}, _repo(tmp_path, "tests.gone a/tests/gone.py\n"))

    assert exit_code == 1


def test_check_fails_on_a_file_mypy_refuses(tmp_path: Path) -> None:
    rules = {"//a:lib": _rule(srcs=("//a:my-pkg/__init__.py",))}

    exit_code, _ = check(rules, _repo(tmp_path))

    assert exit_code == 1


def test_check_prints_all_offenders_in_the_file_format(tmp_path: Path) -> None:
    result = check(_TWO_CONFTESTS, _repo(tmp_path), print_offenders=True)

    assert result == (
        0,
        "tests.conftest a/tests/conftest.py\ntests.conftest b/tests/conftest.py\n",
    )


def test_check_prints_files_mypy_refuses_as_comments_and_fails(tmp_path: Path) -> None:
    rules = {"//a:lib": _rule(srcs=("//a:my-pkg/__init__.py",))}

    exit_code, output = check(rules, _repo(tmp_path), print_offenders=True)

    assert exit_code == 1
    assert output.startswith("# mypy can't name a/my-pkg/__init__.py: ")


def _bazel_on_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answers: Mapping[str, Sequence[str]],
    exit_code: int = 0,
) -> None:
    """A fake bazel that answers a query with the lines of the first pattern in answers that the
    query holds, or with nothing, and exits with exit_code."""
    cases = []
    for i, (pattern, lines) in enumerate(answers.items()):
        assert "'" not in pattern
        (tmp_path / f"answer{i}").write_text("".join(f"{line}\n" for line in lines))
        cases.append(f"*'{pattern}'*) cat '{tmp_path / f'answer{i}'}' ;;")
    bazel = tmp_path / "bin" / "bazel"
    bazel.parent.mkdir()
    bazel.write_text(f'#!/bin/sh\ncase "$2" in {" ".join(cases)} esac\nexit {exit_code}\n')
    bazel.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bazel.parent}{os.pathsep}{os.environ['PATH']}")


def _query_line(label: str, rule_class: str, **attributes: Sequence[str]) -> str:
    rule = {
        "name": label,
        "ruleClass": rule_class,
        "attribute": [{"name": n, "stringListValue": v} for n, v in attributes.items()],
    }
    return json.dumps({"type": "RULE", "rule": rule})


def test_main_fails_with_2_if_the_query_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bazel_on_path(tmp_path, monkeypatch, answers={}, exit_code=1)
    monkeypatch.setenv("BUILD_WORKSPACE_DIRECTORY", str(_repo(tmp_path)))

    assert main([]) == 2


def test_main_prints_the_offenders_with_print_offenders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    query_output = [
        _query_line(f"//{p}:test", "py_test", srcs=[f"//{p}:tests/conftest.py"], imports=["."])
        for p in ("a", "b")
    ]
    _bazel_on_path(tmp_path, monkeypatch, answers={"let t =": query_output})
    monkeypatch.setenv("BUILD_WORKSPACE_DIRECTORY", str(_repo(tmp_path)))

    exit_code = main(["--print-offenders"])

    assert exit_code == 0
    assert "tests.conftest a/tests/conftest.py" in capsys.readouterr().out.splitlines()


def test_main_queries_the_srcs_of_nested_filegroups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    query_output = [
        _query_line("//a:test", "py_test", srcs=["//a:tests/conftest.py"], imports=["."]),
        _query_line("//b:test", "py_test", srcs=["//b:files"], imports=["."]),
        _query_line("//b:files", "filegroup", srcs=["//b:more_files"]),
    ]
    srcs_output = [_query_line("//b:more_files", "filegroup", srcs=["//b:tests/conftest.py"])]
    answers = {"labels(srcs, set(": srcs_output, "let t =": query_output}
    _bazel_on_path(tmp_path, monkeypatch, answers)
    monkeypatch.setenv("BUILD_WORKSPACE_DIRECTORY", str(_repo(tmp_path)))

    exit_code = main([])

    assert exit_code == 1
    lines = capsys.readouterr().out.splitlines()
    assert "      b/tests/conftest.py (import root b, from //b:test)" in lines


def test_main_queries_the_actual_rules_of_aliases_in_srcs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    alias = {
        "name": "//b:files",
        "ruleClass": "alias",
        "attribute": [{"name": "actual", "stringValue": "//b:conftest"}],
    }
    query_output = [
        _query_line("//a:test", "py_test", srcs=["//a:tests/conftest.py"], imports=["."]),
        _query_line("//b:test", "py_test", srcs=["//b:files"], imports=["."]),
        json.dumps({"type": "RULE", "rule": alias}),
    ]
    actual_output = [_query_line("//b:conftest", "filegroup", srcs=["//b:tests/conftest.py"])]
    answers = {"labels(actual, set(": actual_output, "let t =": query_output}
    _bazel_on_path(tmp_path, monkeypatch, answers)
    monkeypatch.setenv("BUILD_WORKSPACE_DIRECTORY", str(_repo(tmp_path)))

    exit_code = main([])

    assert exit_code == 1
    lines = capsys.readouterr().out.splitlines()
    assert "      b/tests/conftest.py (import root b, from //b:test)" in lines


def test_main_queries_the_aliases_among_the_deps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    alias = {
        "name": "//a:lib",
        "ruleClass": "alias",
        "attribute": [{"name": "actual", "stringValue": "//a/sub:lib"}],
    }
    query_output = [
        _query_line("//a:test", "py_test", srcs=["//a:sub/test_x.py"], deps=["//a:lib"]),
        _query_line("//a/sub:lib", "py_library", srcs=["//a/sub:y.py"], imports=["."]),
    ]
    # Only the aliases of the whole repository hold one that no srcs name.
    answers = {
        'kind("^alias rule$", //...)': [*query_output, json.dumps({"type": "RULE", "rule": alias})],
        "let t =": query_output,
    }
    _bazel_on_path(tmp_path, monkeypatch, answers)
    monkeypatch.setenv("BUILD_WORKSPACE_DIRECTORY", str(_repo(tmp_path)))

    exit_code = main([])

    assert exit_code == 0, capsys.readouterr().out
