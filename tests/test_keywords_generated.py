"""`keywords.py` is what `tools/gen_keywords.py` writes."""
import importlib.util
import pathlib

import pytest
import sqlglot

ROOT = pathlib.Path(__file__).resolve().parent.parent
# The generator reads sqlglot's parser source, so what it writes depends on the
# sqlglot version; the committed file is built under the locked one.
LOCKED = "30.14.0"


@pytest.mark.skipif(sqlglot.__version__ != LOCKED,
                    reason=f"keywords.py is generated under the locked sqlglot ({LOCKED}); "
                           "the generator reads that version's parser source, so another "
                           "release writes a different file. The checked-in sets are "
                           "pinned instead (test_token_guard_names.py).")
def test_keywords_py_is_what_the_generator_writes():
    path = ROOT / "tools" / "gen_keywords.py"
    spec = importlib.util.spec_from_file_location("gen_keywords", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert (ROOT / "src" / "sqlalign" / "keywords.py").read_text() == module.render()
