"""Model order per kind of work for the simulation scripts.

The Studio starts the engine with ``MIROFISH_LLM_ROUTER`` pointing at its local model
router. Each kind of work has its own route there (``/r/<work>/v1``) with its own
ordered fallback list. Without the variable everything keeps using ``LLM_BASE_URL``.
"""

import os


def route_base_url(task: str, fallback: str = "") -> str:
    router = os.environ.get("MIROFISH_LLM_ROUTER", "").rstrip("/")
    return f"{router}/r/{task}/v1" if router else fallback


def switch_model_route(model, task: str) -> bool:
    """Point an existing camel OpenAI-compatible model at another route.

    Used when a run ends and the environment stays open for interviews: the same
    agents keep their memory but now answer through the "chat" order.
    """
    url = route_base_url(task)
    if not url or model is None:
        return False
    switched = False
    for name in ("_client", "_async_client"):
        client = getattr(model, name, None)
        if client is not None and hasattr(client, "base_url"):
            client.base_url = url
            switched = True
    if switched and hasattr(model, "_url"):
        model._url = url
    return switched
