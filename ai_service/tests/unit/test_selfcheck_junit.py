from scripts import selfcheck_ai_native as gate
import pytest


@pytest.mark.parametrize("xml,expected", [
    ('<testsuites/>', False),
    ('<testsuite tests="0" failures="0" errors="0"/>', False),
    ('<testsuite tests="3" failures="0" errors="0"/>', True),
    ('<testsuites><testsuite tests="3"/><testsuite tests="2" failures="1"/></testsuites>', False),
    ('<testsuites><testsuite tests="3"/><testsuite tests="2"/></testsuites>', True),
    ('<broken', False),
    ('<testsuite tests="invalid"/>', False),
])
def test_junit_gate(tmp_path, monkeypatch, xml, expected):
    report = tmp_path / "eval" / "results" / "unit_junit.xml"
    report.parent.mkdir(parents=True)
    report.write_text(xml, encoding="utf-8")
    monkeypatch.setattr(gate, "SERVICE_ROOT", str(tmp_path))
    assert gate._unit_junit_ok()[0] is expected
