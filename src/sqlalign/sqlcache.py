"""Tokens, each computed once per distinct text.

A statement is tokenized many times on its way through: the layout reads its
tokens for source spellings, and each guard tokenizes it again. sqlglot does each
from scratch, and tokenizing is most of what parsing costs, so the same text was
tokenized about ten times.

Keyed by the text and the dialect (or tokenizer class), so a hit is exactly what
a fresh call would have returned. Tokens come back as a tuple and are read only.

Parse trees are deliberately not cached here. Callers stamp, normalize and respell
the trees they get, so a cache would have to hand out a copy, and copying a tree
costs about as much as parsing it for a text that is parsed only once or twice:
measured on a plpgsql body it was slower than not caching.
"""
from functools import lru_cache

import sqlglot

_SIZE = 512


@lru_cache(maxsize=_SIZE)
def tokens(sql: str, dialect) -> tuple:
    """`sqlglot.Dialect.get_or_raise(dialect).tokenize(sql)`."""
    return tuple(sqlglot.Dialect.get_or_raise(dialect).tokenize(sql))


@lru_cache(maxsize=_SIZE)
def class_tokens(sql: str, tokenizer_class) -> tuple:
    """`tokenizer_class().tokenize(sql)`: a dialect's tokenizer class, or the
    guard tokenizer built from it."""
    return tuple(tokenizer_class().tokenize(sql))
