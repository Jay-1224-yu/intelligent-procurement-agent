"""MySQL connection and the SQL dialect used by the Store API."""

import hashlib
import os
import re

import pymysql
from pymysql.constants import CLIENT
from backend.settings import PROJECT_ROOT


def mysql_options():
    database = os.getenv("MYSQL_DATABASE", "procurement_ai")
    if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", database):
        raise ValueError("MYSQL_DATABASE must contain 1–64 letters, digits or underscores")
    return {
        "host":os.getenv("MYSQL_HOST", "127.0.0.1"), "port":int(os.getenv("MYSQL_PORT", "3306")),
        "user":os.getenv("MYSQL_USER", "root"), "password":os.getenv("MYSQL_PASSWORD", ""),
        "database":database, "charset":"utf8mb4", "cursorclass":pymysql.cursors.DictCursor,
        "autocommit":True, "connect_timeout":5, "read_timeout":30, "write_timeout":30,
        "client_flag":CLIENT.FOUND_ROWS,
    }


def mysql_sql(statement):
    sql = statement.replace("%", "%%").replace("?", "%s")
    sql = re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO", "INSERT IGNORE INTO", sql, flags=re.I)
    sql = sql.replace("id LIKE '%%:pending:' || %s", "id LIKE CONCAT('%%:pending:', %s)")
    sql = re.sub(r"ON\s+CONFLICT\s*\([\w,\s]+\)\s+DO\s+UPDATE\s+SET", "ON DUPLICATE KEY UPDATE", sql, flags=re.I)
    return re.sub(r"excluded\.(\w+)", r"VALUES(\1)", sql, flags=re.I)


class MySQLConnection:
    def __init__(self):
        options = mysql_options()
        self.database = options.pop("database")
        self.connection_options = options
        self.connection = pymysql.connect(**options)
        self.in_transaction = False
        self.lock_name = "procurement:" + hashlib.sha256(self.database.encode()).hexdigest()[:32]
        try:
            with self.connection.cursor() as cursor:
                cursor.execute(f"CREATE DATABASE IF NOT EXISTS `{self.database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_bin")
            self.connection.select_db(self.database)
            schema = (PROJECT_ROOT/"backend/infrastructure/mysql_schema.sql").read_text(encoding="utf-8")
            for statement in schema.split(";"):
                if statement.strip():
                    with self.connection.cursor() as cursor:
                        cursor.execute(statement)
        except BaseException:
            self.connection.close()
            raise

    def execute(self, statement, params=()):
        self._ping()
        cursor = self.connection.cursor()
        try:
            cursor.execute(mysql_sql(statement), params)
        except BaseException:
            cursor.close()
            raise
        return cursor

    def _ping(self):
        try:
            self.connection.ping(reconnect=False)
        except pymysql.Error:
            if self.in_transaction:
                raise
            self.connection = pymysql.connect(database=self.database,**self.connection_options)

    def begin(self):
        # Match Store's serialized write semantics across service processes.
        self._ping()
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT GET_LOCK(%s, 10) AS acquired", (self.lock_name,))
            if cursor.fetchone()["acquired"] != 1:
                raise pymysql.OperationalError("Timed out waiting for the procurement transaction lock")
        try:
            self.connection.begin()
            self.in_transaction = True
        except BaseException:
            self._release()
            raise

    def _release(self):
        self.in_transaction = False
        if self.connection.open:
            with self.connection.cursor() as cursor:
                cursor.execute("SELECT RELEASE_LOCK(%s)", (self.lock_name,))

    def commit(self):
        try:
            self.connection.commit()
        finally:
            self._release()

    def rollback(self):
        try:
            self.connection.rollback()
        finally:
            self._release()

    def close(self):
        self.connection.close()
