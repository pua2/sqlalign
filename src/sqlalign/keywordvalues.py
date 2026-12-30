"""Words that stand where a value goes but are the dialect's own keywords.

`ENCODE az64`, `STORED AS parquet`, `USING delta` and `OUTPUT inserted.id` hold a word that
the parse keeps as a name (a `Var` or an unquoted identifier), so nothing in the tree says
it is a keyword. The dialects' documentation does: each closed list below is the one its
own docs give for that position, and a word that is not on it (a class name in `USING`, a
codec a later release adds) is the author's and keeps its case. letter case is all that
changes, and only for a word on its list, in the position the list is for.
"""
from sqlglot import exp

from sqlalign.spelling import _cast_type

# Redshift, a column's `ENCODE`: the compression encodings its column docs list. (`ENCODE AUTO`
# is a table's attribute, not a column's, and sqlfluff does not read it as a keyword either.)
ENCODINGS = frozenset([
    "AZ64", "BYTEDICT", "DELTA", "DELTA32K", "LZO", "MOSTLY8", "MOSTLY16", "MOSTLY32",
    "RAW", "RUNLENGTH", "TEXT255", "TEXT32K", "ZSTD",
])

# Redshift Spectrum and Hive, `STORED AS`: file formats. `JSONFILE` is Hive's alone: Redshift's
# list does not have it and sqlfluff does not read it as a keyword there.
FILE_FORMATS = frozenset(["AVRO", "ORC", "PARQUET", "RCFILE", "SEQUENCEFILE", "TEXTFILE"])
HIVE_FILE_FORMATS = FILE_FORMATS | {"JSONFILE"}

# Databricks, `CREATE TABLE ... USING`: the data sources its docs list that sqlfluff reads as
# keywords. `HIVE` and `LIBSVM` are left out because sqlfluff parses them as object references,
# so upper-casing one would make CP02 report a name the author never wrote that way.
DATA_SOURCES = frozenset([
    "AVRO", "BINARYFILE", "CSV", "DELTA", "ICEBERG", "JDBC", "JSON", "ORC", "PARQUET", "TEXT",
])

# `COPY t FROM stdin`, `COPY t TO stdout`: the stream, which the parse keeps as a name.
COPY_STREAMS = frozenset(("STDIN", "STDOUT"))

# T-SQL, the options of `WITH (...)` on a table or an index, and the words their values take:
# the ones sqlfluff reads as keywords. (`XML_COMPRESSION` is not one: it does not parse there.)
WITH_OPTIONS = frozenset([
    "PAD_INDEX", "FILLFACTOR", "IGNORE_DUP_KEY", "STATISTICS_NORECOMPUTE",
    "STATISTICS_INCREMENTAL", "ALLOW_ROW_LOCKS", "ALLOW_PAGE_LOCKS",
    "OPTIMIZE_FOR_SEQUENTIAL_KEY", "SORT_IN_TEMPDB", "ONLINE", "RESUMABLE", "MAX_DURATION",
    "DROP_EXISTING", "MAXDOP", "DATA_COMPRESSION", "COMPRESSION_DELAY", "BUCKET_COUNT",
    "MEMORY_OPTIMIZED", "DURABILITY", "LEDGER", "SYSTEM_VERSIONING",
])
WITH_VALUES = frozenset([
    "ON", "OFF", "NONE", "ROW", "PAGE", "COLUMNSTORE", "COLUMNSTORE_ARCHIVE", "SCHEMA_ONLY",
    "SCHEMA_AND_DATA",
])

# T-SQL, `OUTPUT`: the two pseudo-tables, and the column of a MERGE's action.
PSEUDO_TABLES = frozenset(("INSERTED", "DELETED"))
ACTION = "$ACTION"


def _word(node) -> str | None:
    if isinstance(node, exp.Var) and isinstance(node.this, str):
        return node.this
    if (isinstance(node, exp.Identifier) and isinstance(node.this, str)
            and not node.args.get("quoted")):
        return node.this
    return None


def is_set_value(column: exp.Column) -> bool:
    """Whether `column` is the value of an `UPDATE ... SET x = value`, where the parse reads
    `DEFAULT` as a column's name."""
    pair = column.parent
    return (isinstance(pair, exp.EQ) and column is pair.args.get("expression")
            and isinstance(pair.parent, exp.Update) and pair.arg_key == "expressions")


def is_value(node: exp.Expression, dialect: str) -> bool:
    """Whether `node` (a `Var` or an unquoted identifier) is a keyword value, by where it
    stands in its own tree."""
    word = _word(node)
    if word is None:
        return False
    parent = node.parent
    folded = word.upper()
    if isinstance(parent, exp.Copy) and node.arg_key == "files":
        return folded in COPY_STREAMS
    if (folded == "DEFAULT" and isinstance(parent, exp.Column) and not parent.args.get("table")
            and node is parent.this):
        return dialect != "snowflake" and is_set_value(parent)   # not in Snowflake's UPDATE docs
    if isinstance(parent, exp.EncodeColumnConstraint):
        return dialect == "redshift" and folded in ENCODINGS
    if isinstance(parent, exp.FileFormatProperty) and node is parent.this:
        if parent.args.get("hive_format"):
            return folded in (HIVE_FILE_FORMATS if dialect == "databricks" else FILE_FORMATS)
        return dialect == "databricks" and folded in DATA_SOURCES
    if dialect == "tsql" and isinstance(parent, exp.Property) and isinstance(node, exp.Var):
        name = _word(parent.this)
        if node is parent.this:
            return folded in WITH_OPTIONS
        return node is parent.args.get("value") and name is not None \
            and name.upper() in WITH_OPTIONS and folded in WITH_VALUES
    if dialect != "tsql" or not isinstance(node, exp.Identifier):
        return False
    if isinstance(parent, exp.ColumnDef) and node is parent.this:
        return folded == "INDEX"        # `INDEX ix (a)`: sqlglot reads it as a column
    column = parent if isinstance(parent, exp.Column) else None
    if column is None or column.find_ancestor(exp.Returning) is None:
        return False
    if node is column.args.get("table"):
        return folded in PSEUDO_TABLES
    return node is column.this and not column.args.get("table") and folded == ACTION


def values(tree: exp.Expression, dialect: str) -> list[exp.Expression]:
    """Every keyword value in `tree`, in walk order."""
    return [node for node in tree.walk() if _word(node) is not None and is_value(node, dialect)]


# The dialects whose routines take an argument with no name, so that its one word is its type.
_UNNAMED_ARGUMENTS = frozenset({"postgres", "redshift"})


def may_hold_unnamed(statement: str, dialect: str) -> bool:
    """Whether `statement` can hold an argument with no name, without parsing it."""
    low = statement.lower()
    return dialect.lower() in _UNNAMED_ARGUMENTS and ("function" in low or "procedure" in low)


def unnamed_types(tree: exp.Expression, dialect: str) -> list[exp.Identifier]:
    """The built-in types standing where an argument's name would (`f(INT)`, `f(INT DEFAULT
    1)`), in a routine's parameters or a signature (`COMMENT ON FUNCTION`, `GRANT ... ON
    FUNCTION`): sqlglot reads each as a name. A named argument (`date date`) has a type after
    its name and is not one; neither is a type of the author's own, which is a name."""
    if dialect.lower() not in _UNNAMED_ARGUMENTS:
        return []
    found: list = []
    for node in tree.find_all(exp.UserDefinedFunction):
        for arg in node.expressions:
            if isinstance(arg, exp.ColumnDef) and arg.args.get("kind") is None:
                found.append(arg.this)
            else:
                found.append(arg)
    for node in tree.find_all(exp.Grant, exp.Revoke):
        securable = node.args.get("securable")
        call = securable.this if isinstance(securable, exp.Table) else None
        if (str(node.args.get("kind") or "").upper() in ("FUNCTION", "PROCEDURE")
                and isinstance(call, exp.Anonymous)):
            found += [arg.this for arg in call.expressions
                      if isinstance(arg, exp.Column) and not arg.table]
    return [ident for ident in found
            if isinstance(ident, exp.Identifier) and not ident.quoted
            and _cast_type(ident.this, dialect) not in (None, exp.DataType.Type.USERDEFINED)]
