from collections.abc import Iterator

from botocore.exceptions import ClientError
from fastapi import HTTPException

REQUESTS = "SF10#REQUESTS"
REFERENCES = "SF10#REFERENCES"
QUEUE = "SF10#QUEUE"
AUDIT = "SF10#AUDIT"
MAX_ID = 2**53 - 1


class ReleaseConflict(Exception):
    pass


def request_key(request_id: int) -> dict:
    return {"pk": REQUESTS, "sk": f"REQUEST#{request_id:016d}"}


def reference_key(ticket: str) -> dict:
    return {"pk": REFERENCES, "sk": ticket}


def timeline_partition(request_id: int) -> str:
    return f"SF10#TIMELINE#{request_id:016d}"


def timeline_key(request_id: int, event_id: int) -> dict:
    return {"pk": timeline_partition(request_id), "sk": f"{event_id:016d}"}


def audit_key(entry: dict) -> dict:
    return {"pk": AUDIT, "sk": f"{entry['released_at']}#{int(entry['id']):016d}"}


def queue_item(entry: dict) -> dict:
    # Keep request ordering independent of IDs, including for imported records.
    fields = (
        "id", "ticket", "lrn", "full_name", "requester_name", "last_school_year", "purpose",
        "receiving_school", "level_requested", "source", "status", "created_at", "released_at",
        "last_updated_at", "releasing_staff", "recipient",
    )
    return {
        "pk": QUEUE, "sk": f"{entry['created_at']}#{int(entry['id']):016d}",
        **{field: entry.get(field) for field in fields},
    }


def audit_item(entry: dict) -> dict:
    data = {
        field: entry.get(field) for field in
        ("id", "ticket", "released_at", "releasing_staff", "recipient", "recipient_contact")
    }
    return audit_key(entry) | data | {"pdf_available": bool(entry.get("document_key"))}


class ReleaseStore:
    def __init__(self, table):
        self.table = table

    def get(self, key: dict) -> dict | None:
        return self.table.get_item(Key=key, ConsistentRead=True).get("Item")

    def request(self, request_id: int) -> dict:
        entry = self.get(request_key(request_id))
        if entry is None:
            raise HTTPException(404, "Request not found.")
        return entry

    def with_reference(self, ticket: str) -> dict | None:
        reference = self.get(reference_key(ticket.upper()))
        return self.get(request_key(int(reference["id"]))) if reference else None

    def query(
        self, partition: str, prefix: str = "", *, ascending: bool = True,
        max_items: int | None = None, status: str | None = None, include_released: bool = True,
        start_key: str | None = None, end_key: str | None = None,
    ) -> Iterator[dict]:
        params = {
            "KeyConditionExpression": "pk = :partition",
            "ExpressionAttributeValues": {":partition": partition},
            "ConsistentRead": True,
            "ScanIndexForward": ascending,
        }
        if prefix:
            params["KeyConditionExpression"] += " AND begins_with(sk, :prefix)"
            params["ExpressionAttributeValues"][":prefix"] = prefix
        elif start_key is not None and end_key is not None:
            params["KeyConditionExpression"] += " AND sk BETWEEN :start AND :end"
            params["ExpressionAttributeValues"].update({":start": start_key, ":end": end_key})
        elif start_key is not None:
            params["KeyConditionExpression"] += " AND sk >= :start"
            params["ExpressionAttributeValues"][":start"] = start_key
        elif end_key is not None:
            params["KeyConditionExpression"] += " AND sk < :end"
            params["ExpressionAttributeValues"][":end"] = end_key
        if status is not None:
            params["FilterExpression"] = "#status = :status"
        elif not include_released:
            params["FilterExpression"] = "#status <> :status"
            status = "Released"
        if status is not None:
            params["ExpressionAttributeNames"] = {"#status": "status"}
            params["ExpressionAttributeValues"][":status"] = status
        while True:
            if max_items is not None:
                if max_items <= 0:
                    return
                params["Limit"] = max_items
            page = self.table.query(**params)
            yield from page["Items"]
            if max_items is not None:
                max_items -= len(page["Items"])
            if not (cursor := page.get("LastEvaluatedKey")):
                return
            params["ExclusiveStartKey"] = cursor

    def next_request_id(self) -> int:
        result = self.table.update_item(
            Key={"pk": REQUESTS, "sk": "COUNTER"},
            UpdateExpression="ADD last_id :step",
            ExpressionAttributeValues={":step": 1},
            ReturnValues="UPDATED_NEW",
        )
        request_id = int(result["Attributes"]["last_id"])
        if request_id > MAX_ID:
            raise HTTPException(503, "No request numbers are available.")
        return request_id

    def put(self, item: dict, **conditions) -> dict:
        return {"Put": {"TableName": self.table.name, "Item": item, **conditions}}

    def delete(self, key: dict) -> dict:
        return {"Delete": {"TableName": self.table.name, "Key": key}}

    def transaction(self, *actions: dict) -> None:
        try:
            self.table.meta.client.transact_write_items(TransactItems=list(actions))
        except ClientError as error:
            reasons = {reason.get("Code") for reason in error.response.get("CancellationReasons", [])} - {None, "None"}
            if (
                error.response["Error"]["Code"] == "TransactionCanceledException"
                and reasons and reasons <= {"ConditionalCheckFailed", "TransactionConflict"}
            ):
                raise ReleaseConflict from error
            raise

    def intake(self, entry: dict, event: dict) -> None:
        fresh = {"ConditionExpression": "attribute_not_exists(pk)"}
        self.transaction(
            self.put(entry, **fresh),
            self.put(reference_key(entry["ticket"]) | {"id": entry["id"]}, **fresh),
            self.put(event, **fresh),
            self.put(queue_item(entry), **fresh),
        )

    def commit(self, entry: dict, changes: dict, *actions: dict) -> dict:
        revision = entry.get("revision")
        updated = entry | changes | {"revision": int(revision or 0) + 1}
        condition = {"ConditionExpression": "attribute_not_exists(revision) AND attribute_exists(pk)"}
        if revision is not None:
            condition = {"ConditionExpression": "revision = :revision", "ExpressionAttributeValues": {":revision": revision}}
        if {"status", "last_updated_at"} & changes.keys():
            actions = (self.put(queue_item(updated)), *actions)
        self.transaction(self.put(updated, **condition), *actions)
        return updated

    def audit_entry(self, entry: dict) -> dict:
        return self.put(audit_item(entry))
