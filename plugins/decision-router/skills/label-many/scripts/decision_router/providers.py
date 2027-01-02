"""Fixed-origin HTTPS clients for the decision router's six model routes."""

from __future__ import annotations

from contextlib import contextmanager
import contextvars
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import http.client
import json
import math
import os
import re
import select
import socket
import sys
import threading
import time


JEV = "typesafe/jev-latest"
WIZ = "bizrouter/wiz"
GEMINI = "google/gemini-decision-1"
PPLX = "perplexity/pplx-decider-v1.3"
EMBED = "bizrouter/opentoolsearch-embed-0.6b"
RERANK = "bizrouter/opentoolsearch-rerank-0.6b"
DECISION_MODELS = (JEV, WIZ, GEMINI, PPLX)
MAX_REQUEST = 256 * 1024
MAX_RESPONSE = 4 * 1024 * 1024
DIMENSIONS = 1024
ERRORS = {"missing_api_key", "invalid_input", "unsupported_model", "sensitive_input",
          "timeout", "authentication", "payment_required", "rate_limit", "http_error", "transport",
          "malformed_response",
          # Raised only by an opt-in local daily cap, before anything is sent.
          "local_cap"}
# LiteLLM fallback pattern (pattern only, no dependency): a transient failure
# retries the next model in the same decision group before giving up. The
# order is configurable through the router policy (`fallback_models`).
TRANSIENT_CODES = frozenset({"timeout", "rate_limit", "http_error", "transport"})
FALLBACK_ORDER = {
    JEV: (GEMINI,),
    GEMINI: (JEV,),
    WIZ: (JEV,),
    PPLX: (JEV, GEMINI),
}
# 3-tier decision fallback used automatically when any PPLX opt-in route is enabled
# and `fallback_models` is not explicitly configured.
FALLBACK_ORDER_6 = {
    JEV: (GEMINI, PPLX),
    GEMINI: (JEV, PPLX),
    WIZ: (JEV, PPLX),
    PPLX: (JEV, GEMINI),
}
STAGES = {"before_send", "send_unknown", "after_send"}
# Opt-in telemetry names one stage per model route.
STAGE_NAMES = {EMBED: "embed", RERANK: "rerank", JEV: "jev", GEMINI: "gemini", WIZ: "wiz", PPLX: "pplx"}


# Saturation is a stop signal, never a shorter advertised delay. No failed
# response body or raw server header is read into diagnostics.
_WAIT_OVERFLOW = 10**12
_DAY = r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)"
_WEEKDAY = r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"
_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
_HMS = r"[0-9]{2}:[0-9]{2}:[0-9]{2}"
_HTTP_DATE = re.compile(
    rf"(?:{_DAY}, [0-9]{{2}} {_MONTH} [0-9]{{4}} {_HMS} GMT"
    rf"|{_WEEKDAY}, [0-9]{{2}}-{_MONTH}-(?P<short_year>[0-9]{{2}}) {_HMS} GMT"
    rf"|{_DAY} {_MONTH} [ 0-9][0-9] {_HMS} [0-9]{{4}})"
)


def _retry_seconds(header, *, now=None):
    """Interpret RFC 9110 delay-seconds or HTTP-date. Never sleep in a hook."""
    if not isinstance(header, str):
        return None
    value = header.strip(" \t")
    if value.isascii() and value.isdecimal():
        digits = value.lstrip("0")
        if not digits:
            return None
        return _WAIT_OVERFLOW if len(digits) > 12 else int(digits)
    match = _HTTP_DATE.fullmatch(value)
    if not match:
        return None
    try:
        now = time.time() if now is None else now
        if match["short_year"]:
            # RFC 9110 section 5.6.7 uses a rolling 50-year window for RFC 850.
            current = datetime.fromtimestamp(now, timezone.utc)
            last = current.year + 50
            year = last - (last - int(match["short_year"])) % 100
            prefix, suffix = value[:match.start("short_year")], value[match.end("short_year"):]
            if year == last:
                candidate = parsedate_to_datetime(prefix + str(year) + suffix)
                if candidate.timetuple()[1:6] > current.timetuple()[1:6]:
                    year -= 100
            value = prefix + str(year) + suffix
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:  # Obsolete asctime is also UTC.
            dt = dt.replace(tzinfo=timezone.utc)
        seconds = math.ceil(dt.timestamp() - now)
    except (ValueError, TypeError, OSError, OverflowError):
        return None
    return seconds if seconds > 0 else None


class ProviderError(Exception):
    """Only bounded codes, stages and validated delay-seconds may be displayed."""

    def __init__(self, code: str, stage: str = "before_send", *, retry_after=None):
        self.retry_after = (min(retry_after, _WAIT_OVERFLOW)
                            if code == "rate_limit" and type(retry_after) is int and retry_after > 0
                            else None)
        self.code = code if code in ERRORS else "transport"
        self.stage = stage if stage in STAGES else "send_unknown"
        super().__init__(self.code)

    @property
    def retry_hint(self):
        if self.retry_after is None:
            return ""
        if self.retry_after >= _WAIT_OVERFLOW:
            return ", retry deferred"
        return f", retry after {self.retry_after}s"

    @property
    def locally_deferred(self):
        return self.retry_after is not None and self.stage == "before_send"


def _is_socket_stale(sock) -> bool:
    """Detect peer-closed (FIN/RST) idle keep-alive sockets before committing a request."""
    if sock is None:
        return True
    pending = getattr(sock, "pending", None)
    if callable(pending):
        try:
            n = pending()
            if isinstance(n, int) and n > 0:
                return True
        except (OSError, TypeError):
            return True
    fileno = getattr(sock, "fileno", None)
    if not callable(fileno):
        return False
    try:
        fd = fileno()
        if not isinstance(fd, int) or fd < 0:
            return True
        readable, _, errored = select.select([sock], [], [sock], 0.0)
        return bool(readable or errored)
    except (OSError, ValueError, TypeError):
        return True


class _ConnPool:
    """Single-host HTTPS connection slot for within-turn keep-alive reuse."""

    def __init__(self):
        self._lock = threading.Lock()
        self._closed = False
        self._host: str | None = None
        self._conn = None

    def acquire(self, host: str):
        with self._lock:
            if self._closed:
                return None
            if self._conn is not None and self._host == host and getattr(self._conn, "sock", None) is not None:
                conn = self._conn
                self._conn = None
                self._host = None
                return conn
        return None

    def release(self, host: str, conn) -> None:
        to_close = None
        with self._lock:
            if self._closed or getattr(conn, "sock", None) is None:
                to_close = conn
            else:
                to_close = self._conn
                self._host = host
                self._conn = conn
        if to_close is not None:
            try:
                to_close.close()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            self._closed = True
            conn = self._conn
            self._conn = None
            self._host = None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


_ACTIVE_POOL: contextvars.ContextVar[_ConnPool | None] = contextvars.ContextVar("avdr_conn_pool", default=None)


def _malformed():
    return ProviderError("malformed_response", "after_send")


def _unique_pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise _malformed()
        result[key] = value
    return result


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise _malformed()
    return number


def _decode(raw):
    try:
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
                            parse_float=_finite_float, parse_constant=_finite_float)
    except (UnicodeError, ValueError, RecursionError, OverflowError):
        raise _malformed() from None
    if not isinstance(result, dict):
        raise _malformed()
    return result


def _remaining(deadline, stage):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ProviderError("timeout", stage)
    return remaining


def _exchange(host, path, key, body, deadline):
    # Socket timeouts bound individual reads. This event also bounds DNS, TLS,
    # and a peer that slowly streams HTTP headers across many socket reads.
    _remaining(deadline, "before_send")
    pool = _ACTIVE_POOL.get()
    done = threading.Event()
    send_gate = threading.Lock()
    cancelled = False
    stage = "before_send"
    raw = bytearray()
    error = None
    sock = None

    def perform():
        nonlocal stage, error, sock
        conn = reply = None
        reusable = False
        try:
            conn = pool.acquire(host) if pool is not None else None
            if conn is not None and _is_socket_stale(getattr(conn, "sock", None)):
                try:
                    conn.close()
                except Exception:
                    pass
                conn = None
            if conn is None:
                conn = http.client.HTTPSConnection(host, timeout=_remaining(deadline, stage))
                conn.connect()
            active_sock = conn.sock
            timeout = _remaining(deadline, stage)
            if active_sock is not None:
                active_sock.settimeout(timeout)
            # A parent that has already reported before_send must win even when
            # this thread's clock still shows time after its connection returns.
            with send_gate:
                sock = active_sock
                if cancelled:
                    raise ProviderError("timeout", stage)
                _remaining(deadline, stage)
                stage = "send_unknown"
            headers = {
                "Authorization": "Bearer " + key, "Content-Type": "application/json",
                "Accept": "application/json",
            }
            if pool is not None:
                headers["Connection"] = "keep-alive"
            conn.request("POST", path, body=body, headers=headers)
            with send_gate:
                stage = "after_send"
            timeout = _remaining(deadline, stage)
            if active_sock is not None:
                active_sock.settimeout(timeout)
            reply = conn.getresponse()
            if reply.status != 200:
                code = {401: "authentication", 402: "payment_required", 403: "authentication", 429: "rate_limit"}
                wait = None
                if reply.status == 429:
                    get_header = getattr(reply, "getheader", None)
                    if callable(get_header):
                        try:
                            wait = _retry_seconds(get_header("Retry-After"))
                        except (http.client.HTTPException, OSError, TypeError, ValueError):
                            pass  # The status remains a rate limit even with a broken header.
                raise ProviderError(code.get(reply.status, "http_error"), stage, retry_after=wait)
            while True:
                timeout = _remaining(deadline, stage)
                if active_sock is not None:
                    active_sock.settimeout(timeout)
                chunk = reply.read1(min(65536, MAX_RESPONSE + 1 - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
                if len(raw) > MAX_RESPONSE:
                    raise _malformed()
            if type(reply.length) is int and reply.length > 0:
                raise _malformed()
            reusable = (pool is not None and not getattr(reply, "will_close", True))
        except ProviderError as exc:
            error = exc
        except TimeoutError:
            error = ProviderError("timeout", stage)
        except Exception:
            error = ProviderError("transport", stage)
        finally:
            if reply is not None:
                try:
                    reply.close()
                except Exception:
                    reusable = False
                    if error is None:
                        error = ProviderError("transport", stage)
            with send_gate:
                was_cancelled = cancelled
            if conn is not None:
                if reusable and error is None and not was_cancelled:
                    pool.release(host, conn)
                else:
                    try:
                        conn.close()
                    except Exception:
                        if error is None:
                            error = ProviderError("transport", stage)
            done.set()

    try:
        threading.Thread(target=perform, daemon=True).start()
    except (RuntimeError, OSError):
        raise ProviderError("transport", "before_send") from None
    if not done.wait(max(0.0, deadline - time.monotonic())):
        with send_gate:
            cancelled = True
            timeout_stage = stage
            connected_socket = sock
        if connected_socket is not None:
            try:
                connected_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        raise ProviderError("timeout", timeout_stage)
    if error is not None:
        raise error from None
    _remaining(deadline, stage)
    return _decode(raw)


def _text(value):
    return (isinstance(value, str) and 0 < len(value) <= MAX_REQUEST and bool(value.strip())
            and not any(ord(c) < 32 and c not in "\t\n\r" for c in value))


def _texts(values):
    if not isinstance(values, list) or not 1 <= len(values) <= 256 or not all(map(_text, values)):
        raise ProviderError("invalid_input")


def _questions(questions):
    if not isinstance(questions, dict) or not 1 <= len(questions) <= 1000:
        raise ProviderError("invalid_input")
    for qid, question in questions.items():
        if (not isinstance(qid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", qid)
                or not isinstance(question, dict) or set(question) - {"type", "instructions", "criteria"}
                or not _text(question.get("instructions"))):
            raise ProviderError("invalid_input")
        kind, criteria = question.get("type"), question.get("criteria")
        if kind == "noul":
            if "criteria" not in question:
                continue
            valid = (isinstance(criteria, dict) and set(criteria) == {"true", "false"}
                     and all(map(_text, criteria.values())))
        elif kind == "choice":
            valid = (isinstance(criteria, dict) and 2 <= len(criteria) <= 255
                     and all(_text(k) and _text(v) for k, v in criteria.items()))
        elif kind == "score":
            valid = isinstance(criteria, list) and 2 <= len(criteria) <= 255 and all(map(_text, criteria))
        else:
            valid = False
        if not valid:
            raise ProviderError("invalid_input")


def _probability(value):
    return type(value) in (float, int) and 0 <= value <= 1


def _finite_number(value):
    return type(value) in (float, int) and -sys.float_info.max <= value <= sys.float_info.max


def estimate_cost(model: str, usage: dict | None, prices: dict | None) -> float | None:
    """Estimated USD for one call from token usage and a user-supplied price table.

    `prices` maps a model name to {"input": USD per 1M input tokens, "output":
    USD per 1M output tokens}. No price table is bundled: the router ships no
    vendor prices, so without configured prices this returns None and no cost
    is reported. Usage keys are the `decide` ones (input/output tokens); the
    embed/rerank usage keys (prompt/total tokens) are priced as input tokens.
    """
    if not usage or not prices:
        return None
    entry = prices.get(model)
    if not isinstance(entry, dict):
        return None
    input_price = entry.get("input")
    output_price = entry.get("output")
    if (type(input_price) not in (int, float) or type(output_price) not in (int, float)
            or input_price < 0 or output_price < 0):
        return None
    if model in (EMBED, RERANK):
        in_tokens, out_tokens = usage.get("total_tokens", usage.get("prompt_tokens")), 0
    else:
        in_tokens, out_tokens = usage.get("input_tokens"), usage.get("output_tokens")
    if type(in_tokens) is not int or type(out_tokens) is not int or in_tokens < 0 or out_tokens < 0:
        return None
    cost = (in_tokens * input_price + out_tokens * output_price) / 1_000_000
    # Do not round a small charge to zero before a budget comparison.
    return cost if math.isfinite(cost) else None


def _usage(reply, *token_fields):
    usage = reply.get("usage")
    if not isinstance(usage, dict) or not all(type(usage.get(key)) is int
                                               and 0 <= usage[key] < 2**53 for key in token_fields):
        raise _malformed()
    return {key: usage[key] for key in token_fields}


def _answer(answer, question):
    kind = question["type"]
    if not isinstance(answer, dict) or answer.get("type") != kind:
        raise _malformed()
    if kind == "noul":
        if (set(answer) - {"type", "noul", "confidence"} or not _probability(answer.get("noul"))
                or ("confidence" in answer and not _probability(answer["confidence"]))):
            raise _malformed()
        return

    expected = question["criteria"]
    if kind == "score":
        expected = {str(i): desc for i, desc in enumerate(expected)}
    probs = answer.get("probabilities")
    if (not _probability(answer.get("confidence")) or not isinstance(probs, dict)
            or probs.keys() != expected.keys() or not all(map(_probability, probs.values()))):
        raise _malformed()
    # BizRouter Wiz rounds each probability to four decimal places.
    rounding = len(probs) * 0.00005 + 1e-8
    if abs(math.fsum(probs.values()) - 1) > rounding:
        raise _malformed()
    if kind == "choice":
        choice = answer.get("choice")
        if (set(answer) != {"type", "choice", "confidence", "probabilities"}
                or not isinstance(choice, str) or choice not in expected
                or probs[choice] < max(probs.values())):
            raise _malformed()
    else:
        score = answer.get("score")
        weighted = math.fsum(int(i) * p for i, p in probs.items())
        if (set(answer) != {"type", "score", "confidence", "probabilities", "legend"}
                or answer["legend"] != expected or type(score) not in (int, float)
                or not 0 <= score <= len(expected) - 1 or abs(score - weighted) > 0.010001):
            raise _malformed()


def _list_data(reply, model, size):
    data = reply.get("data")
    if (reply.get("model") != model or reply.get("object") != "list"
            or not isinstance(data, list) or len(data) != size):
        raise _malformed()
    usage = _usage(reply, "prompt_tokens", "total_tokens")
    seen = set()
    for row in data:
        index = row.get("index") if isinstance(row, dict) else None
        if type(index) is not int or not 0 <= index < size or index in seen:
            raise _malformed()
        seen.add(index)
    return data, usage


class Client:
    """Each operation consumes the same absolute monotonic deadline."""

    def __init__(self, deadline: float, *, keep_alive: bool = False):
        if type(deadline) not in (int, float) or not math.isfinite(deadline):
            raise ProviderError("invalid_input")
        self.deadline = deadline
        self.last_model: str | None = None
        self.requested_model: str | None = None
        self.last_usage: dict | None = None
        self.total_usage: dict[str, int] = {}
        self.usage_by_model: dict[str, dict[str, int]] = {}
        # Sum of the cost field in the service's own replies, in the service's currency. None until a reply has one.
        self.billed: float | None = None
        self.validated_replies = 0
        # Per model: outcome, wall time (ms) and send attempts of this client's
        # operations. Kept in memory; only opt-in telemetry writes it out.
        self.stage_stats: dict[str, dict] = {}
        # Optional local daily cap (cache.DailyCap). None counts nothing.
        self.send_guard = None
        self._pool = _ConnPool() if keep_alive else None
        # One fixed origin, scoped to this submission only. Never persist key material.
        self._limited_until: dict[tuple[str, bytes], float] = {}

    def _record_usage(self, usage: dict) -> None:
        # Called only after response shape, model ID and usage validation.
        self.validated_replies += 1
        self.last_usage = usage
        per_model = self.usage_by_model.setdefault(self.last_model, {})
        for key, value in usage.items():
            self.total_usage[key] = self.total_usage.get(key, 0) + value
            per_model[key] = per_model.get(key, 0) + value
        if self.send_guard is not None:
            self.send_guard.record_usage(self.last_model, usage)

    def _record_cost(self, reply: dict) -> None:
        # A reply that is rejected later has been billed as well, so this runs before the checks.
        usage = reply.get("usage")
        cost = usage.get("cost") if isinstance(usage, dict) else None
        if type(cost) in (int, float) and 0 <= cost < 1e12:
            self.billed = (self.billed or 0.0) + cost

    @contextmanager
    def _timed(self, model):
        """Add one operation's wall time, send attempts and outcome to its model's stage entry.

        Status words: "ok", "failed:<code>" (with the send stage of the error),
        "unavailable:budget" when the submission's deadline had passed before
        anything was attempted, and "not_attempted:local_cap" when the local
        daily cap refused the send. A local wait reports "skipped:retry_after".
        A failure is never overwritten by a later ok.
        """
        entry = self.stage_stats.setdefault(model, {"status": None, "ms": 0.0, "calls": 0})
        attempts = entry["calls"]
        started = time.monotonic()
        try:
            yield
        except ProviderError as error:
            if error.locally_deferred:
                if entry["status"] is None:
                    entry["status"] = "skipped:retry_after"
                raise
            entry.pop("send_stage", None)
            if error.code == "local_cap":
                entry["status"] = "not_attempted:local_cap"
            elif error.code == "timeout" and error.stage == "before_send" and entry["calls"] == attempts:
                entry["status"] = "unavailable:budget"
            else:
                entry["status"] = "failed:" + error.code
                entry["send_stage"] = error.stage
            raise
        else:
            if entry["status"] in (None, "skipped:retry_after"):
                entry["status"] = "ok"
        finally:
            entry["ms"] += (time.monotonic() - started) * 1000.0

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    @contextmanager
    def time_slice(self, seconds: float):
        """Bound operations inside the block to `seconds` from now, never past the absolute deadline.

        A timed-out exchange is cancelled like any other, and the outer deadline
        is restored on exit so a later call still has the time that is left.
        """
        outer = self.deadline
        self.deadline = min(outer, time.monotonic() + seconds)
        try:
            yield self
        finally:
            self.deadline = outer

    def _post(self, model, path, payload):
        self.requested_model = model
        self.last_usage = None
        _remaining(self.deadline, "before_send")
        # A space or a line break copied along with the key is never part of it.
        key = (os.environ.get("BIZROUTER_API_KEY") or "").strip()
        if not key:
            raise ProviderError("missing_api_key")
        if len(key) > 4096 or not all(33 <= ord(c) <= 126 for c in key):
            raise ProviderError("invalid_input")
        try:
            serialized = json.dumps({"model": model, **payload}, ensure_ascii=False, allow_nan=False,
                                    separators=(",", ":"))
            body = serialized.encode("utf-8")
        except (ValueError, TypeError, RecursionError):
            raise ProviderError("invalid_input") from None
        if len(body) > MAX_REQUEST:
            raise ProviderError("invalid_input")
        if json.dumps(key, ensure_ascii=False)[1:-1] in serialized:
            raise ProviderError("sensitive_input")
        scope = (path, hashlib.sha256(key.encode("ascii")).digest())
        until = self._limited_until.get(scope)
        if until is not None:
            left = math.ceil(until - time.monotonic())
            if left > 0:
                raise ProviderError("rate_limit", "before_send", retry_after=left)
            del self._limited_until[scope]
        if self.send_guard is not None:
            # Counts this attempt before it is sent, or raises local_cap.
            self.send_guard.reserve(model)
        self.stage_stats.setdefault(model, {"status": None, "ms": 0.0, "calls": 0})["calls"] += 1
        token = _ACTIVE_POOL.set(self._pool)
        try:
            reply = _exchange("api.bizrouter.ai", path, key, body, self.deadline)
            self._record_cost(reply)
            return reply
        except ProviderError as error:
            if error.retry_after is not None:
                self._limited_until[scope] = time.monotonic() + error.retry_after
            raise
        finally:
            _ACTIVE_POOL.reset(token)

    def decide(self, model: str, state: str, questions: dict) -> dict:
        self.last_model = None
        if model not in DECISION_MODELS:
            raise ProviderError("unsupported_model")
        with self._timed(model):
            if not _text(state):
                raise ProviderError("invalid_input")
            _questions(questions)
            reply = self._post(model, "/v1/decisions", {"state": state, "questions": questions})
            actual = reply.get("model")
            if actual != model:
                raise _malformed()
            answers = reply.get("answers")
            if not isinstance(answers, dict) or answers.keys() != questions.keys():
                raise _malformed()
            usage = _usage(reply, "input_tokens", "output_tokens")
            for qid, question in questions.items():
                _answer(answers[qid], question)
            _remaining(self.deadline, "after_send")
            self.last_model = actual
            self._record_usage(usage)
        return answers

    def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        self.last_model = None
        with self._timed(EMBED):
            _texts(texts)
            reply = self._post(EMBED, "/v1/embeddings",
                               {"input": texts, "input_type": "query" if query else "document"})
            rows, usage = _list_data(reply, EMBED, len(texts))
            vectors = []
            for row in sorted(rows, key=lambda item: item["index"]):
                vector = row.get("embedding")
                if (row.get("object", "embedding") != "embedding" or not isinstance(vector, list)
                        or len(vector) != DIMENSIONS or not any(vector)
                        or not all(map(_finite_number, vector))):
                    raise _malformed()
                vectors.append([float(n) for n in vector])
            _remaining(self.deadline, "after_send")
            self.last_model = EMBED
            self._record_usage(usage)
        return vectors

    def rerank_scored(self, query: str, documents: list[str]) -> list[tuple[int, float]]:
        """Return (original_index, relevance_score) pairs sorted descending by relevance."""
        self.last_model = None
        with self._timed(RERANK):
            if not _text(query):
                raise ProviderError("invalid_input")
            _texts(documents)
            reply = self._post(RERANK, "/v1/rerank",
                               {"query": query, "documents": documents, "return_documents": False})
            rows, usage = _list_data(reply, RERANK, len(documents))
            if not all(_finite_number(row.get("relevance_score")) for row in rows):
                raise _malformed()
            order = sorted(rows, key=lambda row: row["relevance_score"], reverse=True)
            _remaining(self.deadline, "after_send")
            self.last_model = RERANK
            self._record_usage(usage)
        return [(row["index"], float(row["relevance_score"])) for row in order]

    def rerank(self, query: str, documents: list[str]) -> list[int]:
        return [idx for idx, _ in self.rerank_scored(query, documents)]
