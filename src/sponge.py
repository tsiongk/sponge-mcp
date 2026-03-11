# Copyright (c) 2026 Dedalus Labs, Inc. and its contributors
# SPDX-License-Identifier: MIT

"""Sponge API tools for MCP."""

from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import quote

from dedalus_mcp import HttpMethod, HttpRequest, get_context, tool
from dedalus_mcp.auth import Connection, SecretKeys
from dedalus_mcp.types import ToolAnnotations
from pydantic import Field
from pydantic.dataclasses import dataclass

DEFAULT_BASE_URL = "https://api.wallet.paysponge.com"

sponge_wallet = Connection(
    secrets=SecretKeys(api_key="SPONGE_API_KEY"),
    base_url=os.getenv("SPONGE_BASE_URL", DEFAULT_BASE_URL),
    auth_header_format="Bearer {api_key}",
)

READ_ONLY = ToolAnnotations(readOnlyHint=True)
READ_ONLY_IDEMPOTENT = ToolAnnotations(readOnlyHint=True, idempotentHint=True)


@dataclass(frozen=True)
class SpongeResult:
    """Normalized Sponge API response."""

    success: bool
    status: int | None = None
    data: Any = None
    error: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)


CHAIN_ID_TO_KEY = {
    1: "ethereum",
    101: "solana",
    102: "solana-devnet",
    137: "polygon",
    143: "monad",
    4217: "tempo-mainnet",
    8453: "base",
    84532: "base-sepolia",
    42161: "arbitrum-one",
    11155111: "sepolia",
}

CHAIN_ALIASES = {
    "arb": "arbitrum-one",
    "arbitrum": "arbitrum-one",
    "arbitrum-one": "arbitrum-one",
    "base": "base",
    "base-sepolia": "base-sepolia",
    "base_sepolia": "base-sepolia",
    "ethereum": "ethereum",
    "hyperliquid": "hyperliquid",
    "monad": "monad",
    "polygon": "polygon",
    "sepolia": "sepolia",
    "sol": "solana",
    "solana": "solana",
    "solana-devnet": "solana-devnet",
    "solana_devnet": "solana-devnet",
    "tempo": "tempo-mainnet",
    "tempo-mainnet": "tempo-mainnet",
    "tempo_mainnet": "tempo-mainnet",
}


def _query_value(value: Any) -> str:
    """Normalize query values without pre-encoding."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _query(params: dict[str, Any] | None) -> str:
    """Build query string from optional values."""
    if not params:
        return ""

    parts: list[str] = []
    for key, value in params.items():
        if value is None:
            continue
        if isinstance(value, list):
            parts.extend(f"{key}={_query_value(item)}" for item in value)
            continue
        parts.append(f"{key}={_query_value(value)}")
    return "&".join(parts)


def _extract_error(body: Any, status: int | None) -> str:
    """Extract human-readable error message from HTTP body."""
    fallback = f"Sponge request failed with status {status}" if status is not None else "Sponge request failed"
    if isinstance(body, dict):
        for key in ("error", "message", "detail"):
            value = body.get(key)
            if isinstance(value, str) and value.strip():
                return value
        errors = body.get("errors")
        if isinstance(errors, list) and errors:
            first = errors[0]
            if isinstance(first, str) and first.strip():
                return first
            if isinstance(first, dict):
                for key in ("error", "message", "detail"):
                    value = first.get(key)
                    if isinstance(value, str) and value.strip():
                        return value
    if isinstance(body, str) and body.strip():
        return body
    return fallback


async def _req(method: HttpMethod, path: str, body: Any = None) -> SpongeResult:
    """Execute Sponge API request via DAuth dispatch."""
    ctx = get_context()
    resp = await ctx.dispatch(HttpRequest(method=method, path=path, body=body))
    if not resp.success:
        return SpongeResult(success=False, error=resp.error.message if resp.error else "Dispatch failed")

    response = resp.response
    if response is None:
        return SpongeResult(success=False, error="Empty response from downstream")

    status = response.status
    response_body = response.body
    meta = {"headers": response.headers, "status": status}
    if status >= 400:
        return SpongeResult(
            success=False,
            status=status,
            data=response_body,
            error=_extract_error(response_body, status),
            meta=meta,
        )
    return SpongeResult(success=True, status=status, data=response_body, meta=meta)


def _slugify_chain_name(value: str) -> str:
    """Normalize a chain-like string to a lowercase slug."""
    normalized = re.sub(r"[^a-z0-9]+", "-", value.strip().lower())
    return normalized.strip("-")


def _normalize_chain(value: str) -> str:
    """Map user input or API labels to Sponge chain keys."""
    slug = _slugify_chain_name(value)
    return CHAIN_ALIASES.get(slug, slug)


def _wallet_chain_key(wallet: dict[str, Any]) -> str:
    """Derive the canonical chain key from wallet metadata."""
    chain_id = wallet.get("chainId")
    if isinstance(chain_id, int) and chain_id in CHAIN_ID_TO_KEY:
        return CHAIN_ID_TO_KEY[chain_id]

    chain_name = wallet.get("chainName")
    if isinstance(chain_name, str) and chain_name.strip():
        return _normalize_chain(chain_name)

    return "unknown"


def _wallet_balances(wallet: dict[str, Any], include_token_balances: bool) -> dict[str, str]:
    """Normalize a wallet response into a token -> amount mapping."""
    result: dict[str, str] = {}

    symbol = wallet.get("symbol")
    balance = wallet.get("balanceFormatted", wallet.get("balance"))
    if isinstance(symbol, str) and balance is not None:
        result[symbol] = str(balance)

    if include_token_balances:
        token_balances = wallet.get("tokenBalances")
        if isinstance(token_balances, list):
            for token in token_balances:
                if not isinstance(token, dict):
                    continue
                token_symbol = token.get("symbol")
                token_amount = token.get("formatted", token.get("balance"))
                if isinstance(token_symbol, str) and token_amount is not None:
                    result[token_symbol] = str(token_amount)

    return result


async def _current_agent_id() -> tuple[str | None, SpongeResult | None]:
    """Resolve the current agent id for the active Sponge credential."""
    result = await _req(HttpMethod.GET, "/api/agents/me")
    if not result.success:
        return None, result
    if not isinstance(result.data, dict):
        return None, SpongeResult(success=False, error="Unexpected Sponge agent response", data=result.data)

    agent_id = result.data.get("id")
    if not isinstance(agent_id, str) or not agent_id:
        return None, SpongeResult(success=False, error="Sponge agent response did not include an id", data=result.data)
    return agent_id, None


async def _wallets(include_balances: bool) -> SpongeResult:
    """Fetch wallets for the current agent."""
    agent_id, error = await _current_agent_id()
    if error is not None:
        return error

    query = _query({"agentId": agent_id, "includeBalances": include_balances or None})
    path = "/api/wallets/"
    if query:
        path = f"{path}?{query}"
    return await _req(HttpMethod.GET, path)


async def _wallet_for_chain(chain: str) -> tuple[dict[str, Any] | None, SpongeResult | None]:
    """Find one wallet matching a user-provided chain label."""
    normalized = _normalize_chain(chain)
    wallets = await _wallets(include_balances=False)
    if not wallets.success:
        return None, wallets
    if not isinstance(wallets.data, list):
        return None, SpongeResult(success=False, error="Unexpected Sponge wallets response", data=wallets.data)

    for wallet in wallets.data:
        if isinstance(wallet, dict) and _wallet_chain_key(wallet) == normalized:
            return wallet, None

    available = [_wallet_chain_key(wallet) for wallet in wallets.data if isinstance(wallet, dict)]
    return None, SpongeResult(
        success=False,
        error=f"Chain '{chain}' not found for this Sponge agent",
        data={"requested": normalized, "available": available},
    )


@tool(
    description="Get the wallet addresses for the authenticated Sponge agent.",
    tags=["wallet", "read"],
    annotations=READ_ONLY_IDEMPOTENT,
)
async def sponge_get_addresses() -> SpongeResult:
    """Return addresses for the current agent wallet."""
    wallets = await _wallets(include_balances=False)
    if not wallets.success:
        return wallets
    if not isinstance(wallets.data, list):
        return SpongeResult(success=False, error="Unexpected Sponge wallets response", data=wallets.data)

    data = {
        _wallet_chain_key(wallet): wallet.get("address")
        for wallet in wallets.data
        if isinstance(wallet, dict) and isinstance(wallet.get("address"), str)
    }
    return SpongeResult(success=True, status=wallets.status, data=data, meta=wallets.meta)


@tool(
    description="Get balances across all supported chains for the authenticated Sponge agent.",
    tags=["wallet", "balance", "read"],
    annotations=READ_ONLY_IDEMPOTENT,
)
async def sponge_get_balances(include_token_balances: bool = False) -> SpongeResult:
    """Return all wallet balances for the current agent."""
    wallets = await _wallets(include_balances=True)
    if not wallets.success:
        return wallets
    if not isinstance(wallets.data, list):
        return SpongeResult(success=False, error="Unexpected Sponge wallets response", data=wallets.data)

    data = {
        _wallet_chain_key(wallet): _wallet_balances(wallet, include_token_balances)
        for wallet in wallets.data
        if isinstance(wallet, dict)
    }
    return SpongeResult(success=True, status=wallets.status, data=data, meta=wallets.meta)


@tool(
    description="Get the wallet balance for one chain.",
    tags=["wallet", "balance", "read"],
    annotations=READ_ONLY_IDEMPOTENT,
)
async def sponge_get_balance(chain: str) -> SpongeResult:
    """Return a single-chain balance for the current agent."""
    wallet, error = await _wallet_for_chain(chain)
    if error is not None:
        return error

    wallet_id = wallet.get("id")
    if not isinstance(wallet_id, str):
        return SpongeResult(success=False, error="Sponge wallet response did not include an id", data=wallet)

    result = await _req(HttpMethod.GET, f"/api/wallets/{wallet_id}/balance")
    if not result.success:
        return result
    if not isinstance(result.data, dict):
        return SpongeResult(success=False, error="Unexpected Sponge balance response", data=result.data)

    data = {
        "chain": _wallet_chain_key(wallet),
        "address": result.data.get("address") or wallet.get("address"),
        "balances": _wallet_balances(result.data, include_token_balances=True),
        "raw": result.data,
    }
    return SpongeResult(success=True, status=result.status, data=data, meta=result.meta)


@tool(
    description="Get transaction history for the authenticated Sponge agent.",
    tags=["wallet", "transaction", "read"],
    annotations=READ_ONLY,
)
async def sponge_get_transaction_history(limit: int = 10, chain: str | None = None) -> SpongeResult:
    """Return recent transaction history for the current agent."""
    query = _query({"limit": limit, "chain": _normalize_chain(chain) if chain is not None else None})
    path = "/api/transactions/history"
    if query:
        path = f"{path}?{query}"
    return await _req(HttpMethod.GET, path)


@tool(
    description="Get transaction status for a submitted Sponge transfer.",
    tags=["wallet", "transaction", "read"],
    annotations=READ_ONLY_IDEMPOTENT,
)
async def sponge_get_transaction_status(
    chain: str,
    hash: str | None = None,
    signature: str | None = None,
) -> SpongeResult:
    """Return the status of an EVM or Solana transaction."""
    tx_hash = hash or signature
    if tx_hash is None:
        return SpongeResult(success=False, error="Provide either hash or signature")

    query = _query({"chain": _normalize_chain(chain)})
    path = f"/api/transactions/status/{quote(tx_hash, safe='')}"
    if query:
        path = f"{path}?{query}"
    return await _req(HttpMethod.GET, path)


wallet_tools = [
    sponge_get_addresses,
    sponge_get_balances,
    sponge_get_balance,
    sponge_get_transaction_history,
    sponge_get_transaction_status,
]

# Future admin surface can be added here once Sponge publishes stable public
# REST endpoints for agent administration.
