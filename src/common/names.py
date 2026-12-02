import unicodedata


def brand_key(name: str) -> str:
    """What makes two spellings the same brand: "Pilão", " PILAO " and "pilão" → "pilao"."""
    decomposed = unicodedata.normalize("NFKD", name)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(plain.casefold().split())
