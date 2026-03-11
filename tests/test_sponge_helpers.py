"""Unit tests for Sponge helper functions."""

from sponge import _extract_error, _normalize_chain, _query, _wallet_balances, _wallet_chain_key


def test_query_omits_none_and_formats_bool() -> None:
    params = {"agentId": "agent_123", "includeBalances": True, "chain": None}
    assert _query(params) == "agentId=agent_123&includeBalances=true"


def test_query_supports_repeated_list_keys() -> None:
    params = {"chains": ["base", "solana"]}
    assert _query(params) == "chains=base&chains=solana"


def test_extract_error_prefers_top_level_message() -> None:
    body = {"message": "bad request", "errors": [{"detail": "fallback"}]}
    assert _extract_error(body, 400) == "bad request"


def test_extract_error_falls_back_to_nested_errors() -> None:
    body = {"errors": [{"detail": "invalid filter"}]}
    assert _extract_error(body, 400) == "invalid filter"


def test_chain_normalization_and_wallet_balance_helpers() -> None:
    wallet = {
        "chainName": "Base Sepolia",
        "symbol": "ETH",
        "balanceFormatted": "0.25",
        "tokenBalances": [{"symbol": "USDC", "formatted": "5.5"}],
    }

    assert _normalize_chain("base_sepolia") == "base-sepolia"
    assert _wallet_chain_key(wallet) == "base-sepolia"
    assert _wallet_balances(wallet, include_token_balances=True) == {"ETH": "0.25", "USDC": "5.5"}
