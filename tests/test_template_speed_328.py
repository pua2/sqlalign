"""`templating.mask` asks, for each template, whether it stands between statements.
The answer stops at the last standing template instead of walking back over every
earlier one, and is the answer the full walk gave."""
import random

from sqlalign import templating

PIECES = ("{{ m }}", "{{ m }}", "{{ m }}", "{% if x %}", "{% endif %}", "{# c #}", "@m",
          "-- note", "-- {{ n }}", "/* b\n */", "/* b */", ";", "; ", " ", "  ", "\t",
          "\n", "\n", "\n", "\r\n", "select 1", "'{{ q }}'", "'a\n-- b'", "\f")


def full_walk(text, at, alone):
    """The rule as it was: over every standing template back to a `;` or the start."""
    j = at
    while True:
        while j and text[j - 1] in " \t\r\n":
            j -= 1
        if not j or text[j - 1] == ";":
            return True
        span = next((s for s in alone if s[1] == j), None)
        if span is not None:
            j = span[0]
            continue
        line_start = text.rfind("\n", 0, j) + 1
        if not text[line_start:j].lstrip().startswith("--"):
            return False
        j = line_start


def mixed(seed):
    pick = random.Random(seed)
    return "".join(pick.choice(PIECES) for _ in range(pick.randrange(1, 40)))


def test_mask_stands_the_templates_the_full_walk_stood(monkeypatch):
    texts = [mixed(seed) for seed in range(3000)]
    masked = [templating.mask(text, "postgres", blocks=[]) for text in texts]
    alone, answers = [], []

    def old(text, at, stood):
        answer = full_walk(text, at, alone)
        if answer:                              # `mask` asks of a template that ends its line
            alone.append((at, templating._template_end(text, at, "postgres")))
        answers.append(answer)
        return answer

    monkeypatch.setattr(templating, "_between_statements", old)
    for text, now in zip(texts, masked, strict=True):
        alone.clear()
        assert templating.mask(text, "postgres", blocks=[]) == now, repr(text)
    assert answers.count(True) > 500 and answers.count(False) > 500


class Counted(str):
    """A text that counts the times it is read at a place."""
    reads = 0

    def __getitem__(self, key):
        Counted.reads += 1
        return super().__getitem__(key)


def reads(rows):
    Counted.reads = 0
    masked, replacements = templating.mask(Counted("{{ m }}\n" * rows))
    assert len(replacements) == rows and masked.count("--") == rows
    return Counted.reads


def test_reading_grows_with_the_rows_not_their_square():
    assert reads(400) < 2.5 * reads(200)
