# Changelog

Versions follow [semantic versioning](https://semver.org). Before 1.0, a new minor version can change the interface.
Digests can change when ParserSQL changes, so each entry says which ParserSQL is inside.

## Unreleased

ParserSQL is still 1.2.0, so no digest changes.

- `parsersql.PARSERSQL_VERSION` is the version of ParserSQL inside, to store with a hash. `parsersql.__version__` is the version of this module.

## 0.2.0 (2026-12-31)

- `sources.binlog_events` gives every event of a binary log or relay log, with its header, and can start at any transaction.

## 0.1.0 (2026-12-30)

The first version, with ParserSQL 1.2.0. Install `parsersql-python`, and import `parsersql`.

- `parse` and `digest` for MySQL and PostgreSQL statements, with errors for SQL that wasn't read completely.
- `sources.general_log` for the general log of MySQL 5.6 and later, Percona Server and MariaDB.
- `sources.processlist` for the output of `SHOW FULL PROCESSLIST\G`.
- `sources.binlog` for binary logs and relay logs, with row changes and compressed transactions.
