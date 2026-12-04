"""Optional user AI agent hooks (stdio + OpenAI-compatible HTTP)."""

from fin433_valuator.agents.host import (
    accept_proposals,
    invoke_agent,
    list_agents,
    load_manifest,
    register_agent,
    reject_proposals,
)
from fin433_valuator.agents.reddit import search_reddit_public

__all__ = [
    "accept_proposals",
    "invoke_agent",
    "list_agents",
    "load_manifest",
    "register_agent",
    "reject_proposals",
    "search_reddit_public",
]
