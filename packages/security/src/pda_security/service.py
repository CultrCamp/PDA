import asyncio
import math
import time
from typing import Literal
from uuid import UUID, uuid4

from pydantic import JsonValue, ValidationError

from pda_security.tools import (
    Approval,
    ApprovalGrant,
    ApprovalSigner,
    ExecutionReceipt,
    Policy,
    Principal,
    PrincipalReader,
    RegisteredTool,
    ToolArguments,
    ToolAudit,
    ToolCall,
    ToolError,
    ToolRegistry,
    ToolStore,
    ToolUnavailable,
    Trace,
    canonical,
    content_hash,
)


class ToolService:
    def __init__(
        self,
        store: ToolStore | None,
        registry: ToolRegistry,
        signer: ApprovalSigner | None = None,
        *,
        ttl: int = 300,
        timeout: float = 10,
        policy: Policy | None = None,
    ) -> None:
        if ttl <= 0 or timeout <= 0 or not math.isfinite(timeout):
            raise ValueError("Invalid tool call TTL")
        self.repository, self.registry, self.signer = store, registry, signer
        self.ttl, self.policy = ttl, policy or Policy()
        self.timeout = timeout

    @property
    def store(self) -> ToolStore:
        if self.repository is None:
            raise ToolUnavailable
        return self.repository

    def resolve(
        self, tool_id: str, arguments: dict[str, JsonValue], principal: Principal
    ) -> tuple[RegisteredTool, ToolArguments, Literal["allow", "confirm"]]:
        tool = self.registry.tools.get(tool_id)
        if tool is None:
            raise ToolError("unknown_tool", 404)
        # Classification comes only from the reviewed server registry.
        try:
            encoded = canonical(arguments)
            if len(encoded) > 16384:
                raise ValueError("Arguments too large")
            validated = tool.definition.argument_type.model_validate_json(encoded)
        except ValidationError, ValueError:
            raise ToolError("invalid_arguments", 422) from None
        decision = self.policy.evaluate(tool.definition, validated, principal)
        return tool, validated, decision

    def audit(
        self,
        principal: Principal,
        trace: Trace,
        tool_id: str,
        event: Literal[
            "proposed", "approved", "claimed", "succeeded", "unknown", "denied"
        ],
        code: str,
        *,
        call: ToolCall | None = None,
    ) -> ToolAudit:
        return ToolAudit(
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
        )

    async def prepare(
        self,
        reader: PrincipalReader,
        trace: Trace,
        tool_id: str,
        arguments: dict[str, JsonValue],
        key: UUID,
    ) -> ToolCall:
        principal = await reader()
        try:
            tool, validated, decision = self.resolve(tool_id, arguments, principal)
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
                decision=decision,
                status="ready" if decision == "allow" else "waiting_approval",
                created_at=now,
                expires_at=now + self.ttl,
            )
            return await self.store.create(
                call,
                self.audit(principal, trace, tool_id, "proposed", decision, call=call),
            )
        except ToolError as exc:
            await self.store.record(
                self.audit(principal, trace, tool_id, "denied", exc.code)
            )
            raise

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
        if (
            call.tool_id != tool_id
            or call.arguments_hash != content_hash(validated.model_dump(mode="json"))
            or call.resource_id != validated.resource_id
        ):
            raise ToolError("approval_arguments_changed")
        if call.policy_version != self.policy.version or call.decision != decision:
            raise ToolError("policy_changed", 409)
        if call.definition_hash != tool.definition.fingerprint():
            raise ToolError("tool_definition_changed", 409)
        return tool, validated

    async def approve(
        self,
        reader: PrincipalReader,
        call_id: UUID,
        tool_id: str,
        arguments: dict[str, JsonValue],
    ) -> ApprovalGrant:
        principal = await reader()
        failure = None
        token = None
        async with self.store.transaction(call_id, principal.owner_id) as tx:
            try:
                if await reader(revalidate=True) != principal:
                    raise ToolError("principal_changed")
                self.check(tx.call, principal, tool_id, arguments)
                if tx.call.status != "waiting_approval" or tx.call.approval is not None:
                    raise ToolError("approval_not_pending", 409)
                if self.signer is None:
                    raise ToolError("approval_signing_unavailable", 503)
                now = time.time()
                tx.call = tx.call.model_copy(
                    update={
                        "approval": Approval(
                            id=uuid4(),
                            expires_at=min(tx.call.expires_at, now + self.ttl),
                            approved_at=now,
                        )
                    }
                )
                token = self.signer.token(tx.call)
                tx.audit.append(
                    self.audit(
                        principal,
                        tx.call.trace,
                        tool_id,
                        "approved",
                        "confirmed",
                        call=tx.call,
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
                    )
                )
        if failure:
            raise failure
        if token is None or tx.call.approval is None:
            raise ToolError("approval_not_persisted", 503)
        return ApprovalGrant(
            call_id=call_id,
            approval_token=token,
            expires_at=tx.call.approval.expires_at,
            authenticated=principal.authenticated,
        )

    def check_approval(
        self, call: ToolCall, token: str | None, *, consumed: bool = False
    ) -> None:
        if call.decision != "confirm":
            return
        approval = call.approval
        if approval is None or token is None:
            raise ToolError("approval_required", 409)
        if self.signer is None:
            raise ToolError("approval_signing_unavailable", 503)
        if (
            approval.expires_at <= time.time()
            or (approval.consumed_at is not None) != consumed
        ):
            raise ToolError("approval_expired_or_consumed", 409)
        if not self.signer.verify(call, token):
            raise ToolError("approval_signature_invalid")

    async def execute(
        self,
        reader: PrincipalReader,
        call_id: UUID,
        tool_id: str,
        arguments: dict[str, JsonValue],
        token: str | None = None,
    ) -> ExecutionReceipt:
        principal = await reader()
        failure = None
        async with self.store.transaction(call_id, principal.owner_id) as tx:
            try:
                if await reader(revalidate=True) != principal:
                    raise ToolError("principal_changed")
                tool, validated = self.check(tx.call, principal, tool_id, arguments)
                if tx.call.status not in ("ready", "waiting_approval"):
                    raise ToolError("tool_call_already_claimed", 409)
                self.check_approval(tx.call, token)
                changes = {"status": "running"}
                if tx.call.approval is not None:
                    changes["approval"] = tx.call.approval.model_copy(
                        update={"consumed_at": time.time()}
                    )
                tx.call = tx.call.model_copy(update=changes)
                tx.audit.append(
                    self.audit(
                        principal,
                        tx.call.trace,
                        tool_id,
                        "claimed",
                        "execution_claimed",
                        call=tx.call,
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
                    )
                )
        if failure:
            raise failure
        # The durable claim commits before dispatch. A crash or lost completion
        # leaves running/unknown and never authorizes a second dispatch.
        call = tx.call
        try:
            current = await reader(revalidate=True)
            tool, validated = self.check(call, current, tool_id, arguments)
            self.check_approval(call, token, consumed=True)
        except asyncio.CancelledError:
            await self.finish(call, "blocked")
            raise
        except Exception:
            await self.finish(call, "blocked")
            raise
        try:
            async with asyncio.timeout(self.timeout) as deadline:
                result = await tool.invoke(validated, call.trace)
            if deadline.expired():
                raise TimeoutError("Adapter completed after deadline")
            if not isinstance(result, dict) or len(canonical(result)) > 32768:
                raise ValueError("Invalid tool result")
        except asyncio.CancelledError:
            await self.finish(call, "unknown")
            raise
        except Exception:  # noqa: BLE001 - external adapter failures leave the effect outcome unknown.
            await self.finish(call, "unknown")
            return ExecutionReceipt(call_id=call.id, status="unknown", result=None)
        await self.finish(call, "succeeded")
        return ExecutionReceipt(call_id=call.id, status="succeeded", result=result)

    async def finish(
        self, call: ToolCall, status: Literal["succeeded", "unknown", "blocked"]
    ) -> None:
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
                    "execution_" + status,
                    call=call,
                )
            )

    async def get(self, reader: PrincipalReader, call_id: UUID) -> ToolCall:
        principal = await reader()
        async with self.store.transaction(call_id, principal.owner_id) as tx:
            return tx.call
