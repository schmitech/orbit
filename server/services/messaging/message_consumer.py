"""
Message Consumer Service
========================

Host-agnostic consumer that bridges a MessageBroker to the inference pipeline.
Runs identically whether hosted in-process (server lifespan) or in a standalone
worker.

For each inbound message it:
  1. Parses the request contract (unparseable -> raise -> dead-letter queue).
  2. Resolves the adapter from the API key (same rules as the REST/A2A surfaces:
     a valid key is required when a key service is configured; a per-message
     `adapter` override must name the key's own adapter).
  3. Runs PipelineChatService.process_chat.
  4. Publishes a response envelope to the message's reply_to (falling back to the
     broker's configured results queue), correlated by correlation_id.

Business-level failures (missing/invalid key, empty message, pipeline error result)
publish a `status: "failed"` envelope and ack — the client always gets an answer.
Only unparseable messages and unexpected exceptions propagate, routing to the DLQ.
"""

import json
import logging
from typing import Any, Optional

from routes.auth_helpers import is_authenticated_user_required

from ..message_brokers.base import BrokerMessage, MessageBroker

logger = logging.getLogger(__name__)


class MessageConsumerService:
    """Consumes request messages off a broker and replies with pipeline responses."""

    def __init__(
        self,
        config: dict[str, Any],
        broker: MessageBroker,
        chat_service,
        api_key_service=None,
        adapter_manager=None,
    ):
        self.config = config
        self.broker = broker
        self.chat_service = chat_service
        self.api_key_service = api_key_service
        self.adapter_manager = adapter_manager

    async def start(self) -> None:
        await self.broker.connect()
        await self.broker.consume(self._handle)
        logger.info("Message consumer started")

    async def stop(self) -> None:
        await self.broker.close()
        logger.info("Message consumer stopped")

    async def _handle(self, msg: BrokerMessage) -> None:
        # Parse — unparseable bodies cannot be answered, so route them to the DLQ.
        request = json.loads(msg.body)
        if not isinstance(request, dict):
            raise ValueError("Message body must be a JSON object")

        request_id = request.get("id")
        correlation_id = msg.correlation_id or request_id
        reply_to = msg.reply_to  # None -> broker falls back to its results queue

        user_text = (request.get("message") or "").strip()
        session_id = request.get("session_id") or correlation_id
        adapter_override = request.get("adapter")
        # API key may arrive in the body or an AMQP header.
        api_key = (
            request.get("api_key")
            or msg.headers.get("x-api-key")
            or msg.headers.get("api_key")
        )

        try:
            adapter_name, system_prompt_id = await self._resolve_adapter(api_key, adapter_override)
        except PermissionError as e:
            await self._publish(reply_to, correlation_id, self._failed(request_id, str(e)))
            return

        if not user_text:
            await self._publish(
                reply_to, correlation_id, self._failed(request_id, "message must not be empty")
            )
            return

        # Pass the key-derived context (system prompt id + api key) so MQ requests
        # behave identically to /v1/chat. Unexpected exceptions here propagate ->
        # broker rejects -> DLQ.
        result = await self.chat_service.process_chat(
            message=user_text,
            client_ip="mq",
            adapter_name=adapter_name,
            system_prompt_id=system_prompt_id,
            api_key=api_key,
            session_id=session_id,
            requested_effort=str(request["effort"]) if request.get("effort") else None,
        )

        if "error" in result:
            envelope = self._failed(request_id, result["error"])
        else:
            envelope = {
                "id": request_id,
                "status": "completed",
                "response": result.get("response", ""),
                "sources": result.get("sources", []),
                "error": None,
                "metadata": result.get("metadata", {}),
            }
            # Decision-model adapters return typed answers alongside the JSON response.
            if result.get("decision") is not None:
                envelope["decision"] = result["decision"]
        await self._publish(reply_to, correlation_id, envelope)

    async def _resolve_adapter(
        self, api_key: Optional[str], adapter_override: Optional[str]
    ) -> tuple[str, Optional[Any]]:
        """Return (adapter_name, system_prompt_id) for a request.

        Mirrors a2a_routes._resolve_adapter / the /v1/chat key resolution: when a key
        service is configured a valid key is mandatory, and both the adapter and its
        associated system prompt id come from the key. A per-message adapter override
        naming any adapter other than the key's is rejected. When no key service is
        configured (auth disabled), the override or 'default' is used with no prompt
        id. Raises PermissionError on missing/invalid keys or an unauthorized override.

        No current_user_id is passed to get_adapter_for_api_key: broker messages
        carry only an api_key (see _handle), with no bearer token or other
        verifiable caller identity in the envelope. A key restricted via
        allowed_user_ids is therefore unusable over this MQ path by design —
        that restriction requires an interactively-authenticated caller, which
        this transport cannot provide.
        """
        if not self.api_key_service:
            self._check_override_available(adapter_override)
            adapter_name = adapter_override or "default"
            self._refuse_if_user_required(adapter_name)
            return adapter_name, None

        if not api_key:
            raise PermissionError("Missing API key")

        try:
            adapter_name, system_prompt_id = await self.api_key_service.get_adapter_for_api_key(
                api_key, self.adapter_manager
            )
        except PermissionError:
            raise
        except Exception as e:  # noqa: BLE001 - api_key_service boundary; must convert any failure to PermissionError
            # Invalid keys surface as HTTPException(401/403) from the key service.
            raise PermissionError(f"API key resolution failed: {e}")

        # Keys are bound to a single adapter; an override naming any other adapter
        # would cross the per-tenant boundary (GHSA-q34c-4jj4-w6rg).
        if adapter_override and adapter_override != adapter_name:
            raise PermissionError(f"API key is not authorized for adapter '{adapter_override}'")
        adapter_name = adapter_name or "default"
        self._refuse_if_user_required(adapter_name)
        return adapter_name, system_prompt_id

    def _refuse_if_user_required(self, adapter_name: str) -> None:
        """Refuse an adapter whose effective requires_authenticated_user is true.

        Broker messages carry no verifiable user identity, so such an adapter can
        never be served here: the requirement fails closed, as on the HTTP bypass
        lanes, instead of being silently skipped. The adapter's own setting wins,
        else auth.require_authenticated_user. Skills routed to from here are refused
        the same way by build_context, since no authenticated user is passed on.
        """
        adapter_config = (
            self.adapter_manager.get_adapter_config(adapter_name) if self.adapter_manager else None
        )
        if is_authenticated_user_required(self.config, adapter_config):
            raise PermissionError(
                f"Adapter '{adapter_name}' requires an authenticated user, "
                "which message-queue requests cannot carry"
            )

    def _check_override_available(self, adapter_override: Optional[str]) -> None:
        """Reject an override naming an adapter that isn't loaded (unknown or disabled).

        Without this, the pipeline finds no config for the name, skips the adapter-specific
        steps, and answers with the global default LLM instead of failing.
        """
        if not adapter_override or self.adapter_manager is None:
            return
        if self.adapter_manager.get_adapter_config(adapter_override) is None:
            raise PermissionError(f"Adapter '{adapter_override}' is not available (unknown or disabled)")

    @staticmethod
    def _failed(request_id: Optional[str], error: str) -> dict[str, Any]:
        return {
            "id": request_id,
            "status": "failed",
            "response": None,
            "sources": [],
            "error": error,
            "metadata": {},
        }

    async def _publish(self, reply_to: Optional[str], correlation_id: Optional[str], envelope: dict[str, Any]) -> None:
        await self.broker.publish(
            reply_to, json.dumps(envelope).encode(), correlation_id=correlation_id
        )
