"""text_embedding.py - turn text into an "embedding": a list of 384 numbers that captures its meaning.

Two texts that mean similar things get similar numbers, even with different words ("price tolerance"
and "how far may the price differ"). The model (BAAI/bge-small-en-v1.5) runs on this computer:
no API key, no internet once downloaded (the Docker image downloads it while being built).
"""

from functools import lru_cache

from procure_to_pay.settings import get_settings


@lru_cache(maxsize=1)
def embedding_model():
    from fastembed import TextEmbedding  # imported here: loading the model takes a few seconds

    settings = get_settings()
    cache = str(settings.embedding_cache_folder) if settings.embedding_cache_folder else None
    return TextEmbedding(model_name=settings.embedding_model_name, cache_dir=cache)


def embed_passages(texts: list[str]) -> list[list[float]]:
    """For document sections being stored."""
    return [vector.tolist() for vector in embedding_model().passage_embed(texts)]


def embed_question(text: str) -> list[float]:
    """For a question being searched. The model treats questions and passages slightly differently."""
    return next(iter(embedding_model().query_embed([text]))).tolist()
