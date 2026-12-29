"""Kafka topic names. One place, so `api`, `worker` and the topic setup agree."""

SOURCE_CREATED = "source.created"
SOURCE_CREATED_DLQ = "source.created.dlq"  # events that still fail after every retry
CONVERSATION_SUMMARIZE = "conversation.summarize"
CONVERSATION_SUMMARIZE_DLQ = "conversation.summarize.dlq"
SOURCE_STATUS = "source.status"  # PROCESSING, READY, FAILED. The UI polls Postgres, not this.
