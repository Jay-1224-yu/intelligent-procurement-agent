"""Migrate a frozen SQLite database into an empty project MySQL database."""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from contextlib import closing

from backend.infrastructure.database import Store
from backend.settings import PROJECT_ROOT


def table_columns(source, table):
    return [row["name"] for row in source.execute(f"PRAGMA table_info(`{table}`)")]


def row_digest(rows, columns):
    digest = hashlib.sha256()
    for row in rows:
        values = [row[column].hex() if isinstance(row[column],bytes) else row[column] for column in columns]
        digest.update(json.dumps(values,ensure_ascii=False,separators=(",", ":")).encode())
        digest.update(b"\n")
    return digest.hexdigest()


def migrate(source_path, *, verify_only=False):
    source_path = source_path.resolve()
    if not source_path.is_file():
        raise ValueError("找不到源 SQLite 数据库。")
    source = sqlite3.connect(source_path.as_uri()+"?mode=ro",uri=True)
    source.row_factory = sqlite3.Row
    destination = Store(backend="mysql")
    try:
        if source.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or source.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("源数据库完整性或外键检查失败。")
        tables = [r["name"] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]
        for table, column in (("knowledge","data"),("reports","data"),("tasks","input")):
            sample = source.execute(f"SELECT `{column}` FROM `{table}` LIMIT 1").fetchone()
            if sample:
                destination.read(sample[0])
        if not verify_only:
            if any(destination.one(f"SELECT count(*) AS n FROM `{table}`")["n"] for table in tables):
                raise ValueError("目标库已有数据，请选择一个空的项目数据库，避免覆盖。")
            with destination.transaction():
                for table in tables:
                    columns = table_columns(source,table)
                    names = ",".join(f"`{name}`" for name in columns)
                    marks = ",".join("?" for _ in columns)
                    rows = source.execute(f"SELECT {names} FROM `{table}`")
                    for row in rows:
                        destination.execute(f"INSERT INTO `{table}` ({names}) VALUES ({marks})",*row)
                compare_tables(source,destination,tables)
            sequences = dict(source.execute("SELECT name,seq FROM sqlite_sequence"))
            for table in ("tasks","procurement_events"):
                current = destination.one(f"SELECT coalesce(max(seq),0) AS n FROM `{table}`")["n"]
                next_id = max(current,sequences.get(table,0))+1
                destination.execute(f"ALTER TABLE `{table}` AUTO_INCREMENT={next_id}")
        return compare_tables(source,destination,tables)
    finally:
        destination.db.close()
        source.close()


def compare_tables(source, destination, tables):
    summary = []
    for table in tables:
        columns = table_columns(source,table)
        pk = sorted((row["pk"],row["name"]) for row in source.execute(f"PRAGMA table_info(`{table}`)") if row["pk"])
        ordering = ",".join(f"`{name}`" for _,name in pk)
        names = ",".join(f"`{name}`" for name in columns)
        sql = f"SELECT {names} FROM `{table}` ORDER BY {ordering}"
        before = source.execute(sql).fetchall()
        after = destination.many(sql)
        if len(before)!=len(after) or row_digest(before,columns)!=row_digest(after,columns):
            raise ValueError(f"{table} 的记录数或内容校验失败。")
        summary.append({"table":table,"rows":len(before),"verified":True})
    return summary


def main():
    parser = argparse.ArgumentParser(description="迁移 SQLite 到本地 MySQL，并逐表校验内容")
    parser.add_argument("--source",type=Path,default=PROJECT_ROOT/"data/procurement.sqlite")
    parser.add_argument("--verify-only",action="store_true")
    args = parser.parse_args()
    args.source = args.source.resolve()
    if not args.source.is_file():
        parser.error("找不到源 SQLite 数据库。")
    if not args.verify_only:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = PROJECT_ROOT/"data/backups"/f"before-mysql-{stamp}"
        backup.mkdir(parents=True,exist_ok=False)
        with closing(sqlite3.connect(args.source)) as original, closing(sqlite3.connect(backup/"procurement.sqlite")) as saved:
            original.backup(saved)
        if not os.getenv("PROCUREMENT_STORAGE_KEY"):
            shutil.copy2(args.source.parent/"storage.key",backup/"storage.key")
        print(f"迁移前备份已保存至 {backup}")
        args.source = backup/"procurement.sqlite"
    result = migrate(args.source,verify_only=args.verify_only)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()
