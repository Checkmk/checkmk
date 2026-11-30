# Adapted from https://github.com/1e100/bazel_doctest/tree/master
"""Implements Python doctest support for Bazel."""

load("@rules_python//python:defs.bzl", "PyInfo", "py_test")

DOCTEST_TPL = r"""
import doctest
import fnmatch
import os
import re
import sys
import time
import unittest
from xml.etree import ElementTree

# The class name of each doctest's test case, by its ID: the path of its module's file, as pytest
# names it
_CLASSNAMES = {}


def _id(test):
    # Under -OO, DocTestSuite gives a SkipDocTestCase, whose id() fails.
    if isinstance(test, doctest.SkipDocTestCase):
        return test.module.__name__
    return test.id()


def _uncollectable(module, error):
    # A module whose doctests cannot be collected, as a test case of its own as with pytest: it
    # fails with the reason, or is skipped if the module skips itself on import. Not a TestCase
    # class, which unittest.main would run on its own.
    def collect():
        raise error

    collect.__name__ = module
    return unittest.FunctionTestCase(collect, description=module)


def load_tests(loader, tests, ignore):
%ADD_TESTS%
    # bazel test --test_filter=<pattern> selects doctests by name as unittest's -k does, which
    # doesn't reach the suites of load_tests.
    if (pattern := os.environ.get("TESTBRIDGE_TEST_ONLY")) is not None:
        tests = _matching(tests, pattern if "*" in pattern else "*%s*" % pattern)
    return tests


def _matching(tests, pattern):
    selected = unittest.TestSuite()
    for test in tests:
        if isinstance(test, unittest.TestSuite):
            selected.addTests(_matching(test, pattern))
        elif fnmatch.fnmatchcase(_id(test), pattern):
            selected.addTest(test)
    return selected


def _message(err):
    # The exception, e.g. "ValueError: no value", with the failed example of a doctest
    kind, exception = err[0], err[1]
    name = kind.__qualname__
    if kind.__module__ != "builtins":
        name = "%s.%s" % (kind.__module__, name)
    try:
        text = str(exception)
    except Exception:
        text = "<exception str() failed>"
    lines = text.strip().splitlines()
    if not lines:
        return name
    if lines[0] == "Failed example:" and len(lines) > 1:
        return "%s: %s %s" % (name, lines[0], lines[1].strip())
    return "%s: %s" % (name, lines[0])


class _Result(unittest.TextTestResult):
    # Each doctest's ID, duration, outcome ("" for a pass), message and details, for test.xml

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cases = []
        self._test = None
        self._started = 0.0
        self._outcome, self._message, self._details = "", "", []

    def startTest(self, test):
        self._test = test
        self._started = time.monotonic()
        self._outcome, self._message, self._details = "", "", []
        super().startTest(test)

    def stopTest(self, test):
        super().stopTest(test)
        duration = time.monotonic() - self._started
        details = "\n".join(self._details)
        self.cases.append((_id(test), duration, self._outcome, self._message, details))

    def _record(self, outcome, message, details):
        # An error outweighs a failure, and both a skip. Of two of a kind, the first one tells.
        if self._outcome in ("", "skipped") or (outcome == "error" and self._outcome != "error"):
            self._outcome, self._message = outcome, message
        self._details.append(details)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._record("failure", _message(err), self.failures[-1][1])

    def addError(self, test, err):
        super().addError(test, err)
        self._record("error", _message(err), self.errors[-1][1])

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        # A skipped example comes as a skipped subtest, see below. Only a doctest whose examples
        # were all skipped is skipped itself.
        if test is self._test:
            self._record("skipped", reason, reason)

    def addSubTest(self, test, subtest, err):
        # Since Python 3.15, a doctest reports each example as a subtest, and then its own pass.
        super().addSubTest(test, subtest, err)
        if err is not None:
            failed = issubclass(err[0], test.failureException)
            outcome, recorded = ("failure", self.failures) if failed else ("error", self.errors)
            self._record(outcome, _message(err), recorded[-1][1])


class _Runner(unittest.TextTestRunner):
    resultclass = _Result


# What XML 1.0 doesn't allow, e.g. the escape sequences of colored output
_NOT_IN_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _xml_text(text):
    return _NOT_IN_XML.sub(lambda match: ascii(match.group())[1:-1], text)


def _write_junit_xml(path, suite_name, cases, seconds):
    # One test case per doctest, named as pytest names doctests: the doctest's full name, in a
    # class named after the path of its module's file
    suite = ElementTree.Element(
        "testsuite",
        name=_xml_text(suite_name),
        tests=str(len(cases)),
        failures=str(sum(case[2] == "failure" for case in cases)),
        errors=str(sum(case[2] == "error" for case in cases)),
        skipped=str(sum(case[2] == "skipped" for case in cases)),
        time="%.3f" % seconds,
    )
    for name, duration, outcome, message, details in cases:
        case = ElementTree.SubElement(
            suite,
            "testcase",
            name=_xml_text(name),
            classname=_xml_text(_CLASSNAMES.get(name) or name.rpartition(".")[0] or name),
            time="%.3f" % duration,
        )
        if outcome:
            failure = ElementTree.SubElement(case, outcome, message=_xml_text(message))
            failure.text = _xml_text(details)
    testsuites = ElementTree.Element("testsuites")
    testsuites.append(suite)
    ElementTree.ElementTree(testsuites).write(path, encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    started = time.monotonic()
    # unittest.main takes the test arguments, e.g. -v, and shows warnings as it does by default.
    result = unittest.main(testRunner=_Runner, exit=False).result
    if result.testsRun == 0 and "TESTBRIDGE_TEST_ONLY" in os.environ:
        # A filter that selects nothing fails, as with unittest and pytest. Without a test.xml of
        # its own, Bazel writes one that reports it.
        print("No doctest matches the test filter %r." % os.environ["TESTBRIDGE_TEST_ONLY"])
        sys.exit(5)
    if (junit_xml := os.environ.get("XML_OUTPUT_FILE")) is not None:
        seconds = time.monotonic() - started
        _write_junit_xml(junit_xml, os.environ.get("TEST_TARGET", ""), result.cases, seconds)
    # No doctest is not an error.
    sys.exit(0 if result.wasSuccessful() else 1)
"""

# TODO: Make `ELLIPSIS` optional?
ADD_TESTS_TPL = r"""
    try:
        suite = doctest.DocTestSuite('{module}', optionflags=doctest.ELLIPSIS)
    except SystemExit:
        print('ERROR: "{module}" failed to load:  Early exit.')
        sys.exit(1)
    except Exception as error:
        suite = unittest.TestSuite([_uncollectable('{module}', error)])
    _CLASSNAMES.update((_id(case), {classname}) for case in suite)
    tests.addTests(suite)
"""

def _import_roots(src, workspace_name):
    roots = []
    for imp in src[PyInfo].imports.to_list():
        if imp == workspace_name:
            roots.append("")
        elif imp.startswith(workspace_name + "/"):
            roots.append(imp[len(workspace_name) + 1:])
    return roots

def _file_to_module(file, import_roots):
    if file.basename == "__init__.py":
        path = file.dirname
    else:
        path = file.path[:-len(file.extension) - 1]

    best_root = None
    for root in import_roots:
        if (root == "" or path.startswith(root + "/")) and (best_root == None or len(root) > len(best_root)):
            best_root = root
    if best_root:
        path = path[len(best_root) + 1:]
    return path.replace("/", ".")

def _impl(ctx):
    modules = []
    for src in ctx.attr.srcs:
        import_roots = _import_roots(src, ctx.workspace_name)
        modules.extend([
            ADD_TESTS_TPL.format(
                module = _file_to_module(file, import_roots),
                # The path within its repository, also for a file of an external one
                classname = repr(file.short_path.removeprefix("../")[:-len(".py")].replace("/", ".")),
            )
            for file in src.files.to_list()
            if file.is_source and file.extension == "py"
        ])
    runner = ctx.actions.declare_file(ctx.attr.name)
    content = DOCTEST_TPL.replace("%ADD_TESTS%", "\n".join(modules))
    ctx.actions.write(
        runner,
        content = content,
    )
    return [
        DefaultInfo(files = depset([runner])),
    ]

_runner = rule(
    implementation = _impl,
    attrs = {
        "srcs": attr.label_list(
            mandatory = True,
            providers = [DefaultInfo, PyInfo],
            doc = "List of Python targets potentially containing doctests.",
        ),
    },
)

# Deliberately using the required _test convention
# so that this is easy to search for.
def py_doc_test(name, srcs, deps = [], tags = [], **kwargs):
    runner_py = name + "-doctest-runner.py"
    _runner(
        name = runner_py,
        srcs = srcs,
        testonly = True,
    )
    py_test(
        name = name,
        srcs = [runner_py],
        deps = srcs + deps,
        main = runner_py,
        # "doctest" allows running all doctests via --test_tag_filters;
        # the generated runner is not worth type checking.
        tags = tags + ["doctest", "no-mypy"],
        **kwargs
    )
