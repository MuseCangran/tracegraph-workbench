"""Bounded payloads. Bounds apply to transport batches, not the complete graph."""
import json
import os


def batches(rows, max_rows=None, max_bytes=None):
    max_rows = max_rows or int(os.getenv("WORKBENCH_WRITE_BATCH_ROWS", "256"))
    max_bytes = max_bytes or int(os.getenv("WORKBENCH_WRITE_BATCH_BYTES", "2097152"))
    if not 1 <= max_rows <= 10000 or not 1024 <= max_bytes <= 64*1024*1024:
        raise ValueError("invalid_write_batch_limits")
    batch, size = [], 0
    for row in rows:
        length = len(json.dumps(row, ensure_ascii=False, allow_nan=False).encode())
        if length > max_bytes:
            raise ValueError("single_write_row_exceeds_budget")
        if batch and (len(batch) >= max_rows or size+length > max_bytes):
            yield batch
            batch, size = [], 0
        batch.append(row)
        size += length
    if batch:
        yield batch


def graph_batches(store, query, *, rows, **scope):
    for batch in batches(rows):
        store.query(query, rows=batch, **scope)


def arrow_batches(rows, schema):
    import pyarrow as pa
    for batch in batches(rows):
        yield pa.RecordBatch.from_pylist(batch, schema=schema)
