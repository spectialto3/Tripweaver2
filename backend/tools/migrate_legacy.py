"""Copy legacy SQLite tables to a fresh migrated PostgreSQL database, preserving IDs.

Use a backup copy of SQLite and stop writes while running this command.
Existing IDs must have identical data; conflicting rows abort the transaction.
"""
import argparse
from pathlib import Path
from datetime import datetime, timezone
from sqlalchemy import create_engine, select
from sqlmodel import SQLModel
from app.db import models


def migrate(source_url, target_url):
    if not source_url.startswith("sqlite:") or not target_url.startswith("postgresql"):
        raise ValueError("Expected SQLite source and PostgreSQL target")
    source, target = create_engine(source_url), create_engine(target_url)
    counts = {}
    with source.connect() as old, target.begin() as new:
        for table in SQLModel.metadata.sorted_tables:
            count = 0
            for row in old.execute(select(table)).mappings():
                values = dict(row)
                key = [table.c[c.name] == values[c.name] for c in table.primary_key]
                previous = new.execute(select(table).where(*key)).mappings().first()
                if previous is not None:
                    # Do not overwrite accounts or newer community content.
                    def normalize(data):
                        return {k: v.replace(tzinfo=timezone.utc) if isinstance(v, datetime) and v.tzinfo is None else v for k, v in data.items()}
                    if normalize(dict(previous)) != normalize(values):
                        raise ValueError(f"Conflicting existing row in {table.name}")
                    continue
                new.execute(table.insert().values(**values))
                count += 1
            counts[table.name] = count
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    print(migrate(args.source, args.target))
