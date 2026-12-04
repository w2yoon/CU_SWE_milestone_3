import shutil

import pytest

from minisweagent.tools import api_coverage

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")


@pytest.mark.parametrize(
    ("html", "verdict"),
    [
        ("<script>const a = 1;</script><script type='application/json'>{bad</script>", "OK"),
        ("<script type=module>import x from './x.js'; await x;</script>", "OK"),
        ("<script src='https://example.invalid/a.js'></script>", "OK"),
        ("<script>const a = 1;</script><script>let b = 'x\ny';</script>", "ERROR"),
        ("<script>x.innerHTML='<b style='display:none'>';</script>", "ERROR"),
    ],
)
def test_check_scripts_flags_only_unparsable_javascript(html, verdict):
    api_coverage.results.clear()
    api_coverage.DEADLINE = float("inf")
    api_coverage.check_scripts(html)
    assert [r[1] for r in api_coverage.results] == [verdict]
    assert ("SyntaxError" in api_coverage.results[0][3]) == (verdict == "ERROR")
