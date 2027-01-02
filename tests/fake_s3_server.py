"""Local fake S3-compatible HTTP/HTTPS server for file-storage tests.

The server implements the subset of the S3 object API used by
``S3CompatibleProvider`` tests: path-style and virtual-hosted routing,
PUT/GET/HEAD/DELETE objects and HEAD buckets, independent AWS Signature V4
verification, and failure injection. It is test-only and never imported by
product code.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import ssl
import threading
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import Message
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Self
from urllib.parse import quote, unquote
from xml.etree import ElementTree

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

_ALGORITHM = "AWS4-HMAC-SHA256"
_AUTH_SCHEME = f"{_ALGORITHM} "
_REQUIRED_SIGNED_HEADERS = frozenset({"host", "x-amz-date", "x-amz-content-sha256"})


class _DropConnection(Exception):
    """Internal signal to close the connection without sending a response."""


class _HTTPError(Exception):
    """Internal response shortcut carrying only a status and extra headers."""

    def __init__(self, status: int, headers: dict[str, str] | None = None) -> None:
        super().__init__(status)
        self.status = status
        self.headers = headers if headers is not None else {}


@dataclass(frozen=True, slots=True)
class RecordedRequest:
    """One request observed by the fake server.

    ``status`` is ``0`` when the connection was dropped before a response.
    """

    method: str
    path: str
    host: str
    query: str
    headers: dict[str, str]
    bucket: str
    key: str
    status: int


@dataclass(slots=True)
class _MultipartUpload:
    bucket: str
    key: str
    parts: dict[int, tuple[bytes, str]]


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _parse_query(raw_query: str) -> dict[str, str]:
    params: dict[str, str] = {}
    for part in raw_query.split("&"):
        if not part:
            continue
        name, _, value = part.partition("=")
        params[unquote(name)] = unquote(value)
    return params


def _failure_matches(filter_value: str | None, method: str, raw_query: str) -> bool:
    if filter_value is None:
        return True
    filter_method, separator, query_part = filter_value.partition("?")
    if filter_method.upper() != method:
        return False
    if not separator:
        return True
    return query_part in raw_query


def _xml_response(
    root: ElementTree.Element,
) -> tuple[int, bytes, dict[str, str]]:
    body = ElementTree.tostring(root, encoding="utf-8")
    return (
        200,
        body,
        {"Content-Type": "application/xml", "Content-Length": str(len(body))},
    )


def _parse_complete_body(body: bytes) -> list[tuple[int, str]] | None:
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        return None
    if _local_name(root.tag) != "CompleteMultipartUpload":
        return None
    parts: list[tuple[int, str]] = []
    for element in root:
        if _local_name(element.tag) != "Part":
            continue
        part_number_text: str | None = None
        etag: str | None = None
        for child in element:
            name = _local_name(child.tag)
            if name == "PartNumber":
                part_number_text = child.text
            elif name == "ETag":
                etag = child.text
        if part_number_text is None or etag is None:
            return None
        try:
            part_number = int(part_number_text)
        except ValueError:
            return None
        parts.append((part_number, etag))
    return parts


def _host_without_port(host: str) -> str:
    host = host.strip()
    if host.startswith("["):
        end = host.find("]")
        if end != -1:
            return host[1:end]
        return host
    name, separator, port = host.rpartition(":")
    if separator and port.isdigit():
        return name
    return host


def _resolve_target(
    *,
    host: str,
    raw_path: str,
    buckets: set[str],
    virtual_hosted_host_suffix: str | None,
) -> tuple[str, str]:
    hostname = _host_without_port(host)
    virtual_bucket: str | None = None
    if virtual_hosted_host_suffix:
        suffix = f".{virtual_hosted_host_suffix}"
        if hostname.endswith(suffix) and len(hostname) > len(suffix):
            virtual_bucket = hostname[: -len(suffix)]
    if virtual_bucket is None:
        for bucket in sorted(buckets, key=len, reverse=True):
            if hostname.startswith(f"{bucket}."):
                virtual_bucket = bucket
                break
    if virtual_bucket is not None:
        key_path = raw_path.removeprefix("/")
        return virtual_bucket, unquote(key_path, encoding="utf-8", errors="replace")
    trimmed = raw_path.removeprefix("/")
    raw_bucket, _, raw_key = trimmed.partition("/")
    bucket = unquote(raw_bucket, encoding="utf-8", errors="replace")
    key = unquote(raw_key, encoding="utf-8", errors="replace")
    return bucket, key


def _normalize_header_value(value: str) -> str:
    return " ".join(value.split())


def _canonical_uri_candidates(raw_path: str) -> tuple[str, ...]:
    path = raw_path or "/"
    if not path.startswith("/"):
        path = f"/{path}"
    normalized = "/".join(
        quote(unquote(segment), safe="-_.~") for segment in path.split("/")
    )
    if normalized == path:
        return (path,)
    return (path, normalized)


def _canonical_query_string(raw_query: str) -> str:
    if not raw_query:
        return ""
    pairs: list[tuple[str, str]] = []
    for part in raw_query.split("&"):
        if not part:
            continue
        name, separator, value = part.partition("=")
        encoded_name = quote(unquote(name), safe="-_.~")
        encoded_value = quote(unquote(value), safe="-_.~") if separator else ""
        pairs.append((encoded_name, encoded_value))
    pairs.sort()
    return "&".join(f"{name}={value}" for name, value in pairs)


def _parse_authorization(value: str) -> tuple[str, str, str] | None:
    if not value.startswith(_AUTH_SCHEME):
        return None
    fields: dict[str, str] = {}
    for part in value.removeprefix(_AUTH_SCHEME).split(","):
        name, separator, field_value = part.strip().partition("=")
        if not separator:
            return None
        fields[name.strip()] = field_value.strip()
    credential = fields.get("Credential")
    signed_headers = fields.get("SignedHeaders")
    signature = fields.get("Signature")
    if credential is None or signed_headers is None or signature is None:
        return None
    return credential, signed_headers, signature


def _signing_key(secret_access_key: str, date: str, region: str) -> bytes:
    key = hmac.new(
        f"AWS4{secret_access_key}".encode(),
        date.encode(),
        hashlib.sha256,
    ).digest()
    key = hmac.new(key, region.encode(), hashlib.sha256).digest()
    key = hmac.new(key, b"s3", hashlib.sha256).digest()
    return hmac.new(key, b"aws4_request", hashlib.sha256).digest()


def _verify_sigv4(
    *,
    method: str,
    raw_path: str,
    raw_query: str,
    headers: Message,
    body: bytes,
    access_key_id: str,
    secret_access_key: str,
    region: str,
) -> bool:
    authorization = headers.get("Authorization")
    amz_date = headers.get("x-amz-date")
    payload_hash = headers.get("x-amz-content-sha256")
    if authorization is None or amz_date is None or payload_hash is None:
        return False
    parsed = _parse_authorization(authorization)
    if parsed is None:
        return False
    credential, signed_header_list, signature = parsed
    credential_parts = credential.split("/")
    if len(credential_parts) != 5:
        return False
    (
        credential_access_key,
        date,
        credential_region,
        service,
        terminator,
    ) = credential_parts
    if len(amz_date) != 16 or amz_date[8] != "T" or amz_date[15] != "Z":
        return False
    if not (amz_date[:8] + amz_date[9:15]).isdigit():
        return False
    if (
        credential_access_key != access_key_id
        or date != amz_date[:8]
        or credential_region != region
        or service != "s3"
        or terminator != "aws4_request"
    ):
        return False
    if (
        payload_hash != "UNSIGNED-PAYLOAD"
        and payload_hash.lower() != hashlib.sha256(body).hexdigest()
    ):
        return False
    raw_names = signed_header_list.split(";")
    signed_names = sorted({name.strip().lower() for name in raw_names if name.strip()})
    if not signed_names:
        return False
    if not _REQUIRED_SIGNED_HEADERS.issubset(signed_names):
        return False
    canonical_header_lines: list[str] = []
    for name in signed_names:
        values = headers.get_all(name)
        if not values:
            return False
        normalized = ",".join(_normalize_header_value(value) for value in values)
        canonical_header_lines.append(f"{name}:{normalized}\n")
    canonical_headers = "".join(canonical_header_lines)
    signed_headers = ";".join(signed_names)
    canonical_query = _canonical_query_string(raw_query)
    scope = f"{date}/{credential_region}/{service}/{terminator}"
    signing_key = _signing_key(secret_access_key, date, region)
    for canonical_uri in _canonical_uri_candidates(raw_path):
        canonical_request = (
            f"{method.upper()}\n{canonical_uri}\n{canonical_query}\n"
            f"{canonical_headers}\n{signed_headers}\n{payload_hash}"
        )
        string_to_sign = (
            f"{_ALGORITHM}\n{amz_date}\n{scope}\n"
            f"{hashlib.sha256(canonical_request.encode()).hexdigest()}"
        )
        expected = hmac.new(
            signing_key,
            string_to_sign.encode(),
            hashlib.sha256,
        ).hexdigest()
        if hmac.compare_digest(expected, signature.lower()):
            return True
    return False


def _collect_headers(headers: Message) -> dict[str, str]:
    collected: dict[str, str] = {}
    for name, value in headers.items():
        key = name.lower()
        if key in collected:
            collected[key] = f"{collected[key]}, {value}"
        else:
            collected[key] = value
    return collected


def _etag(body: bytes) -> str:
    digest = hashlib.md5(body, usedforsecurity=False).hexdigest()
    return f'"{digest}"'


class FakeS3Server:
    """Self-contained local fake S3 endpoint for tests.

    Use it as a context manager or call :meth:`start` and :meth:`stop`.
    """

    def __init__(
        self,
        *,
        buckets: Iterable[str] = ("test-bucket",),
        access_key_id: str = "test-access-key-id",
        secret_access_key: str = "test-secret-access-key",
        region: str = "us-east-1",
        ssl_context: ssl.SSLContext | None = None,
        virtual_hosted_host_suffix: str | None = None,
        upload_id_prefix: str = "",
    ) -> None:
        self.buckets: set[str] = set(buckets)
        self.objects: dict[tuple[str, str], tuple[bytes, datetime]] = {}
        self.in_progress_uploads: dict[str, _MultipartUpload] = {}
        self.requests: list[RecordedRequest] = []
        self.access_key_id = access_key_id
        self.secret_access_key = secret_access_key
        self.region = region
        self.virtual_hosted_host_suffix = virtual_hosted_host_suffix
        self.upload_id_prefix = upload_id_prefix
        self.fail_next: list[tuple[str | None, int]] = []
        self.delay_seconds = 0.0
        self.drop_next = False
        self._ssl_context = ssl_context
        self._lock = threading.Lock()
        self._server: _FakeS3HTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._endpoint: str | None = None

    @property
    def endpoint(self) -> str:
        if self._endpoint is None:
            raise RuntimeError("FakeS3Server is not running")
        return self._endpoint

    def start(self) -> None:
        if self._server is not None:
            return
        server = _FakeS3HTTPServer(("127.0.0.1", 0), _FakeS3RequestHandler, self)
        if self._ssl_context is not None:
            server.socket = self._ssl_context.wrap_socket(
                server.socket,
                server_side=True,
            )
        port = int(server.server_address[1])
        scheme = "https" if self._ssl_context is not None else "http"
        thread = threading.Thread(
            target=server.serve_forever,
            name=f"fake-s3-{port}",
            daemon=True,
        )
        thread.start()
        self._server = server
        self._thread = thread
        self._endpoint = f"{scheme}://127.0.0.1:{port}"

    def stop(self) -> None:
        server, self._server = self._server, None
        thread, self._thread = self._thread, None
        self._endpoint = None
        if server is None:
            return
        server.shutdown()
        server.server_close()
        if thread is not None:
            thread.join(timeout=5)

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        del exc_info
        self.stop()

    def _resolve(self, host: str, raw_path: str) -> tuple[str, str]:
        with self._lock:
            buckets = set(self.buckets)
        return _resolve_target(
            host=host,
            raw_path=raw_path,
            buckets=buckets,
            virtual_hosted_host_suffix=self.virtual_hosted_host_suffix,
        )

    def _take_drop(self) -> bool:
        with self._lock:
            if not self.drop_next:
                return False
            self.drop_next = False
            return True

    def _take_failure(self, method: str, raw_query: str) -> int | None:
        with self._lock:
            for index, (method_filter, status) in enumerate(self.fail_next):
                if _failure_matches(method_filter, method, raw_query):
                    del self.fail_next[index]
                    return status
        return None

    def _record(self, request: RecordedRequest) -> None:
        with self._lock:
            self.requests.append(request)

    def _bucket_exists(self, bucket: str) -> bool:
        with self._lock:
            return bucket in self.buckets

    def _put_object(self, bucket: str, key: str, body: bytes) -> str | None:
        with self._lock:
            if bucket not in self.buckets:
                return None
            self.objects[(bucket, key)] = (body, datetime.now(UTC))
        return _etag(body)

    def _get_object(self, bucket: str, key: str) -> tuple[bytes, datetime] | None:
        with self._lock:
            if bucket not in self.buckets:
                return None
            return self.objects.get((bucket, key))

    def _delete_object(self, bucket: str, key: str) -> bool | None:
        """Return ``None`` when the bucket is missing, else whether it existed."""
        with self._lock:
            if bucket not in self.buckets:
                return None
            return self.objects.pop((bucket, key), None) is not None

    def _create_upload(self, bucket: str, key: str) -> str | None:
        with self._lock:
            if bucket not in self.buckets:
                return None
            upload_id = f"{self.upload_id_prefix}{uuid.uuid4().hex}"
            self.in_progress_uploads[upload_id] = _MultipartUpload(
                bucket=bucket, key=key, parts={}
            )
            return upload_id

    def _store_part(
        self,
        upload_id: str,
        bucket: str,
        key: str,
        part_number: int,
        body: bytes,
    ) -> str | None:
        with self._lock:
            upload = self.in_progress_uploads.get(upload_id)
            if upload is None or upload.bucket != bucket or upload.key != key:
                return None
            etag = _etag(body)
            upload.parts[part_number] = (body, etag)
            return etag

    def _complete_upload(
        self,
        upload_id: str,
        bucket: str,
        key: str,
        requested: list[tuple[int, str]],
    ) -> tuple[int, bytes | None]:
        with self._lock:
            upload = self.in_progress_uploads.get(upload_id)
            if upload is None or upload.bucket != bucket or upload.key != key:
                return 404, None
            if not requested:
                return 400, None
            previous = 0
            chunks: list[bytes] = []
            for part_number, etag in requested:
                if part_number <= previous:
                    return 400, None
                previous = part_number
                stored = upload.parts.get(part_number)
                if stored is None or stored[1] != etag:
                    return 400, None
                chunks.append(stored[0])
            data = b"".join(chunks)
            self.objects[(bucket, key)] = (data, datetime.now(UTC))
            del self.in_progress_uploads[upload_id]
            return 200, data

    def _abort_upload(self, bucket: str, upload_id: str) -> int:
        with self._lock:
            if bucket not in self.buckets:
                return 404
            self.in_progress_uploads.pop(upload_id, None)
            return 204


class _FakeS3HTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(
        self,
        server_address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        owner: FakeS3Server,
    ) -> None:
        super().__init__(server_address, handler)
        self.owner = owner


class _FakeS3RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def _owner(self) -> FakeS3Server:
        server = self.server
        if not isinstance(server, _FakeS3HTTPServer):
            raise TypeError("unexpected server type")
        return server.owner

    def log_message(self, format: str, *args: object) -> None:
        del format, args

    def handle(self) -> None:
        try:
            super().handle()
        except _DropConnection:
            pass

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_GET(self) -> None:
        self._handle("GET")

    def do_HEAD(self) -> None:
        self._handle("HEAD")

    def do_DELETE(self) -> None:
        self._handle("DELETE")

    def do_POST(self) -> None:
        self._handle("POST")

    def _handle(self, method: str) -> None:
        owner = self._owner
        raw_path, _, raw_query = self.path.partition("?")
        headers = _collect_headers(self.headers)
        host = headers.get("host", "")
        bucket, key = owner._resolve(host, raw_path)
        status = 0
        response_body: bytes = b""
        response_headers: dict[str, str] = {}
        try:
            if owner._take_drop():
                self.close_connection = True
                raise _DropConnection
            body = self._read_body(method)
            if owner.delay_seconds > 0:
                time.sleep(owner.delay_seconds)
            injected = owner._take_failure(method, raw_query)
            if injected is not None:
                raise _HTTPError(injected)
            if not _verify_sigv4(
                method=method,
                raw_path=raw_path,
                raw_query=raw_query,
                headers=self.headers,
                body=body,
                access_key_id=owner.access_key_id,
                secret_access_key=owner.secret_access_key,
                region=owner.region,
            ):
                raise _HTTPError(403)
            status, response_body, response_headers = self._respond(
                owner,
                method,
                bucket,
                key,
                body,
                raw_query,
            )
        except _HTTPError as error:
            status = error.status
            response_body = b""
            response_headers = error.headers
        finally:
            owner._record(
                RecordedRequest(
                    method=method,
                    path=raw_path,
                    host=host,
                    query=raw_query,
                    headers=headers,
                    bucket=bucket,
                    key=key,
                    status=status,
                )
            )
        self._send(method, status, response_body, response_headers)

    def _read_body(self, method: str) -> bytes:
        transfer_encoding = self.headers.get("Transfer-Encoding", "")
        if "chunked" in transfer_encoding.lower():
            raise _HTTPError(411)
        content_length = self.headers.get("Content-Length")
        if content_length is None:
            if method == "PUT":
                raise _HTTPError(411)
            return b""
        try:
            length = int(content_length)
        except ValueError as error:
            raise _HTTPError(400) from error
        if length < 0:
            raise _HTTPError(400)
        if length == 0:
            return b""
        body = self.rfile.read(length)
        if len(body) != length:
            raise _HTTPError(400)
        return body

    def _respond(
        self,
        owner: FakeS3Server,
        method: str,
        bucket: str,
        key: str,
        body: bytes,
        raw_query: str,
    ) -> tuple[int, bytes, dict[str, str]]:
        query = _parse_query(raw_query)
        if method == "POST" and "uploads" in query:
            upload_id = owner._create_upload(bucket, key)
            if upload_id is None:
                return 404, b"", {}
            root = ElementTree.Element(
                "InitiateMultipartUploadResult",
                {"xmlns": "http://s3.amazonaws.com/doc/2006-03-01/"},
            )
            ElementTree.SubElement(root, "Bucket").text = bucket
            ElementTree.SubElement(root, "Key").text = key
            ElementTree.SubElement(root, "UploadId").text = upload_id
            return _xml_response(root)
        if method == "PUT" and ("partNumber" in query or "uploadId" in query):
            if "partNumber" not in query or "uploadId" not in query:
                return 400, b"", {}
            try:
                part_number = int(query["partNumber"])
            except ValueError:
                return 400, b"", {}
            if not 1 <= part_number <= 10_000:
                return 400, b"", {}
            etag = owner._store_part(query["uploadId"], bucket, key, part_number, body)
            if etag is None:
                return 404, b"", {}
            return 200, b"", {"ETag": etag, "Content-Length": "0"}
        if method == "POST" and "uploadId" in query:
            requested = _parse_complete_body(body)
            if requested is None:
                return 400, b"", {}
            result, data = owner._complete_upload(
                query["uploadId"], bucket, key, requested
            )
            if result != 200 or data is None:
                return result, b"", {}
            root = ElementTree.Element(
                "CompleteMultipartUploadResult",
                {"xmlns": "http://s3.amazonaws.com/doc/2006-03-01/"},
            )
            ElementTree.SubElement(root, "Bucket").text = bucket
            ElementTree.SubElement(root, "Key").text = key
            ElementTree.SubElement(root, "ETag").text = _etag(data)
            return _xml_response(root)
        if method == "DELETE" and "uploadId" in query:
            status = owner._abort_upload(bucket, query["uploadId"])
            if status != 204:
                return status, b"", {}
            return 204, b"", {}
        if method == "PUT":
            etag = owner._put_object(bucket, key, body)
            if etag is None:
                return 404, b"", {}
            return 200, b"", {"ETag": etag, "Content-Length": "0"}
        if method == "GET":
            stored = owner._get_object(bucket, key)
            if stored is None:
                return 404, b"", {}
            data, modified = stored
            return (
                200,
                data,
                {
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(len(data)),
                    "Last-Modified": format_datetime(modified, usegmt=True),
                    "ETag": _etag(data),
                },
            )
        if method == "HEAD":
            if not key:
                if owner._bucket_exists(bucket):
                    return 200, b"", {"Content-Length": "0"}
                return 404, b"", {}
            stored = owner._get_object(bucket, key)
            if stored is None:
                return 404, b"", {}
            data, modified = stored
            return (
                200,
                b"",
                {
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(len(data)),
                    "Last-Modified": format_datetime(modified, usegmt=True),
                    "ETag": _etag(data),
                },
            )
        if method == "DELETE":
            deleted = owner._delete_object(bucket, key)
            if deleted is None:
                return 404, b"", {}
            return 204, b"", {}
        return 405, b"", {"Allow": "PUT, GET, HEAD, DELETE"}

    def _send(
        self,
        method: str,
        status: int,
        body: bytes,
        headers: dict[str, str],
    ) -> None:
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        if status != 204 and "Content-Length" not in headers:
            self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        if method != "HEAD" and status != 204 and body:
            self.wfile.write(body)


class FakeS3SSLContext(ssl.SSLContext):
    """TLS server context carrying the generated certificate PEM paths."""

    cert_path: Path
    key_path: Path


def make_test_ssl_context(
    tmp_path: Path,
    *,
    hostname: str = "127.0.0.1",
    expired: bool = False,
) -> ssl.SSLContext:
    """Create a self-signed TLS server context for fake S3 tests.

    The returned context is a :class:`FakeS3SSLContext` exposing ``cert_path``
    and ``key_path`` for tests that need to trust or inspect the certificate.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    if expired:
        not_before = now - timedelta(days=2)
        not_after = now - timedelta(days=1)
    else:
        not_before = now - timedelta(minutes=5)
        not_after = now + timedelta(days=1)
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        subject_alt_name: x509.GeneralName = x509.DNSName(hostname)
    else:
        subject_alt_name = x509.IPAddress(address)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(
            x509.BasicConstraints(ca=True, path_length=None),
            critical=True,
        )
        .add_extension(
            x509.SubjectAlternativeName([subject_alt_name]),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    token = uuid.uuid4().hex
    cert_path = tmp_path / f"fake-s3-{token}-cert.pem"
    key_path = tmp_path / f"fake-s3-{token}-key.pem"
    tmp_path.mkdir(parents=True, exist_ok=True)
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = FakeS3SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.cert_path = cert_path
    context.key_path = key_path
    context.load_cert_chain(certfile=cert_path, keyfile=key_path)
    return context
