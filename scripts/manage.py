import argparse
import getpass
import os
import shutil
import sqlite3
from pathlib import Path

from backend.infrastructure.database import Issue, ROLES, Store


def add_account(args, parser):
    password = getpass.getpass("新账号密码（至少 12 个字符）：")
    if password != getpass.getpass("再次输入："):
        parser.error("两次密码不一致。")
    Store().add_account(args.account,args.org,args.role,args.name,password)
    print(f"已创建 {args.org}/{args.account}（{args.role}）")


def backup(args, parser):
    store = Store()
    target = Path(args.destination).resolve()
    if target.exists():
        parser.error("目标备份目录已经存在。")
    target.mkdir(mode=0o700,parents=True)
    session = sqlite3.connect(target/"procurement.sqlite")
    with session:
        store.backup(session)
    session.close()
    store.db.close()
    if not os.getenv("PROCUREMENT_STORAGE_KEY"):
        directory_key = store.path/"storage.key"
        fd = os.open(target/"storage.key",os.O_WRONLY | os.O_CREAT | os.O_EXCL,0o600)
        with os.fdopen(fd,"wb") as f:
            f.write(directory_key.read_bytes())
    print(f"一致性备份已写入 {target}")


def restore(args, parser):
    source = Path(args.source).resolve()
    target = Path(args.destination).resolve()
    if target.exists() or not (source/"procurement.sqlite").is_file():
        parser.error("备份不存在，或恢复目标不是一个新目录。")
    with sqlite3.connect((source/"procurement.sqlite").as_uri()+"?mode=ro",uri=True) as saved:
        if saved.execute("PRAGMA integrity_check").fetchone()[0]!="ok":
            parser.error("备份数据库未通过完整性检查。")
    if not os.getenv("PROCUREMENT_STORAGE_KEY") and not (source/"storage.key").is_file():
        parser.error("备份缺少密钥文件，请使用备份时的环境密钥。")
    target.mkdir(mode=0o700,parents=True)
    shutil.copyfile(source/"procurement.sqlite",target/"procurement.sqlite")
    if (source/"storage.key").is_file() and not os.getenv("PROCUREMENT_STORAGE_KEY"):
        fd = os.open(target/"storage.key",os.O_WRONLY | os.O_CREAT | os.O_EXCL,0o600)
        with os.fdopen(fd,"wb") as f:
            f.write((source/"storage.key").read_bytes())
    store = Store(target)
    record = store.one("SELECT data FROM runs LIMIT 1") or store.one("SELECT data FROM knowledge LIMIT 1")
    if record:
        store.read(record["data"])
    with store.transaction():
        store.execute("DELETE FROM sessions")
        store.execute("UPDATE runs SET lease=NULL,expires=NULL WHERE state='running'")
    store.db.close()
    print(f"备份已恢复至 {target}。")


def main():
    parser = argparse.ArgumentParser(description="智能采购工作台运维",
                                     epilog="初始化独立离线演示请运行 python manage.py init-demo")
    commands = parser.add_subparsers(dest="command",required=True)
    account = commands.add_parser("add-account",help="交互创建组织账号")
    account.add_argument("account")
    account.add_argument("org")
    account.add_argument("role",choices=ROLES)
    account.add_argument("name")
    command = commands.add_parser("backup",help="写入一个新目录")
    command.add_argument("destination")
    recovery = commands.add_parser("restore",help="将备份恢复到一个新目录")
    recovery.add_argument("source")
    recovery.add_argument("destination")
    args=parser.parse_args()
    try:
        {"add-account":add_account,"backup":backup,"restore":restore}[args.command](args,parser)
    except Issue as issue:
        parser.error(issue.message)


if __name__=="__main__":
    main()
