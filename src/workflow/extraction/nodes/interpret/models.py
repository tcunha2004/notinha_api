from pydantic import BaseModel, Field

from workflow.extraction.nodes.extract.models import ItemCategory, Product


class Interpretation(BaseModel):
    """The standardized product of one item"""

    index: int = Field(description="The item's index, exactly as given")
    product: Product | None = Field(
        default=None,
        description=(
            "Standardized product interpreted from raw_description and the matching search results. "
            "Null if too cryptic to identify"
        ),
    )
    category: ItemCategory | None = Field(
        default=None,
        description=(
            "Category of the item. Use OUTROS only when no other fits. "
            "e.g. ovos -> HORTIFRUTI, linguiça -> CARNES, sorvete -> DOCES, café -> MATINAIS, "
            "fórmula infantil -> BEBÊ, protetor solar -> BELEZA, sacola -> OUTROS"
        ),
    )
    used_search: bool = Field(
        default=False,
        description="True only when the returned name or brand came from one of the item's search results",
    )


class InterpretationResponse(BaseModel):
    """Standardize the product of every given item"""

    items: list[Interpretation] = Field(
        default_factory=list, description="One entry per given item"
    )
