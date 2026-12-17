from botocore.exceptions import ClientError
from fastapi import Request
from fastapi.responses import JSONResponse

CAPACITY_ERRORS = {
    "ProvisionedThroughputExceededException", "RequestLimitExceeded", "ThrottlingException",
    "SlowDown", "TooManyRequestsException",
}
CAPACITY_CANCELLATIONS = {"ProvisionedThroughputExceeded", "ThrottlingError"}


def cancellation_reasons(error: ClientError) -> set[str]:
    if error.response["Error"]["Code"] != "TransactionCanceledException":
        return set()
    return {reason["Code"] for reason in error.response.get("CancellationReasons", ())
            if reason.get("Code") not in (None, "None")}


async def aws_client_error(_request: Request, error: ClientError) -> JSONResponse:
    reasons = cancellation_reasons(error)
    if error.response["Error"]["Code"] in CAPACITY_ERRORS or (reasons and reasons <= CAPACITY_CANCELLATIONS):
        return JSONResponse(
            status_code=503, content={"detail": "SMART is temporarily busy. Wait a moment and try again."},
            headers={"Retry-After": "2"},
        )
    raise error
