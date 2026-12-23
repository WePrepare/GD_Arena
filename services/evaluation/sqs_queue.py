"""The evaluation queue on Amazon SQS (QUEUE_BACKEND=sqs).

Same shape as `queue.py` over Redis Streams. SQS's visibility timeout takes the
place of claiming stalled messages: a job whose worker died becomes visible
again by itself. `message_id` here is the receipt handle.
"""

import asyncio
import json
import logging

from services.common.config import settings
from services.common.contracts import EvaluationJob

logger = logging.getLogger(__name__)

RETRY_DELAY_SECONDS = 30

_client = None


def client():
    global _client
    if _client is None:
        import boto3

        _client = boto3.client("sqs", region_name=settings.aws_region)
    return _client


def set_client(value) -> None:
    global _client
    _client = value


async def _call(method: str, **kwargs):
    return await asyncio.to_thread(getattr(client(), method), **kwargs)


async def send(job: EvaluationJob) -> str:
    response = await _call(
        "send_message", QueueUrl=settings.sqs_queue_url, MessageBody=job.model_dump_json()
    )
    return response["MessageId"]


async def receive(count: int, wait_ms: int) -> list[tuple[str, EvaluationJob, int]]:
    response = await _call(
        "receive_message",
        QueueUrl=settings.sqs_queue_url,
        MaxNumberOfMessages=max(1, min(count, 10)),
        WaitTimeSeconds=min(20, wait_ms // 1000),
        MessageSystemAttributeNames=["ApproximateReceiveCount"],
    )
    jobs = []
    for message in response.get("Messages", []):
        receipt = message["ReceiptHandle"]
        try:
            job = EvaluationJob.model_validate_json(message["Body"])
        except Exception as exc:
            logger.error("undecodable queue message", extra={"error": str(exc)})
            await _dead_letter(message["Body"], str(exc))
            await delete(receipt)
            continue
        # The count includes this delivery; the Redis queue counts earlier failures.
        received = int(message.get("Attributes", {}).get("ApproximateReceiveCount", 1))
        jobs.append((receipt, job, received - 1))
    return jobs


async def delete(receipt: str) -> None:
    await _call("delete_message", QueueUrl=settings.sqs_queue_url, ReceiptHandle=receipt)


async def release(receipt: str) -> None:
    await _call(
        "change_message_visibility",
        QueueUrl=settings.sqs_queue_url,
        ReceiptHandle=receipt,
        VisibilityTimeout=RETRY_DELAY_SECONDS,
    )


async def _dead_letter(body: str, error: str) -> None:
    if not settings.sqs_dead_letter_url:
        return
    await _call(
        "send_message",
        QueueUrl=settings.sqs_dead_letter_url,
        MessageBody=json.dumps({"job": body, "error": error[:2000]}),
    )


async def dead_letter(receipt: str, job: EvaluationJob, error: str) -> None:
    await _dead_letter(job.model_dump_json(), error)
    await delete(receipt)


async def _count(url: str, attribute: str) -> int:
    if not url:
        return 0
    response = await _call("get_queue_attributes", QueueUrl=url, AttributeNames=[attribute])
    return int(response["Attributes"].get(attribute, 0))


async def depth() -> dict[str, int]:
    return {
        "length": await _count(settings.sqs_queue_url, "ApproximateNumberOfMessages"),
        "pending": await _count(
            settings.sqs_queue_url, "ApproximateNumberOfMessagesNotVisible"
        ),
        "dead_letter": await _count(settings.sqs_dead_letter_url, "ApproximateNumberOfMessages"),
    }
