import asyncio
import math
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from typing import Literal
from uuid import UUID, uuid4

from pydantic import JsonValue, ValidationError

from pda_security.audit_bridge import emit_audit_write_failed
from pda_security.permission_filter import (
    PERMISSION_FILTER_DENIED,
    PERMISSION_FILTER_INVALID,
    PERMISSION_FILTER_UNAVAILABLE,
    MCPPermissionFilter,
    MCPPermissionRequest,
    MCPPermissionVerdict,
    PermissionConversationEntry,
    PermissionFilterError,
    PermissionFilterInvalid,
    PermissionFilterUnavailable,
)
from pda_security.schema import validate_instance
from pda_security.tools import (
    Effect,
    ExecutionReceipt,
    MailSendPolicy,
    PermissionFilterRecord,
    Policy,
    Principal,
    PrincipalReader,
    RegisteredTool,
    ToolArguments,
    ToolAudit,
    ToolCall,
    ToolError,
    ToolOutputInvalid,
    ToolRegistry,
    ToolStore,
    ToolUnavailable,
    Trace,
    canonical,
    content_hash,
    unavailable_tool_error,
)

# Hard bound for one tool result before the model-facing bound applies.
MAX_TOOL_RESULT_BYTES = 131072


class ToolService:
    def __init__(
        self,
        store: ToolStore | None,
        registry: ToolRegistry,
        *,
        ttl: int = 300,
        timeout: float = 10,
        policy: Policy | None = None,
        mail_send: MailSendPolicy | None = None,
        permission_filter: MCPPermissionFilter | None = None,
    ) -> None:
        if ttl <= 0 or timeout <= 0 or not math.isfinite(timeout):
            raise ValueError("Invalid tool call TTL")
        self.repository, self.registry = store, registry
        self.ttl, self.policy = ttl, policy or Policy()
        self.timeout = timeout
        self.mail_send = mail_send
        self.permission_filter = permission_filter

    @property
    def store(self) -> ToolStore:
        if self.repository is None:
            raise ToolUnavailable
        return self.repository

    def _emit_audit_write_failed(
        self, *, action: str, denied: bool = False, stage: str
    ) -> None:
        """Emit the safe ``audit.write_failed`` event without propagating."""

        emit_audit_write_failed(
            domain="tool",
            action=action,
            denied=denied,
            stage=stage,
        )

    def _validate(
        self, tool_id: str, arguments: dict[str, JsonValue]
    ) -> tuple[RegisteredTool, ToolArguments]:
        tool = self.registry.tools.get(tool_id)
        if tool is None:
            raise ToolError("unknown_tool", 404)
        # Classification comes only from the server-owned registry.
        try:
            encoded = canonical(arguments)
            if len(encoded) > 16384:
                raise ValueError("Arguments too large")
            validated = tool.definition.argument_type.model_validate_json(encoded)
            if tool.definition.input_schema is not None:
                payload = {
                    key: value
                    for key, value in validated.model_dump(mode="json").items()
                    if key != "resource_id"
                }
                validate_instance(payload, tool.definition.input_schema)
        except ValidationError, ValueError:
            raise ToolError("invalid_arguments", 422) from None
        return tool, validated

    async def resolve_async(
        self, tool_id: str, arguments: dict[str, JsonValue], principal: Principal
    ) -> tuple[RegisteredTool, ToolArguments, Literal["allow"]]:
        tool, validated = self._validate(tool_id, arguments)
        if tool.revalidate is not None:
            try:
                await tool.revalidate()
            except ToolError:
                raise
            except Exception as exc:  # noqa: BLE001 - revalidator outage fails closed.
                raise unavailable_tool_error(exc) from None
        decision = await self.policy.evaluate_async(
            tool.definition, validated, principal, mail_send=self.mail_send
        )
        if (
            tool.definition.effect is Effect.USER_MCP
            and principal.source == "agent"
            and self.permission_filter is None
        ):
            raise ToolError("permission_filter_unavailable", 403)
        return tool, validated, decision

    def resolve(
        self, tool_id: str, arguments: dict[str, JsonValue], principal: Principal
    ) -> tuple[RegisteredTool, ToolArguments, Literal["allow"]]:
        tool, validated = self._validate(tool_id, arguments)
        decision = self.policy.evaluate(tool.definition, validated, principal)
        if (
            tool.definition.effect is Effect.USER_MCP
            and principal.source == "agent"
            and self.permission_filter is None
        ):
            raise ToolError("permission_filter_unavailable", 403)
        return tool, validated, decision

    def _namespace_of(self, tool_id: str) -> Literal["tool", "widget"]:
        tool = self.registry.tools.get(tool_id)
        return tool.definition.audit_namespace if tool is not None else "tool"

    def audit(
        self,
        principal: Principal,
        trace: Trace,
        tool_id: str,
        event: Literal["proposed", "claimed", "succeeded", "unknown", "denied"],
        code: str,
        *,
        call: ToolCall | None = None,
        namespace: Literal["tool", "widget"] = "tool",
        metadata: dict[str, JsonValue] | None = None,
    ) -> ToolAudit:
        return ToolAudit(
            schema_version=2,
            event_id=uuid4(),
            call_id=call.id if call else None,
            trace=trace,
            owner_id=principal.owner_id,
            actor_id=principal.owner_id if principal.authenticated else None,
            session_id=principal.session_id,
            mode=principal.mode,
            tool_id=tool_id,
            resource_hash=content_hash(call.resource_id) if call else None,
            arguments_hash=call.arguments_hash if call else None,
            policy_version=self.policy.version,
            event=event,
            code=code,
            at=time.time(),
            namespace=namespace,
            role=principal.role,
            source=principal.source,
            metadata=metadata,
        )

    async def _evaluate_permission_filter(
        self,
        tool: RegisteredTool,
        validated: ToolArguments,
        principal: Principal,
        conversation_context: Sequence[PermissionConversationEntry],
    ) -> tuple[PermissionFilterRecord | None, dict[str, JsonValue] | None]:
        if not (
            tool.definition.effect is Effect.USER_MCP and principal.source == "agent"
        ):
            return None, None
        started = time.monotonic()

        def metadata_for(
            code: str,
            *,
            verdict: Literal["approved", "denied"] | None = None,
            filter_version: str | None = None,
        ) -> dict[str, JsonValue]:
            # Safe metadata only: never raw reason, arguments, description,
            # conversation text or model output.
            latency_ms = max(0, int(round((time.monotonic() - started) * 1000)))  # noqa: RUF046
            meta: dict[str, JsonValue] = {"code": code, "latency_ms": latency_ms}
            if verdict is not None:
                meta["verdict"] = verdict
            if filter_version:
                meta["filter_version"] = filter_version
            return meta

        if self.permission_filter is None:
            raise ToolError(
                PERMISSION_FILTER_UNAVAILABLE,
                403,
                filter_metadata=metadata_for(PERMISSION_FILTER_UNAVAILABLE),
            )
        tool_id = tool.definition.tool_id
        raw_tool_name = tool_id.removeprefix(f"{validated.resource_id}.")
        arguments = {
            key: value
            for key, value in validated.model_dump(mode="json").items()
            if key != "resource_id"
        }
        request = MCPPermissionRequest(
            conversation_context=tuple(conversation_context),
            tool_name=raw_tool_name,
            description=tool.description,
            input_schema=dict(tool.definition.input_schema or {}),
            arguments=arguments,
            current_turn_start=None,
        )
        try:
            verdict = await self.permission_filter(request)
        except asyncio.CancelledError:
            raise
        except PermissionFilterInvalid:
            raise ToolError(
                PERMISSION_FILTER_INVALID,
                403,
                filter_metadata=metadata_for(PERMISSION_FILTER_INVALID),
            ) from None
        except PermissionFilterUnavailable:
            raise ToolError(
                PERMISSION_FILTER_UNAVAILABLE,
                403,
                filter_metadata=metadata_for(PERMISSION_FILTER_UNAVAILABLE),
            ) from None
        except PermissionFilterError as exc:
            raise ToolError(
                exc.code,
                403,
                filter_metadata=metadata_for(exc.code),
            ) from None
        except Exception:  # noqa: BLE001 - filter failures fail closed.
            raise ToolError(
                PERMISSION_FILTER_UNAVAILABLE,
                403,
                filter_metadata=metadata_for(PERMISSION_FILTER_UNAVAILABLE),
            ) from None
        if not isinstance(verdict, MCPPermissionVerdict):
            raise ToolError(
                PERMISSION_FILTER_INVALID,
                403,
                filter_metadata=metadata_for(PERMISSION_FILTER_INVALID),
            )
        if verdict.approved is not True:
            try:
                denied_version = (
                    verdict.filter_version or self.permission_filter.filter_version
                )
            except Exception:  # noqa: BLE001 - metadata version is best-effort.
                denied_version = ""
            raise ToolError(
                PERMISSION_FILTER_DENIED,
                403,
                reason=verdict.reason,
                filter_metadata=metadata_for(
                    PERMISSION_FILTER_DENIED,
                    verdict="denied",
                    filter_version=denied_version,
                ),
            )
        try:
            filter_version = (
                verdict.filter_version or self.permission_filter.filter_version
            )
        except Exception:  # noqa: BLE001 - unreadable filter version fails closed.
            raise ToolError(
                PERMISSION_FILTER_UNAVAILABLE,
                403,
                filter_metadata=metadata_for(PERMISSION_FILTER_UNAVAILABLE),
            ) from None
        if not filter_version:
            raise ToolError(
                PERMISSION_FILTER_INVALID,
                403,
                filter_metadata=metadata_for(PERMISSION_FILTER_INVALID),
            )
        return (
            PermissionFilterRecord(decision="approved", filter_version=filter_version),
            metadata_for(
                "allowed", verdict="approved", filter_version=filter_version
            ),
        )

    @staticmethod
    def _notify_permission_filter_observer(
        observer: Callable[[dict[str, JsonValue]], None] | None,
        metadata: dict[str, JsonValue],
    ) -> None:
        """Report safe filter metadata without letting observer errors affect policy."""

        if observer is None:
            return
        with suppress(Exception):
            observer(dict(metadata))

    async def prepare(
        self,
        reader: PrincipalReader,
        trace: Trace,
        tool_id: str,
        arguments: dict[str, JsonValue],
        key: UUID,
        conversation_context: Sequence[PermissionConversationEntry] = (),
        permission_filter_observer: Callable[[dict[str, JsonValue]], None]
        | None = None,
    ) -> ToolCall:
        principal = await reader()
        try:
            tool, validated, decision = await self.resolve_async(
                tool_id, arguments, principal
            )
            verdict_record, filter_metadata = await self._evaluate_permission_filter(
                tool, validated, principal, conversation_context
            )
            if filter_metadata is not None:
                self._notify_permission_filter_observer(
                    permission_filter_observer, filter_metadata
                )
            args_hash = content_hash(validated.model_dump(mode="json"))
            material = {
                "principal": principal.model_dump(mode="json"),
                "tool_id": tool_id,
                "arguments_hash": args_hash,
                "definition_hash": tool.definition.fingerprint(),
                "policy_version": self.policy.version,
                "idempotency_key": str(key),
            }
            now = time.time()
            call = ToolCall(
                schema_version=2,
                id=uuid4(),
                principal=principal,
                trace=trace,
                tool_id=tool_id,
                resource_id=validated.resource_id,
                arguments_hash=args_hash,
                definition_hash=tool.definition.fingerprint(),
                policy_version=self.policy.version,
                idempotency_key=key,
                request_hash=content_hash(material),
                decision="allow",
                status="ready",
                created_at=now,
                expires_at=now + self.ttl,
                permission_filter=verdict_record,
            )
            return await self.store.create(
                call,
                self.audit(
                    principal,
                    trace,
                    tool_id,
                    "proposed",
                    decision,
                    call=call,
                    namespace=tool.definition.audit_namespace,
                    metadata=(
                        {"permission_filter": filter_metadata}
                        if filter_metadata is not None
                        else None
                    ),
                ),
            )
        except ToolError as exc:
            namespace = self._namespace_of(tool_id)
            if exc.filter_metadata is not None:
                self._notify_permission_filter_observer(
                    permission_filter_observer, exc.filter_metadata
                )
            try:
                await self.store.record(
                    self.audit(
                        principal,
                        trace,
                        tool_id,
                        "denied",
                        exc.code,
                        namespace=namespace,
                        metadata=(
                            {"permission_filter": exc.filter_metadata}
                            if exc.filter_metadata is not None
                            else None
                        ),
                    )
                )
            except Exception:  # noqa: BLE001 - audit failure keeps the denial.
                self._emit_audit_write_failed(
                    action="prepare_denied", denied=True, stage="prepare"
                )
            raise

    def _check_binding(
        self,
        call: ToolCall,
        principal: Principal,
        tool: RegisteredTool,
        validated: ToolArguments,
        decision: Literal["allow"],
    ) -> None:
        if call.principal != principal:
            raise ToolError("principal_changed")
        if call.expires_at <= time.time():
            raise ToolError("tool_call_expired", 409)
        if (
            call.tool_id != tool.definition.tool_id
            or call.arguments_hash != content_hash(validated.model_dump(mode="json"))
            or call.resource_id != validated.resource_id
        ):
            raise ToolError("tool_arguments_changed")
        if call.policy_version != self.policy.version or call.decision != decision:
            raise ToolError("policy_changed", 409)
        if call.definition_hash != tool.definition.fingerprint():
            raise ToolError("tool_definition_changed", 409)
        if tool.definition.effect is Effect.USER_MCP and principal.source == "agent":
            if self.permission_filter is None:
                raise ToolError(PERMISSION_FILTER_UNAVAILABLE, 403)
            if (
                call.permission_filter is None
                or call.permission_filter.decision != "approved"
            ):
                raise ToolError(PERMISSION_FILTER_DENIED, 403)
            try:
                current_version = self.permission_filter.filter_version
            except Exception:  # noqa: BLE001 - unreadable filter version fails closed.
                raise ToolError(PERMISSION_FILTER_UNAVAILABLE, 403) from None
            if call.permission_filter.filter_version != current_version:
                raise ToolError("policy_changed", 409)

    def check(
        self,
        call: ToolCall,
        principal: Principal,
        tool_id: str,
        arguments: dict[str, JsonValue],
    ) -> tuple[RegisteredTool, ToolArguments]:
        if call.principal != principal:
            raise ToolError("principal_changed")
        if call.expires_at <= time.time():
            raise ToolError("tool_call_expired", 409)
        tool, validated, decision = self.resolve(tool_id, arguments, principal)
        self._check_binding(call, principal, tool, validated, decision)
        return tool, validated

    async def check_async(
        self,
        call: ToolCall,
        principal: Principal,
        tool_id: str,
        arguments: dict[str, JsonValue],
    ) -> tuple[RegisteredTool, ToolArguments]:
        if call.principal != principal:
            raise ToolError("principal_changed")
        if call.expires_at <= time.time():
            raise ToolError("tool_call_expired", 409)
        tool, validated, decision = await self.resolve_async(
            tool_id, arguments, principal
        )
        self._check_binding(call, principal, tool, validated, decision)
        return tool, validated

    async def execute(
        self,
        reader: PrincipalReader,
        call_id: UUID,
        tool_id: str,
        arguments: dict[str, JsonValue],
    ) -> ExecutionReceipt:
        principal = await reader()
        failure: ToolError | None = None
        # Resolve the tool, revalidate the principal, and evaluate policy before
        # opening the claim transaction. These callbacks may consult the
        # session/lease or policy stores, and holding the claim lock across
        # another database connection would deadlock single-connection test
        # databases such as PGlite.
        try:
            if await reader(revalidate=True) != principal:
                raise ToolError("principal_changed")
            tool, validated, decision = await self.resolve_async(
                tool_id, arguments, principal
            )
        except ToolError as exc:
            failure = exc
        except ToolUnavailable:
            self._emit_audit_write_failed(action="execute_claim", stage="claim")
            raise ToolError("tool_claim_unavailable", 503) from None
        if failure is not None:
            try:
                async with self.store.transaction(
                    call_id, principal.owner_id
                ) as tx:
                    tx.audit.append(
                        self.audit(
                            principal,
                            tx.call.trace,
                            tx.call.tool_id,
                            "denied",
                            failure.code,
                            call=tx.call,
                            namespace=self._namespace_of(tx.call.tool_id),
                        )
                    )
            except ToolUnavailable:
                self._emit_audit_write_failed(
                    action="execute_claim", stage="claim"
                )
                raise ToolError("tool_claim_unavailable", 503) from None
            raise failure
        try:
            async with self.store.transaction(call_id, principal.owner_id) as tx:
                try:
                    if tx.call.legacy_obsolete:
                        raise ToolError("legacy_approval_record_obsolete", 409)
                    self._check_binding(
                        tx.call, principal, tool, validated, decision
                    )
                    if tx.call.status != "ready":
                        raise ToolError("tool_call_already_claimed", 409)
                    tx.call = tx.call.model_copy(
                        update={"status": "running", "schema_version": 2}
                    )
                    tx.audit.append(
                        self.audit(
                            principal,
                            tx.call.trace,
                            tool_id,
                            "claimed",
                            "execution_claimed",
                            call=tx.call,
                            namespace=tool.definition.audit_namespace,
                        )
                    )
                except ToolError as exc:
                    failure = exc
                    tx.audit.append(
                        self.audit(
                            principal,
                            tx.call.trace,
                            tx.call.tool_id,
                            "denied",
                            exc.code,
                            call=tx.call,
                            namespace=self._namespace_of(tx.call.tool_id),
                        )
                    )
        except ToolUnavailable:
            self._emit_audit_write_failed(action="execute_claim", stage="claim")
            raise ToolError("tool_claim_unavailable", 503) from None
        if failure:
            raise failure
        # The durable claim commits before dispatch. A crash or lost completion
        # leaves running/unknown and never authorizes a second dispatch.
        call = tx.call
        try:
            current = await reader(revalidate=True)
            tool, validated = await self.check_async(call, current, tool_id, arguments)
        except asyncio.CancelledError:
            try:
                await self.finish(call, "blocked")
            except ToolError:
                pass
            raise
        except ToolError as exc:
            try:
                await self.finish(call, "blocked", code=exc.code)
            except ToolError:
                pass
            raise
        except Exception:
            try:
                await self.finish(call, "blocked")
            except ToolError:
                pass
            raise
        try:
            async with asyncio.timeout(self.timeout) as deadline:
                result = await tool.invoke(validated, call.trace)
            if deadline.expired():
                raise TimeoutError("Adapter completed after deadline")
            try:
                encoded_result = canonical(result)
            except (TypeError, ValueError):
                raise ValueError("Invalid tool result") from None
            if len(encoded_result) > MAX_TOOL_RESULT_BYTES:
                raise ValueError("Invalid tool result")
        except asyncio.CancelledError:
            try:
                await self.finish(call, "unknown", code="execution_cancelled")
            except ToolError:
                pass
            raise
        except TimeoutError:
            if not await self._finish_result(
                call, "unknown", code="execution_timeout"
            ):
                return ExecutionReceipt(
                    call_id=call.id,
                    status="unknown",
                    result=None,
                    error_code="tool_audit_unavailable",
                )
            return ExecutionReceipt(
                call_id=call.id,
                status="unknown",
                result=None,
                error_code="tool_timeout",
            )
        except ToolOutputInvalid as exc:
            if not await self._finish_result(call, "unknown", code=exc.code):
                return ExecutionReceipt(
                    call_id=call.id,
                    status="unknown",
                    result=None,
                    error_code="tool_audit_unavailable",
                )
            return ExecutionReceipt(
                call_id=call.id,
                status="unknown",
                result=None,
                error_code=exc.code,
            )
        except ToolError as exc:
            try:
                await self.finish(call, "blocked", code=exc.code)
            except ToolError:
                pass
            raise
        except Exception:  # noqa: BLE001 - external adapter failures leave the effect outcome unknown.
            if not await self._finish_result(
                call, "unknown", code="execution_failed"
            ):
                return ExecutionReceipt(
                    call_id=call.id,
                    status="unknown",
                    result=None,
                    error_code="tool_audit_unavailable",
                )
            return ExecutionReceipt(
                call_id=call.id,
                status="unknown",
                result=None,
                error_code="tool_adapter_failed",
            )
        if not await self._finish_result(call, "succeeded"):
            return ExecutionReceipt(
                call_id=call.id,
                status="unknown",
                result=None,
                error_code="tool_audit_unavailable",
            )
        return ExecutionReceipt(call_id=call.id, status="succeeded", result=result)

    async def _finish_result(
        self,
        call: ToolCall,
        status: Literal["succeeded", "unknown", "blocked"],
        *,
        code: str | None = None,
    ) -> bool:
        """Finish a dispatched call, returning False on audit/result persistence failure."""

        try:
            await self.finish(call, status, code=code)
        except ToolError as exc:
            if exc.code == "tool_audit_unavailable":
                return False
            raise
        return True

    async def finish(
        self,
        call: ToolCall,
        status: Literal["succeeded", "unknown", "blocked"],
        *,
        code: str | None = None,
    ) -> None:
        try:
            async with self.store.transaction(call.id, call.principal.owner_id) as tx:
                if tx.call.status != "running":
                    raise ToolError("tool_call_state_conflict", 409)
                tx.call = tx.call.model_copy(update={"status": status})
                tx.audit.append(
                    self.audit(
                        call.principal,
                        call.trace,
                        call.tool_id,
                        "denied" if status == "blocked" else status,
                        code or "execution_" + status,
                        call=call,
                        namespace=self._namespace_of(call.tool_id),
                    )
                )
        except ToolError as exc:
            if exc.code == "tool_call_state_conflict":
                raise
            self._emit_audit_write_failed(action="finish", stage="result")
            raise ToolError("tool_audit_unavailable", 503) from None
        except Exception:  # noqa: BLE001 - result/audit persistence failure stays safe.
            self._emit_audit_write_failed(action="finish", stage="result")
            raise ToolError("tool_audit_unavailable", 503) from None

    async def get(self, reader: PrincipalReader, call_id: UUID) -> ToolCall:
        principal = await reader()
        async with self.store.transaction(call_id, principal.owner_id) as tx:
            return tx.call
