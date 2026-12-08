"""Score the original stored answer/evidence. This command never calls a model."""

import argparse
import json
import os
from pathlib import Path

from sqlalchemy import select

from workbench.evaluation.replay import Annotation, historical_metrics
from workbench.settings import Settings
from workbench.storage.database import Database
from workbench.storage.schema import User


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--annotation", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    database = Database(Settings.from_env().database_url)
    with database.transaction() as db:
        user = db.scalar(
            select(User).where(User.email == args.email, User.disabled.is_(False))
        )
        if not user:
            parser.error("account not found")
        result = historical_metrics(
            db,
            user.id,
            args.run_id,
            Annotation.model_validate_json(args.annotation.read_text()),
        )
    args.output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print("Saved historical evaluation; retrieval/model calls: 0")


if __name__ == "__main__":
    main()
