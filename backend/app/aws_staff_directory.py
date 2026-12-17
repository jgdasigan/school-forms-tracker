import os
from logging import getLogger
from time import time
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException

from . import aws_workspace

FRESH_SECONDS = 120
STALE_SECONDS = 900
LEASE_SECONDS = 30
ROW_TTL_SECONDS = 86400
logger = getLogger(__name__)


def _conditional(error: ClientError) -> bool:
    return error.response["Error"]["Code"] == "ConditionalCheckFailedException"


class DirectoryStore:
    def __init__(self):
        self.table = aws_workspace.records_table()
        self.partition = f"STAFF#DIRECTORY#{os.environ['SMART_COGNITO_POOL_ID']}"
        self.pointer = {"pk": self.partition, "sk": "CURRENT"}

    def _manifest(self) -> dict:
        return self.table.get_item(Key=self.pointer, ConsistentRead=True).get("Item", {})

    def _member_key(self, generation: str, subject: str) -> dict:
        return {"pk": f"{self.partition}#{generation}", "sk": subject}

    @staticmethod
    def _available(snapshot: dict, now: int) -> str:
        if snapshot.get("usable_until", 0) > now:
            return snapshot["generation"]
        raise HTTPException(503, "The staff directory is temporarily unavailable. Please try again.", headers={"Retry-After": "2"})

    def generation(self, load_members) -> str:
        now = int(time())
        snapshot = self._manifest()
        if snapshot.get("fresh_until", 0) > now:
            return snapshot["generation"]
        generation = uuid4().hex
        try:
            self.table.update_item(
                Key=self.pointer,
                UpdateExpression="SET refresh_token = :token, refresh_until = :lease",
                ConditionExpression="(attribute_not_exists(refresh_until) OR refresh_until <= :now) "
                                    "AND (attribute_not_exists(fresh_until) OR fresh_until <= :now)",
                ExpressionAttributeValues={":token": generation, ":lease": now + LEASE_SECONDS, ":now": now},
            )
        except ClientError as error:
            if not _conditional(error):
                raise
            return self._available(self._manifest(), now)

        try:
            with self.table.batch_writer() as writer:
                for member in load_members():
                    writer.put_item(Item={
                        **self._member_key(generation, member["profile"]["id"]),
                        **member, "upload_expires_at": now + ROW_TTL_SECONDS,
                    })
            # Only publish a complete snapshot, and never publish one invalidated by an account change.
            self.table.update_item(
                Key=self.pointer,
                UpdateExpression="SET generation = :token, fresh_until = :fresh, usable_until = :usable "
                                 "REMOVE refresh_token, refresh_until",
                ConditionExpression="refresh_token = :token",
                ExpressionAttributeValues={
                    ":token": generation, ":fresh": now + FRESH_SECONDS, ":usable": now + STALE_SECONDS,
                },
            )
        except (ClientError, BotoCoreError) as error:
            logger.warning("Staff directory refresh did not complete: %s", type(error).__name__)
            return self._available(self._manifest(), now)
        return generation

    def list(self, load_members) -> list[dict]:
        generation = self.generation(load_members)
        args = {
            "KeyConditionExpression": "pk = :partition",
            "ExpressionAttributeValues": {":partition": self._member_key(generation, "")["pk"]},
            "ConsistentRead": True,
        }
        members = []
        while True:
            page = self.table.query(**args)
            members.extend(page["Items"])
            if not (cursor := page.get("LastEvaluatedKey")):
                return members
            args["ExclusiveStartKey"] = cursor

    def lookup(self, subject: str, load_members) -> dict | None:
        generation = self.generation(load_members)
        return self.table.get_item(Key=self._member_key(generation, subject), ConsistentRead=True).get("Item")

    def invalidate(self, *, deleted_subject: str | None = None) -> None:
        try:
            previous = self.table.update_item(
                Key=self.pointer, UpdateExpression="REMOVE fresh_until, refresh_token, refresh_until",
                ReturnValues="ALL_OLD",
            ).get("Attributes", {})
            if deleted_subject is not None and (generation := previous.get("generation")):
                self.table.delete_item(Key=self._member_key(generation, deleted_subject))
        except (ClientError, BotoCoreError) as error:
            logger.warning("Staff directory invalidation did not complete: %s", type(error).__name__)

    def mark_signed_in(self, subject: str) -> None:
        try:
            if generation := self._manifest().get("generation"):
                self.table.update_item(
                    Key=self._member_key(generation, subject),
                    UpdateExpression="SET cognito_status = :active",
                    ConditionExpression="cognito_status IN (:temporary, :unconfirmed)",
                    ExpressionAttributeValues={
                        ":active": "CONFIRMED", ":temporary": "FORCE_CHANGE_PASSWORD", ":unconfirmed": "UNCONFIRMED",
                    },
                )
        except (ClientError, BotoCoreError) as error:
            if not isinstance(error, ClientError) or not _conditional(error):
                logger.warning("Staff directory sign-in update did not complete: %s", type(error).__name__)
