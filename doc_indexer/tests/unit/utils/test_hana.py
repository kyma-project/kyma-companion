from unittest.mock import MagicMock, patch

import pytest
from hdbcli import dbapi
from utils.hana import create_hana_connection, drop_table, list_tables, quote_identifier

pytestmark = pytest.mark.unit


def _cursor(connection: MagicMock) -> MagicMock:
    """Return the cursor yielded by `with connection.cursor() as cursor`."""
    return connection.cursor.return_value.__enter__.return_value


@pytest.mark.parametrize(
    "name, expected",
    [
        ("AIFORCE2", '"AIFORCE2"'),
        ("Existing-Schema", '"Existing-Schema"'),
        ('schema"name', '"schema""name"'),
        ('x"; DROP TABLE kyma_docs; --', '"x""; DROP TABLE kyma_docs; --"'),
    ],
)
def test_quote_identifier_escapes_double_quotes(name, expected):
    assert quote_identifier(name) == expected


@pytest.mark.parametrize(
    "schema, expected_sql",
    [
        ("", None),
        ("AIFORCE2", 'SET SCHEMA "AIFORCE2"'),
        ("Existing-Schema", 'SET SCHEMA "Existing-Schema"'),
        ('schema"name', 'SET SCHEMA "schema""name"'),
    ],
)
def test_create_hana_connection_selects_configured_schema(schema, expected_sql):
    """The configured schema is selected independently of the login user; empty keeps the default."""
    with patch("utils.hana.dbapi.connect") as connect:
        connection = connect.return_value
        result = create_hana_connection("hana.example.com", 443, "new-user", "secret", schema)

    assert result is connection
    connect.assert_called_once_with(address="hana.example.com", port=443, user="new-user", password="secret")
    if expected_sql is None:
        connection.cursor.assert_not_called()
    else:
        _cursor(connection).execute.assert_called_once_with(expected_sql)
    connection.close.assert_not_called()


def test_create_hana_connection_defaults_to_connection_schema():
    """Callers that omit the schema keep the connection's default schema."""
    with patch("utils.hana.dbapi.connect") as connect:
        result = create_hana_connection("hana.example.com", 443, "user", "secret")

    assert result is connect.return_value
    connect.return_value.cursor.assert_not_called()


@pytest.mark.parametrize("failure_at", ["cursor", "execute"])
def test_create_hana_connection_closes_connection_when_schema_selection_fails(failure_at):
    """Never return a connection that would silently use a different schema."""
    error = dbapi.Error(362, "invalid schema name")
    with patch("utils.hana.dbapi.connect") as connect:
        connection = connect.return_value
        if failure_at == "cursor":
            connection.cursor.side_effect = error
        else:
            _cursor(connection).execute.side_effect = error
        result = create_hana_connection("hana.example.com", 443, "user", "secret", "missing-schema")

    assert result is None
    connection.close.assert_called_once_with()


def test_create_hana_connection_returns_none_when_connect_fails():
    with patch("utils.hana.dbapi.connect", side_effect=dbapi.Error(10, "authentication failed")):
        assert create_hana_connection("hana.example.com", 443, "user", "secret", "AIFORCE2") is None


def test_list_tables_uses_current_schema():
    """Tables are listed from the connection's current schema, not the login user's schema."""
    connection = MagicMock()
    rows = [("kyma_docs", 10, 2048)]
    _cursor(connection).fetchall.return_value = rows

    assert list_tables(connection) == rows

    sql = _cursor(connection).execute.call_args.args[0]
    assert "SCHEMA_NAME = CURRENT_SCHEMA" in sql
    assert _cursor(connection).execute.call_args.args[1:] == ()


@pytest.mark.parametrize(
    "table_name, expected_sql",
    [
        ("kyma_docs", 'DROP TABLE "kyma_docs"'),
        ('odd"name', 'DROP TABLE "odd""name"'),
    ],
)
def test_drop_table_targets_current_schema(table_name, expected_sql):
    """The unqualified, quoted table resolves against the connection's current schema."""
    connection = MagicMock()

    drop_table(connection, table_name)

    _cursor(connection).execute.assert_called_once_with(expected_sql)
    connection.commit.assert_called_once_with()


def test_drop_table_ignores_missing_table():
    connection = MagicMock()
    _cursor(connection).execute.side_effect = dbapi.ProgrammingError(259, "invalid table name")

    drop_table(connection, "missing")

    connection.commit.assert_not_called()


def test_drop_table_reraises_other_errors():
    connection = MagicMock()
    error = dbapi.ProgrammingError(258, "insufficient privilege")
    _cursor(connection).execute.side_effect = error

    with pytest.raises(dbapi.ProgrammingError) as raised:
        drop_table(connection, "kyma_docs")

    assert raised.value is error
