"""Administrative CLI; passwords never appear in process arguments."""

import argparse
import getpass
import hashlib
import json
import os
import sqlite3
from pathlib import Path

from sqlalchemy import select

from .security import password_hash
from .settings import Settings
from .storage.database import Database
from .storage.schema import LegacyConversation, User


def import_conversations(database, source, email):
    source = Path(source).resolve()
    # Read-only SQLite URI: never create a missing source or migrate in-place.
    with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as old:
        old.row_factory = sqlite3.Row
        old.execute("BEGIN")
        conversations = [
            dict(r)
            for r in old.execute("SELECT * FROM conversations ORDER BY created_at")
        ]
        turns = [
            dict(r)
            for r in old.execute(
                "SELECT * FROM turns ORDER BY conversation_id, position"
            )
        ]
    with database.transaction() as db:
        user = db.scalar(select(User).where(User.email == email.lower()))
        if not user:
            raise ValueError("请先创建目标账号")
        imported = 0
        for conversation in conversations:
            payload = {
                **conversation,
                "turns": [
                    t for t in turns if t["conversation_id"] == conversation["id"]
                ],
            }
            key = hashlib.sha256(
                f"{user.id}:{source}:{conversation['id']}".encode()
            ).hexdigest()
            existing = db.scalar(
                select(LegacyConversation).where(LegacyConversation.source_key == key)
            )
            if existing:
                if existing.payload != payload:
                    raise ValueError(
                        "旧会话在上次导入后发生变化，停止覆盖；请保留为另一份明确标记的归档"
                    )
            else:
                db.add(
                    LegacyConversation(
                        user_id=user.id,
                        source_key=key,
                        original_id=conversation["id"],
                        payload=payload,
                    )
                )
                imported += 1
        db.flush()
        for conversation in conversations:
            key = hashlib.sha256(
                f"{user.id}:{source}:{conversation['id']}".encode()
            ).hexdigest()
            archive = db.scalar(
                select(LegacyConversation).where(LegacyConversation.source_key == key)
            )
            assert len(archive.payload["turns"]) == len([
                t for t in turns if t["conversation_id"] == conversation["id"]
            ])
        return {
            "conversations": len(conversations),
            "turns": len(turns),
            "newly_imported": imported,
            "references": "historical_unavailable",
        }


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-user")
    create.add_argument("--email", required=True)
    migration = commands.add_parser("import-conversations")
    migration.add_argument("--email", required=True)
    migration.add_argument("--source", required=True)
    admin = commands.add_parser("grant-system-admin")
    admin.add_argument("--email", required=True)
    host = commands.add_parser("allow-model-host")
    host.add_argument("--host", required=True)
    rechunk = commands.add_parser("rechunk")
    rechunk.add_argument("--kb-id", required=True)
    args = parser.parse_args()
    if args.command == "allow-model-host":
        from .configuration.service import ConfigService
        ConfigService().allow_host(args.host)
        print("模型主机已加入配置允许清单；未发起连接")
        return
    database = Database(Settings.from_env().database_url)
    if args.command == "create-user":
        password = os.environ.get("WORKBENCH_BOOTSTRAP_PASSWORD") or getpass.getpass(
            "新账号密码（至少 12 位）: "
        )
        if len(password) < 12 or len(password) > 1024:
            parser.error("密码长度必须在 12–1024 位之间")
        with database.transaction() as db:
            if db.scalar(select(User).where(User.email == args.email.lower())):
                parser.error("账号已存在，未修改密码")
            db.add(
                User(email=args.email.lower(), password_hash=password_hash(password))
            )
        print("账号已创建")
    elif args.command == "grant-system-admin":
        from .configuration.service import ConfigService
        with database.transaction() as db:
            user = db.scalar(select(User).where(User.email == args.email.lower(), User.disabled.is_(False)))
            if user is None:
                parser.error("请先创建有效账号")
            ConfigService().grant_admin(user.id)
        print("已授予系统配置管理权限；知识库角色未改变")
    elif args.command == "rechunk":
        from .ingestion.content import rechunk_knowledge_base

        print(
            json.dumps(
                rechunk_knowledge_base(database, Settings.from_env(), args.kb_id)
            )
        )
    else:
        print(
            json.dumps(
                import_conversations(database, args.source, args.email),
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    main()
