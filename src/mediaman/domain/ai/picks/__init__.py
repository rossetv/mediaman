"""recommendations package — OpenAI-powered media recommendations.

What: assembles personalised prompts from a user's Plex watch history and
ratings, calls the OpenAI chat API via mediaman.domain.ai.client,
validates the LLM response, and persists each person's accepted picks.

Depends on: ``mediaman.domain.ai.client`` (HTTP wrapper),
``mediaman.domain.library.metadata`` (Plex / TMDB lookups),
``mediaman.platform.db`` (settings and suggestions table), ``mediaman.platform.crypto``
(secret decryption).

Forbidden: do not let raw LLM string output escape this package without
passing through the ``_validate_llm_string`` guard in
prompts — prompt-injection
defence lives there.
"""
