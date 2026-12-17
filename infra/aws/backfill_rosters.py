import argparse
import sys
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from app.aws_academic_storage import SECTION_PREFIX, SECTIONS, AcademicStore


def main() -> int:
    parser = argparse.ArgumentParser(description="Review or populate DynamoDB roster summaries.")
    parser.add_argument("--table", required=True, help="Name of the existing SMART records table.")
    parser.add_argument("--region", required=True)
    parser.add_argument("--section", type=int, help="Limit review or writes to one section ID.")
    parser.add_argument("--apply", action="store_true", help="Write missing summaries; omit for a read-only count.")
    args = parser.parse_args()

    section_id = args.section
    try:
        config = Config(retries={"mode": "adaptive", "total_max_attempts": 10})
        table = boto3.resource("dynamodb", region_name=args.region, config=config).Table(args.table)
        store = AcademicStore(table)
        if section_id is None:
            section_ids = [row["id"] for _, row in store.query(SECTIONS, SECTION_PREFIX)]
        else:
            if store.section(section_id) is None:
                parser.error(f"Section {section_id} does not exist in this table.")
            section_ids = [section_id]
        count = 0
        for section_id in section_ids:
            count += store.backfill_roster(section_id, apply=args.apply)
    except (ClientError, BotoCoreError, HTTPException, KeyError) as error:
        if isinstance(error, ClientError):
            reason = error.response["Error"]["Code"]
        elif isinstance(error, HTTPException):
            reason = error.detail
        elif isinstance(error, KeyError):
            reason = "a roster row is missing its source data"
        else:
            reason = type(error).__name__
        target = f"section {section_id}" if section_id is not None else f"table {args.table}"
        print(f"Backfill stopped at {target}: {reason}", file=sys.stderr)
        print("It is safe to rerun.", file=sys.stderr)
        return 1
    print(f"{'Updated' if args.apply else 'Found'} {count} legacy roster rows across {len(section_ids)} sections.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
