from hdbcli import dbapi

from utils.logging import get_logger

logger = get_logger(__name__)

_ERR_SQL_INV_TABLE = 259  # HANA error code for invalid/missing table name


def quote_identifier(name: str) -> str:
    """Quote a HANA identifier, escaping embedded double quotes."""
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def create_hana_connection(url: str, port: int, user: str, password: str, schema: str = "") -> dbapi.Connection | None:
    """Create a connection to the Hana Cloud DB.

    If schema is non-empty, it becomes the connection's current schema, independently of the login user.
    An empty schema keeps the connection's default schema. Returns None if connecting or selecting the
    schema fails, so the caller never receives a connection that uses an unintended schema.
    """
    log_extra = {"url": url, "port": port, "user": user, "schema": schema or "<connection default>"}
    logger.info("Connecting to HANA Cloud", extra=log_extra)
    try:
        connection = dbapi.connect(
            address=url,
            port=port,
            user=user,
            password=password,
        )
    except dbapi.Error:
        logger.exception("Connection to Hana Cloud failed.", extra=log_extra)
        return None
    except Exception:
        logger.exception("Unknown error while connecting to Hana Cloud.", extra=log_extra)
        return None

    if schema:
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"SET SCHEMA {quote_identifier(schema)}")
        except Exception:
            logger.exception("Failed to select HANA schema.", extra=log_extra)
            connection.close()
            return None

    logger.info("Connected to HANA Cloud", extra=log_extra)
    return connection


def list_tables(connection: dbapi.Connection) -> list[tuple[str, int, int]]:
    """Return all tables in the connection's current schema as (name, row_count, size_bytes) tuples."""
    sql = (
        "SELECT TABLE_NAME, RECORD_COUNT, TABLE_SIZE FROM M_TABLES "
        "WHERE SCHEMA_NAME = CURRENT_SCHEMA ORDER BY TABLE_NAME"
    )
    with connection.cursor() as cursor:
        cursor.execute(sql)
        rows: list[tuple[str, int, int]] = cursor.fetchall()
        return rows


def drop_table(connection: dbapi.Connection, table_name: str) -> None:
    """Drop a table from the connection's current schema. Silently ignores missing tables (error 259)."""
    sql = f"DROP TABLE {quote_identifier(table_name)}"
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql)
        connection.commit()
        logger.info(f"Dropped table {table_name}.")
    except dbapi.ProgrammingError as e:
        if e.errorcode == _ERR_SQL_INV_TABLE:
            logger.warning(f"Table {table_name} does not exist, nothing to drop.")
            return
        logger.exception(f"Error dropping table {table_name}.")
        raise
    except Exception:
        logger.exception(f"Error dropping table {table_name}.")
        raise
