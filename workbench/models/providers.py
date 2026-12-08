"""Explicit OpenAI-compatible HTTP providers; no automatic endpoint fallback."""

import math
import os
import time
from contextlib import nullcontext
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from workbench.domain.contracts import fingerprint
from workbench.storage.schema import ModelCall, uid
from workbench.models.workload import request_measurement, usage_numbers, visible_output


class ModelError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class ProviderConfig:
    kind: str
    base_url: str = ""
    model: str = ""
    api_key: str = field(default="", repr=False)
    dimensions: int = 0
    timeout: float = 40
    batch_size: int = 16
    max_input_bytes: int = 24000
    max_output_tokens: int = 1200
    connect_retries: int = 1
    provider: str = "openai"
    json_mode: str = "json_object"
    token_parameter: str = "max_tokens"
    temperature: float | None = 0
    send_dimensions: bool = False
    enable_thinking: bool | None = None
    rate_limit_retries: int = 0
    model_revision: str = ""
    precision: str = ""
    quantization: str = ""
    batch_tokens: int = 0
    tokenizer_path: str = ""

    def __post_init__(self):
        provider = self.provider.strip().lower()
        base = self.base_url.strip().rstrip("/")
        # Only explicitly selected local runtimes receive endpoint defaults.
        if not base:
            base = {
                "ollama": "http://127.0.0.1:11434/v1",
                "vllm": "http://127.0.0.1:8000/v1",
            }.get(provider, "")
        if provider in {"ollama", "vllm"}:
            try:
                if not urlsplit(base).path:
                    base += "/v1"
            except ValueError:
                pass  # Report through validate(), like other endpoint errors.
        object.__setattr__(self, "provider", provider)
        object.__setattr__(self, "base_url", base)
        object.__setattr__(self, "model", self.model.strip())

    @classmethod
    def from_env(cls, kind, environ=None):
        environ = os.environ if environ is None else environ
        prefix = "WORKBENCH_" + kind.upper() + "_"
        # Existing deployments keep their shared chat/extraction model until
        # an explicit extraction configuration is supplied.
        if kind == "extraction" and not any(
            key.startswith(prefix) and value.strip()
            for key, value in environ.items()
        ):
            return cls.from_env("chat", environ)

        def number(name, default, cast):
            try:
                return cast(environ.get(prefix + name, default))
            except (ValueError, OverflowError):
                raise ModelError("invalid_provider_" + name.lower()) from None

        send_dimensions = environ.get(prefix + "SEND_DIMENSIONS", "false").strip().lower()
        if send_dimensions not in {"true", "false"}:
            raise ModelError("invalid_provider_send_dimensions")
        temperature = environ.get(prefix + "TEMPERATURE", "0").strip().lower()
        thinking = environ.get(prefix + "ENABLE_THINKING", "omit").strip().lower()
        if thinking not in {"true", "false", "omit"}:
            raise ModelError("invalid_provider_enable_thinking")
        return cls(
            kind=kind,
            provider=environ.get(prefix + "PROVIDER", "openai"),
            base_url=environ.get(prefix + "BASE_URL", "").rstrip("/"),
            model=environ.get(prefix + "MODEL", ""),
            api_key=environ.get(prefix + "API_KEY", ""),
            dimensions=number("DIMENSIONS", "0", int),
            timeout=number("TIMEOUT", "40", float),
            batch_size=number("BATCH_SIZE", "16", int),
            max_input_bytes=number("MAX_INPUT_BYTES", "24000", int),
            max_output_tokens=number("MAX_OUTPUT_TOKENS", "1200", int),
            connect_retries=number("CONNECT_RETRIES", "1", int),
            json_mode=environ.get(prefix + "JSON_MODE", "json_object").strip().lower(),
            token_parameter=environ.get(prefix + "TOKEN_PARAMETER", "max_tokens").strip(),
            temperature=None
            if temperature == "omit"
            else number("TEMPERATURE", "0", float),
            send_dimensions=send_dimensions == "true",
            enable_thinking=None if thinking == "omit" else thinking == "true",
            rate_limit_retries=number("RATE_LIMIT_RETRIES", "0", int),
            model_revision=environ.get(prefix + "MODEL_REVISION", "").strip(),
            precision=environ.get(prefix + "PRECISION", "").strip(),
            quantization=environ.get(prefix + "QUANTIZATION", "").strip(),
            batch_tokens=number("BATCH_TOKENS", "0", int),
            tokenizer_path=environ.get(prefix + "TOKENIZER_PATH", "").strip(),
        )

    def public(self):
        result = {
            "kind": self.kind,
            "endpoint": self.base_url,
            "model": self.model,
            "dimensions": self.dimensions,
            "timeout": self.timeout,
            "batch_size": self.batch_size,
            "max_input_bytes": self.max_input_bytes,
            "max_output_tokens": self.max_output_tokens,
            "connect_retries": self.connect_retries,
        }
        # Preserve fingerprints of existing default configurations/indexes.
        for name, default in {
            "provider": "openai",
            "json_mode": "json_object",
            "token_parameter": "max_tokens",
            "temperature": 0,
            "send_dimensions": False,
            "enable_thinking": None,
            "rate_limit_retries": 0,
            "model_revision": "", "precision": "", "quantization": "",
            "batch_tokens": 0, "tokenizer_path": "",
        }.items():
            if getattr(self, name) != default:
                result[name] = getattr(self, name)
        return result

    def semantic(self):
        result = {k: v for k, v in self.public().items() if k not in {
            "timeout", "batch_size", "connect_retries", "rate_limit_retries",
            "max_input_bytes", "batch_tokens", "tokenizer_path"}}
        if self.tokenizer_path:
            from workbench.ingestion.chunking import load_tokenizer
            result["tokenizer_hash"] = load_tokenizer(self.tokenizer_path)[1]
        return result

    @property
    def key(self):
        return fingerprint(self.public())

    def validate(self):
        if self.provider not in {"openai", "ollama", "vllm"}:
            raise ModelError("unsupported_provider")
        if not self.model or not self.base_url:
            raise ModelError(self.kind + "_not_configured")
        try:
            u = urlsplit(self.base_url)
            u.port
        except ValueError:
            raise ModelError("invalid_endpoint") from None
        if (
            u.scheme not in {"http", "https"}
            or not u.hostname
            or u.username
            or u.password
            or u.query
            or u.fragment
            or any(c.isspace() for c in self.base_url)
            or u.path.endswith(("/chat/completions", "/embeddings", "/rerank"))
            or (self.provider == "ollama" and u.path.endswith("/api"))
        ):
            raise ModelError("invalid_endpoint")
        if (
            not 1 <= self.batch_size <= 64
            or not 1 <= self.timeout <= 600
            or self.connect_retries not in {0, 1}
            or not 0 <= self.rate_limit_retries <= 5
            or self.max_input_bytes <= 0
            or self.max_output_tokens <= 0
            or self.batch_tokens < 0
            or (self.batch_tokens and not self.tokenizer_path)
        ):
            raise ModelError("invalid_provider_limits")
        if self.json_mode not in {"json_object", "prompt"}:
            raise ModelError("invalid_provider_json_mode")
        if self.token_parameter not in {"max_tokens", "max_completion_tokens"}:
            raise ModelError("invalid_provider_token_parameter")
        if self.temperature is not None and not 0 <= self.temperature <= 2:
            raise ModelError("invalid_provider_temperature")
        if self.provider == "ollama" and self.kind == "rerank":
            raise ModelError("ollama_rerank_unsupported")
        if self.kind == "embedding" and not 1 <= self.dimensions <= 16384:
            raise ModelError("embedding_dimensions_required")

    def validate_ready(self):
        """Check local readiness without probing; incomplete presets remain saveable.

        SiliconFlow requires bearer authentication. Do not impose that policy on
        keyless local OpenAI-compatible servers.
        """
        self.validate()
        if urlsplit(self.base_url).hostname in {'api.siliconflow.cn', 'api.siliconflow.com'} and not self.api_key.strip():
            raise ModelError(self.kind + '_missing_credentials')


@dataclass(frozen=True)
class ChatDelta:
    text: str = ''
    usage: dict | None = None
    finish_reason: str | None = None


class Provider:
    def __init__(
        self, config, database=None, run_id=None, revision_id=None, guard=None,
        ingestion_job_id=None, ingestion_token=None, request_policy=None, run_token=None
    ):
        self.config = config
        self.run_token = run_token
        self.request_policy = request_policy
        self.no_http_events = []
        self.database, self.run_id, self.revision_id, self.guard = (
            database,
            run_id,
            revision_id,
            guard,
        )
        self.ingestion_job_id, self.ingestion_token = ingestion_job_id, ingestion_token
        if sum(value is not None for value in (run_id,revision_id,ingestion_job_id)) > 1:
            raise ModelError('model_call_multiple_owners')
        self.calls = []
        self._build_cache = None
        self._cache_checked = False
        self._http_client = None
        self._last_call_id = None

    def _owned_call(self, db, call_id, *, pending=False):
        """Serialize query receipts with takeover and with the terminal usage snapshot."""
        if self.run_id:
            from sqlalchemy import select
            from workbench.storage.schema import QueryRun

            run = db.scalar(select(QueryRun).where(QueryRun.id == self.run_id).with_for_update())
            if not run or run.status != 'running' or (
                    self.run_token is not None and run.lease_token != self.run_token):
                raise ModelError('lease_lost')
        call = db.get(ModelCall, call_id)
        if self.run_id and pending and call and call.status != 'started':
            raise ModelError('lease_lost')
        return call

    def record_validation(self, metadata):
        """Attach content-free business validation separately from HTTP receipt.

        Cached computations without a receipt in this job stay unannotated here;
        the current build stage still records failure/success.
        """
        if not self._last_call_id:
            return
        if self.database:
            with self.database.transaction() as db:
                row = self._owned_call(db, self._last_call_id)
                if row:
                    row.details = {**row.details, 'validation': metadata}
        for call in self.calls:
            if call['id'] == self._last_call_id:
                call['validation'] = metadata

    def close(self):
        if self._http_client is not None:
            self._http_client.close()
            self._http_client = None

    def build_cache(self):
        if not self._cache_checked:
            self._cache_checked = True
            if self.database and self.revision_id:
                from workbench.storage.schema import IndexRevision
                with self.database.transaction() as db:
                    revision = db.get(IndexRevision, self.revision_id)
                    enabled = revision.manifest.get("config", {}).get("build", {}).get("cache", False)
                if enabled:
                    from workbench.ingestion.artifact_cache import ArtifactCache
                    self._build_cache = ArtifactCache(self.database, self.revision_id, self.config)
        return self._build_cache

    def _post(self, route, body, purpose):
        self._last_call_id = None
        self.config.validate_ready()
        payload = {"model": self.config.model, **body}
        manifest=None
        if route == '/chat/completions':
            from workbench.models.request_budget import measure_request
            manifest={**measure_request(payload,self.request_limits(purpose)),'purpose':purpose}
            if not manifest['allowed']:raise ModelError('chat_input_limit')
        cache = self.build_cache()
        cache_input = {"route": route, "payload": payload}
        if self.database and self.revision_id:
            # Unknown transport outcomes block a second spend even with the
            # optional cross-build computation cache disabled.
            from sqlalchemy import select
            from workbench.storage.schema import IndexRevision
            with self.database.transaction() as db:
                current = db.get(IndexRevision, self.revision_id)
                unknown = db.scalar(select(ModelCall.id).join(
                    IndexRevision, ModelCall.revision_id == IndexRevision.id).where(
                    IndexRevision.job_id == current.job_id,
                    ModelCall.purpose == purpose,
                    ModelCall.request_hash == fingerprint(payload),
                    ModelCall.config_fingerprint == self.effective_key(purpose),
                    ModelCall.status.in_(['started', 'response_unknown'])))
                if unknown:
                    raise ModelError('prior_request_outcome_unknown')
                # A durable receipt is recovery state, not cross-build caching.
                # Reuse only the identical request/config in this logical job.
                if not cache:
                    saved = db.scalar(select(ModelCall).join(
                        IndexRevision, ModelCall.revision_id == IndexRevision.id).where(
                        IndexRevision.job_id == current.job_id,
                        IndexRevision.id != current.id,
                        ModelCall.purpose == purpose,
                        ModelCall.request_hash == fingerprint(payload),
                        ModelCall.config_fingerprint == self.effective_key(purpose),
                        ModelCall.status == 'received'
                    ).order_by(ModelCall.created_at.desc()))
                    if saved is not None and saved.details.get('replay_response') is not None:
                        replay = saved.details['replay_response']
                        if saved.details.get('replay_hash') != fingerprint(replay):
                            raise ModelError('build_replay_hash_mismatch')
                        if self.guard:
                            self.guard()
                        self._last_call_id = saved.id
                        return replay
        if cache:
            if self.guard:
                self.guard()
            saved = cache.get("http_response", cache_input) if route != "/embeddings" else None
            if saved is not None:
                return saved
            from sqlalchemy import select
            from workbench.storage.schema import IndexRevision
            with self.database.transaction() as db:
                previous = db.scalars(select(ModelCall).join(
                    IndexRevision, ModelCall.revision_id == IndexRevision.id).where(
                    IndexRevision.job_id == cache.job_id,
                    ModelCall.purpose == purpose,
                    ModelCall.request_hash == fingerprint(payload),
                    ModelCall.config_fingerprint == self.effective_key(purpose)
                ).order_by(ModelCall.created_at.desc())).all()
                for saved in previous:
                    if saved.status in {"started", "response_unknown"}:
                        raise ModelError("prior_request_outcome_unknown")
                    replay = saved.details.get("replay_response")
                    if saved.status == "received" and replay is not None:
                        if saved.details.get("replay_hash") != fingerprint(replay):
                            raise ModelError("build_replay_hash_mismatch")
                        cache.counts["request_replays"] += 1
                        self._last_call_id = saved.id
                        return replay
        if self.database and self.run_id:
            from sqlalchemy import select
            with self.database.transaction() as db:
                previous = db.scalars(select(ModelCall).where(
                    ModelCall.run_id == self.run_id, ModelCall.purpose == purpose,
                    ModelCall.request_hash == fingerprint(payload),
                    ModelCall.config_fingerprint == self.effective_key(purpose)
                ).order_by(ModelCall.created_at.desc())).all()
                for saved in previous:
                    if saved.status == "received" and saved.details.get("replay_response"):
                        if self.guard:
                            try:
                                self.guard()
                            except ModelError as exc:
                                if exc.code != "model_call_budget_exceeded":
                                    raise
                        return saved.details["replay_response"]
                    if saved.status in {"started", "response_unknown"}:
                        raise ModelError("prior_request_outcome_unknown")
        remaining = self.guard() if self.guard else None
        call_id = uid()
        details = {
            "provider": self.config.public(),
            "request_manifest": manifest,
            "operation_id": purpose+':'+fingerprint(payload),
            "usage": None,
            "attempts": 0,
            "input_workload": request_measurement(payload, self.config.tokenizer_path),
            "input_items": len(body['input']) if route == '/embeddings' else None,
            "output_workload": None,
            "provider_queue_ms": None,
            "provider_service_ms": None,
        }
        # Query replay remains compatible. Build telemetry contains no source body;
        # the existing private replay artifact is retained only for recovery.
        if not self.revision_id and not self.ingestion_job_id:
            details["request"] = payload
        attempt_start = None
        attempt_closed = True
        retry_reason = None
        retry_wait_ms = 0.0
        def reserve():
            nonlocal call_id, attempt_start, attempt_closed
            call_id = uid()
            for key in ("http_status", "response", "replay_response", "replay_hash", "error_code", "http_elapsed_ms", "elapsed_ms"):
                details.pop(key, None)
            details.update(usage=None, output_workload=None, retry_reason=retry_reason,
                           client_retry_wait_ms=retry_wait_ms)
            if self.database:
                from workbench.agent.budget import reserve_attempt
                with self.database.transaction() as db:
                    reserve_attempt(db, self.run_id, self.revision_id, ModelCall(
                        id=call_id, run_id=self.run_id, revision_id=self.revision_id, ingestion_job_id=self.ingestion_job_id,
                        purpose=purpose, config_fingerprint=self.effective_key(purpose),
                        request_hash=fingerprint(payload), status="started",
                        details={**details, "attempts": 1}), build_token=cache.token if cache else None, ingestion_token=self.ingestion_token, run_token=self.run_token)
            attempt_start = time.monotonic()
            attempt_closed = False
            self._last_call_id = call_id

        def finish_attempt(attempt_status):
            nonlocal attempt_closed
            if attempt_closed:
                return
            if "http_elapsed_ms" not in details:
                details["http_elapsed_ms"] = round((time.monotonic() - attempt_start) * 1000, 3)
            details["elapsed_ms"] = details["http_elapsed_ms"]
            if self.database:
                with self.database.transaction() as db:
                    # A lost lease is final for this attempt, including a second
                    # finish_attempt() from the outer finally block.
                    try:
                        call = self._owned_call(db, call_id, pending=True)
                    except ModelError:
                        attempt_closed = True
                        raise
                    if call:
                        saved_details = {**details, "attempts": 1, "attempt_number": details["attempts"]}
                        if self.revision_id:
                            from sqlalchemy import select
                            from workbench.storage.schema import IndexRevision, KnowledgeBase
                            revision = db.get(IndexRevision, self.revision_id)
                            db.scalar(select(KnowledgeBase).where(
                                KnowledgeBase.id == revision.kb_id).with_for_update())
                            db.refresh(revision)
                            if revision.status == "invalidated":
                                saved_details = {k: v for k, v in saved_details.items()
                                                 if k not in {"request", "response", "replay_response"}}
                        call.status = attempt_status
                        call.details = saved_details
            attempt_closed = True

        start = time.monotonic()
        status = "response_unknown"
        try:
            headers = (
                {"Authorization": "Bearer " + self.config.api_key}
                if self.config.api_key
                else {}
            )
            limit_timeout=self.request_limits(purpose)['timeout']
            timeout = min(limit_timeout, remaining) if isinstance(remaining, (int, float)) else limit_timeout
            if cache and self._http_client is None:
                self._http_client = httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False)
            context = (nullcontext(self._http_client) if cache else
                       httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False))
            with context as client:
                client.timeout = httpx.Timeout(timeout)
                connect_failures = rate_failures = 0
                while True:
                    reserve()
                    details["attempts"] += 1
                    status = "response_unknown"
                    try:
                        response = client.post(
                            self.config.base_url + route, json=payload, headers=headers
                        )
                        details["http_elapsed_ms"] = round((time.monotonic() - attempt_start) * 1000, 3)
                    except httpx.ConnectError:
                        status = "connection_failed"
                        finish_attempt("connection_failed")
                        if connect_failures >= self.config.connect_retries:
                            raise ModelError("model_connection_failed") from None
                        connect_failures += 1
                        retry_reason = "connection_failed"
                        if self.guard:
                            remaining = self.guard()
                            if isinstance(remaining, (int, float)):
                                client.timeout = httpx.Timeout(
                                    min(limit_timeout, remaining)
                                )
                        continue
                    if response.status_code != 429:
                        break
                    details["http_status"] = 429
                    finish_attempt("rejected")
                    status = "rejected"
                    if rate_failures >= self.config.rate_limit_retries:
                        raise ModelError("model_rate_limited")
                    delay = 2**rate_failures
                    retry_after = response.headers.get("Retry-After")
                    if retry_after:
                        try:
                            delay = float(retry_after)
                        except ValueError:
                            try:
                                delay = (
                                    parsedate_to_datetime(retry_after).timestamp()
                                    - time.time()
                                )
                            except (ValueError, TypeError, OverflowError):
                                pass
                    if not math.isfinite(delay) or delay > 60:
                        raise ModelError("model_rate_limited")
                    delay = max(0, delay)
                    remaining = self.guard() if self.guard else None
                    if isinstance(remaining, (int, float)) and delay >= remaining:
                        raise ModelError("model_retry_budget_exceeded")
                    wait_start = time.monotonic()
                    time.sleep(delay)
                    retry_wait_ms = round((time.monotonic() - wait_start) * 1000, 3)
                    retry_reason = "http_429"
                    rate_failures += 1
                    details["rate_limit_retries"] = rate_failures
                    if self.guard:
                        remaining = self.guard()
                        if isinstance(remaining, (int, float)):
                            client.timeout = httpx.Timeout(
                                min(limit_timeout, remaining)
                            )
                    status = "response_unknown"
                details.pop("http_status", None)
                if response.status_code >= 400:
                    details["http_status"] = response.status_code
                    status = "rejected"
                    raise ModelError("model_http_error")
                if response.status_code != 200:
                    raise ModelError("model_unexpected_status")
                status = "invalid_response"
                try:
                    result = response.json()
                except ValueError:
                    raise ModelError("model_invalid_json") from None
                if not isinstance(result, dict):
                    raise ModelError("model_invalid_response")
                details["usage"] = usage_numbers(result.get("usage"))
                details["output_workload"] = visible_output(result, self.config.tokenizer_path)
                details["returned_model"] = result.get("model")
                details["response_hash"] = fingerprint(result)
                if route == "/chat/completions":
                    if not isinstance(result.get("choices"), list):
                        raise ModelError("chat_invalid_response")
                    # Do not persist or expose provider reasoning_content/hidden traces.
                    details["response"] = {
                        "choices": [
                            {
                                "content": c.get("message", {}).get("content"),
                                "finish_reason": c.get("finish_reason"),
                            }
                            for c in (result.get("choices") or [])
                            if isinstance(c, dict)
                            and isinstance(c.get("message"), dict)
                        ]
                    }
                if self.run_id or self.revision_id or cache:
                    if route == "/chat/completions":
                        details["replay_response"] = {"choices": [
                            {"message": {"content": c["content"]}, "finish_reason": c["finish_reason"]}
                            for c in details["response"]["choices"]], "usage": details["usage"]}
                    else:
                        details["replay_response"] = {k: result[k] for k in ("data", "results", "usage") if k in result}
                    details["replay_hash"] = fingerprint(details["replay_response"])
                status = "received"
                if self.revision_id or self.ingestion_job_id:
                    details.pop("response", None)
                # Persist the receipt before populating the cross-build cache.
                finish_attempt(status)
                if cache:
                    if self.guard:
                        self.guard()
                    if route != "/embeddings":
                        cache.put("http_response", cache_input, details["replay_response"])
                return result
        except httpx.TimeoutException:
            raise ModelError("model_timeout_response_unknown") from None
        except httpx.HTTPError:
            raise ModelError("model_transport_error") from None
        finally:
            details["elapsed_ms"] = round((time.monotonic() - start) * 1000, 2)
            finish_attempt(status)
            self.calls.append({
                "id": call_id,
                "purpose": purpose,
                "status": status,
                **{k: v for k, v in details.items() if not (self.revision_id or self.ingestion_job_id) or k != "replay_response"},
            })

    def embed(self, texts):
        self.config.validate_ready()
        if not texts:
            raise ModelError("embedding_empty_input")
        if any(
            not t.strip() or len(t.encode()) > self.config.max_input_bytes
            for t in texts
        ):
            raise ModelError("embedding_input_limit")
        cache = self.build_cache()
        if self.guard:
            self.guard()
        resolved = {}
        pending = []
        cached_vectors = cache.get_many("embedding", texts) if cache else {}
        for text in dict.fromkeys(texts) if cache else texts:
            saved = cached_vectors.get(cache.key("embedding", text)) if cache else None
            if saved is None:
                pending.append(text)
            else:
                resolved[text] = self._valid_vector(saved.get("vector"))
        batches = self.embedding_batches(pending)
        vectors = []
        for batch in batches:
            completed = []
            body = {"input": batch, "encoding_format": "float"}
            if self.config.send_dimensions:
                body["dimensions"] = self.config.dimensions
            response = self._post("/embeddings", body, "embedding")
            data = response.get("data")
            if (
                not isinstance(data, list)
                or any(
                    not isinstance(r, dict) or type(r.get("index")) is not int
                    for r in data
                )
                or sorted(r.get("index", -1) for r in data) != list(range(len(batch)))
            ):
                raise ModelError("embedding_batch_mismatch")
            for row in sorted(data, key=lambda r: r["index"]):
                vector = self._valid_vector(row.get("embedding", []))
                vectors.append(vector)
                text = batch[row["index"]]
                resolved[text] = vector
                if cache:
                    completed.append((text, {"vector": vector}))
            if cache:
                cache.put_many("embedding", completed)
        return [resolved[t] for t in texts] if cache or self.config.batch_tokens else vectors

    def _valid_vector(self, vector):
        if (not isinstance(vector, list) or len(vector) != self.config.dimensions
                or any(isinstance(x, bool) or not isinstance(x, (int, float))
                       or not math.isfinite(x) for x in vector) or not any(vector)):
            raise ModelError("embedding_invalid_vector")
        return vector

    def embedding_batches(self, texts):
        if not self.config.batch_tokens:
            return [texts[i:i+self.config.batch_size] for i in range(0, len(texts), self.config.batch_size)]
        from workbench.ingestion.chunking import load_tokenizer
        tokenizer, _ = load_tokenizer(self.config.tokenizer_path)
        sized = sorted((len(tokenizer.encode(t, add_special_tokens=True).ids), i, t)
                       for i, t in enumerate(texts))
        batches, batch, tokens = [], [], 0
        for size, _, text in sized:
            if size > self.config.batch_tokens:
                raise ModelError("embedding_single_item_token_limit")
            if batch and (len(batch) >= self.config.batch_size or tokens+size > self.config.batch_tokens):
                batches.append(batch)
                batch, tokens = [], 0
            batch.append(text)
            tokens += size
        if batch:
            batches.append(batch)
        return batches

    def request_limits(self, purpose):
        if self.request_policy is not None and self.config.kind == 'chat':
            from workbench.domain.budgets import purpose_limits
            return purpose_limits(self.request_policy,purpose)
        return {'max_input_bytes':self.config.max_input_bytes,
                'max_output_tokens':self.config.max_output_tokens,'timeout':self.config.timeout}

    def effective_key(self, purpose):
        if self.request_policy is None or self.config.kind != 'chat':return self.config.key
        return fingerprint({'role_fingerprint':self.config.key,'purpose':purpose,'limits':self.request_limits(purpose)})

    def prepare_chat(self, messages, purpose, json_mode=False, stream=False):
        from workbench.models.request_budget import prepare_chat_request
        prepared=prepare_chat_request(messages,purpose,self.request_limits(purpose),
            {**self.config.public(),'json_requested':json_mode,'stream':stream})
        manifest=prepared['manifest']
        if not messages or not manifest['allowed']:
            event={'purpose':purpose,'no_http':True,'request_manifest':manifest,'code':'chat_input_limit'}
            self.no_http_events.append(event)
            if self.database and self.run_id:
                from workbench.agent.runs import event as emit
                with self.database.transaction() as db:emit(db,self.run_id,'request_rejected',event)
            raise ModelError('chat_input_limit')
        return prepared['body'], manifest

    def chat(self, messages, purpose="answer", json_mode=False):
        body, manifest = self.prepare_chat(messages, purpose, json_mode=json_mode)
        result = self._post("/chat/completions", body, purpose)
        try:
            choice = result["choices"][0]
            content = choice["message"]["content"]
            if choice.get("finish_reason") == "length":
                raise ModelError("chat_output_truncated")
            if not isinstance(content, str) or not content.strip():
                raise ModelError("chat_empty_output")
            return content
        except (KeyError, IndexError, TypeError):
            if self.revision_id:
                self.record_validation({'status':'invalid', 'category':'format_error', 'effective_items':0})
            raise ModelError("chat_invalid_response") from None
        except ModelError:
            if self.revision_id:
                self.record_validation({'status':'invalid', 'category':'format_error', 'effective_items':0})
            raise

    def stream_chat(self, messages, purpose='answer_stream'):
        """One HTTP stream attempt, with durable receipt or unknown-outcome fencing."""
        import json
        from sqlalchemy import select
        from workbench.agent.budget import reserve_attempt
        from workbench.models.workload import text_measurement
        self.config.validate_ready()
        payload,manifest=self.prepare_chat(messages,purpose,stream=True)
        key=fingerprint(payload)
        if self.database and self.run_id:
            with self.database.transaction() as db:
                previous=list(db.scalars(select(ModelCall).where(ModelCall.run_id==self.run_id,
                    ModelCall.purpose==purpose,ModelCall.request_hash==key,
                    ModelCall.config_fingerprint==self.effective_key(purpose)).order_by(ModelCall.created_at.desc())))
            for row in previous:
                if row.status in {'started','response_unknown'}: raise ModelError('prior_request_outcome_unknown')
                if row.status=='received' and 'stream_text' in row.details:
                    if fingerprint(row.details['stream_text']) != row.details['stream_hash']:
                        raise ModelError('stream_replay_hash_mismatch')
                    if self.guard:
                        try: self.guard()
                        except ModelError as exc:
                            if exc.code != 'model_call_budget_exceeded': raise
                    yield ChatDelta(text=row.details['stream_text'],usage=row.details.get('usage'),finish_reason='stop')
                    return
        remaining=self.guard() if self.guard else None
        call_id=uid();self._last_call_id=call_id
        details={'provider':self.config.public(),'request':payload,'request_manifest':manifest,
            'operation_id':purpose+':'+key,'usage':None,'attempts':1,
            'input_workload':request_measurement(payload,self.config.tokenizer_path),'output_workload':None}
        if self.database:
            with self.database.transaction() as db:
                reserve_attempt(db,self.run_id,self.revision_id,ModelCall(id=call_id,run_id=self.run_id,
                    revision_id=self.revision_id,ingestion_job_id=self.ingestion_job_id,purpose=purpose,
                    config_fingerprint=self.effective_key(purpose),request_hash=key,status='started',details=details),ingestion_token=self.ingestion_token,run_token=self.run_token)
        started=time.monotonic();status='response_unknown';text='';finished=None;done=False
        try:
            limit_timeout=self.request_limits(purpose)['timeout']
            timeout=min(limit_timeout,remaining) if isinstance(remaining,(int,float)) else limit_timeout
            headers={'Authorization':'Bearer '+self.config.api_key} if self.config.api_key else {}
            with httpx.Client(timeout=timeout,follow_redirects=False,trust_env=False) as client:
                with client.stream('POST',self.config.base_url+'/chat/completions',json=payload,headers=headers) as response:
                    if response.status_code != 200:
                        status='rejected';details['http_status']=response.status_code
                        raise ModelError('model_http_error')
                    data=[]
                    for line in response.iter_lines():
                        if self.guard:
                            # A received chunk consumes no new call: allow the admitted
                            # final call to finish while still checking scope/cancellation.
                            try: self.guard()
                            except ModelError as exc:
                                if exc.code != 'model_call_budget_exceeded': raise
                        if line.startswith('data:'):
                            data.append(line[5:].lstrip());continue
                        if line or not data: continue
                        value='\n'.join(data);data=[]
                        if value=='[DONE]': done=True;break
                        try:
                            item=json.loads(value)
                            usage=usage_numbers(item.get('usage'))
                            if usage is not None: details['usage']=usage
                            choices=item.get('choices',[])
                            delta_text='';reason=None
                            if choices:
                                choice=choices[0]
                                if choice.get('index',0) != 0: raise ValueError('unexpected_choice')
                                delta_text=choice.get('delta',{}).get('content') or ''
                                reason=choice.get('finish_reason')
                                if not isinstance(delta_text,str): raise ValueError('invalid_delta')
                            if reason is not None: finished=reason
                            text+=delta_text
                            if len(text.encode()) > self.config.max_output_tokens*64:
                                raise ModelError('stream_output_limit')
                            if delta_text or usage is not None or reason is not None:
                                yield ChatDelta(text=delta_text,usage=usage,finish_reason=reason)
                        except (ValueError,TypeError,KeyError,IndexError):
                            raise ModelError('stream_invalid_delta') from None
            if not done or not finished: raise ModelError('stream_response_unknown')
            if finished != 'stop':
                status='invalid_response'
                raise ModelError('chat_output_truncated' if finished=='length' else 'chat_invalid_response')
            if not text.strip():
                status='invalid_response';raise ModelError('chat_empty_output')
            details.update(stream_text=text,stream_hash=fingerprint(text),finish_reason=finished,
                output_workload=text_measurement(text,self.config.tokenizer_path))
            status='received'
        except httpx.HTTPError:
            raise ModelError('stream_response_unknown') from None
        finally:
            details['elapsed_ms']=round((time.monotonic()-started)*1000,3)
            if self.database:
                with self.database.transaction() as db:
                    call = self._owned_call(db, call_id, pending=True)
                    if call:
                        call.status=status;call.details=details
            self.calls.append({'id':call_id,'purpose':purpose,'status':status,**details})

    def rerank(self, query, documents):
        if (
            not documents
            or len(documents) > 100
            or any(len(t.encode()) > self.config.max_input_bytes for t in documents)
        ):
            raise ModelError("rerank_input_limit")
        response = self._post(
            "/rerank",
            {"query": query, "documents": documents, "top_n": len(documents)},
            "rerank",
        )
        rows = response.get("results", [])
        if sorted(r.get("index", -1) for r in rows) != list(range(len(documents))):
            raise ModelError("rerank_batch_mismatch")
        if any(
            not isinstance(r.get("relevance_score"), (int, float))
            or not math.isfinite(r["relevance_score"])
            for r in rows
        ):
            raise ModelError("rerank_invalid_score")
        return sorted(rows, key=lambda r: (-r["relevance_score"], r["index"]))
