"""The versions to store with a hash."""

from importlib.metadata import version

__version__ = version("parsersql-python")

# Change it in the same commit as extern/ParserSQL. CI compares the two.
PARSERSQL_VERSION = "1.2.0"
